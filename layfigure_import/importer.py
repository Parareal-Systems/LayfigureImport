"""The import pipeline: stage -> analyse -> plan -> merge -> manifest."""
from __future__ import annotations

import filecmp
import hashlib
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import layout as layout_mod
from . import models as models_mod
from . import scale as scale_mod
from .constants import ARCHIVE_EXTS, MANIFEST_NAME, STAGING_DIRNAME, ext_of
from .errors import (LayfigureImportError, NoContentError, UnsupportedFormatError)
from .extract import Budget, Limits, detect_kind, extract_archive, sanitize_component
from .library import (CaseResolver, build_product, cap_warnings, choose_product_id,
                      load_manifest, slugify, upsert_product, write_manifest)

_DIM_NAME = re.compile(r"^(IM\d{8})-(\d+)_", re.I)

#: operations recorded per file
OPS = ("copy", "overwrite", "identical", "conflict", "skip", "failed")


@dataclass
class Action:
    op: str            # one of OPS
    path: str          # library-relative POSIX path
    detail: str = ""

    def to_dict(self) -> dict:
        return {"op": self.op, "path": self.path, "detail": self.detail}


@dataclass
class ProductReport:
    """Outcome of importing one bundle."""
    source: str
    library: str
    status: str = "imported"   # imported | dry-run | unsupported | no-content | error
    dry_run: bool = False
    product: Optional[dict] = None       # the manifest entry (also in dry-run)
    actions: List[Action] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)
    bytes_written: int = 0
    bytes_planned: int = 0     # size of the files to copy/overwrite (also in dry-run)
    warnings: List[str] = field(default_factory=list)
    # about the library as it was found (case-colliding entries), not about this product: not
    # stored in the manifest, and import_many reports each one once per run
    library_warnings: List[str] = field(default_factory=list)
    models: List[dict] = field(default_factory=list)   # loose .obj models converted to DSON props
    error: Optional[str] = None
    elapsed: float = 0.0

    @property
    def ok(self) -> bool:
        return self.status in ("imported", "dry-run")

    def to_dict(self, include_actions: bool = True) -> dict:
        d = {"source": self.source, "library": self.library, "status": self.status,
             "dry_run": self.dry_run, "product": self.product, "counts": self.counts,
             "bytes_written": self.bytes_written, "bytes_planned": self.bytes_planned,
             "warnings": self.warnings, "library_warnings": self.library_warnings,
             "models": self.models,
             "error": self.error, "elapsed": round(self.elapsed, 3)}
        if include_actions:
            d["actions"] = [a.to_dict() for a in self.actions]
        return d


# --------------------------------------------------------------------------

def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(4 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sha256_tree(path) -> str:
    """Deterministic hash of a directory: relative names + file contents."""
    h = hashlib.sha256()
    path = str(path)
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        dirnames.sort()
        for f in sorted(filenames):
            full = os.path.join(dirpath, f)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, path).replace(os.sep, "/")
            h.update(rel.encode("utf-8", "surrogateescape") + b"\0")
            h.update(bytes.fromhex(sha256_file(full)))
    return h.hexdigest()


def _same_content(a: str, b: str) -> bool:
    try:
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _find_supplement_names(top: str, exclude: Set[str]) -> List[str]:
    names = []
    for src, rel in layout_mod._walk_files(top, exclude):
        if rel[-1].lower() == "supplement.dsx":
            name = layout_mod.read_supplement_name(src)
            if name:
                names.append(name)
    return names


def _convert_loose_models(mapped, stage: Path, scale: float, warnings: List[str], report) -> list:
    """Loose ``.obj`` models headed for ``Unsorted/`` become DSON props (``models.convert_model``):
    the generated files and the textures take the place of the .obj, its .mtl and its images."""
    objs = [src for src, parts in mapped if parts[0] == "Unsorted" and ext_of(src) == ".obj"]
    if not objs:
        return mapped
    drop: Set[str] = set()
    added = []
    for n, src in enumerate(sorted(objs)):
        try:
            made = models_mod.convert_model(src, stage / ("model%d" % n), scale=scale)
        except models_mod.ModelError as exc:
            warnings.append("model not converted (%s); its files stay under Unsorted" % exc)
            continue
        drop.update(made["consumed"])
        added.extend((s, tuple(rel.split("/"))) for s, rel in made["files"])
        warnings.extend("%s: %s" % (made["label"], note) for note in made["notes"])
        report.models.append({k: made[k] for k in ("label", "vendor", "preset", "vertices", "polygons",
                                                   "size_cm", "scale", "moved_cm", "textures")})
    if report.models:
        # said by the layout for the files that are placed now
        warnings[:] = [w for w in warnings if not w.startswith("no content folder structure for")]
    seen: Set[Tuple[str, ...]] = set()
    out = []
    for src, parts in added + [(s, p) for s, p in mapped if s not in drop]:
        if (src, parts) not in seen:
            seen.add((src, parts))
            out.append((src, parts))
    return out


def import_bundle(source, library, *, overwrite: bool = False, dry_run: bool = False,
                  staging_dir=None, limits: Optional[Limits] = None,
                  name: Optional[str] = None, convert_models: bool = True,
                  model_scale: float = models_mod.DEFAULT_SCALE) -> ProductReport:
    """Unpack ``source`` (zip/rar/7z archive or directory) and merge it into
    the Layfigure library at ``library``.

    * ``overwrite`` - replace library files whose content differs (default:
      keep the existing file and warn).
    * ``dry_run`` - compute and return the full plan; write nothing to the
      library.  Archives are still unpacked, into the system temp dir unless
      ``staging_dir`` is given.
    * ``staging_dir`` - where to unpack.  Default: ``<library>/.layfigure_import-staging``
      (same filesystem, so files are moved rather than copied).
    * ``name`` - product name override (default: Supplement.dsx, else the
      archive/folder name).
    * ``convert_models`` - turn loose ``.obj`` models (with their ``.mtl`` and
      textures, no library structure) into DSON props; see ``models``.
      ``model_scale`` is the centimetres per unit of such a file.

    Returns a ProductReport.  Raises LayfigureImportError subclasses
    (UnsupportedFormatError, NoExtractorError, ExtractionError,
    NoContentError, ManifestError) when nothing could be imported.
    """
    t0 = time.monotonic()
    source, library = Path(source), Path(library)
    limits = limits or Limits()
    if not source.exists():
        raise LayfigureImportError("source %s does not exist" % source)
    if library.exists() and not library.is_dir():
        raise LayfigureImportError("library %s is not a directory" % library)
    is_dir = source.is_dir()
    if is_dir:
        if library.exists() and (_is_within(source, library) or _is_within(library, source)):
            raise LayfigureImportError(
                "source folder %s overlaps the library %s" % (source, library))
    else:
        kind = detect_kind(source)
        if kind == "exe":
            raise UnsupportedFormatError(
                "%s is a Windows executable/installer and cannot be unpacked; run it on "
                "Windows (or Wine) and import the folder it installs" % source.name)
        if kind == "unknown":
            raise UnsupportedFormatError(
                "%s is not a supported archive (zip, rar, 7z) or a directory" % source.name)

    manifest_path = library / MANIFEST_NAME
    manifest = load_manifest(manifest_path)   # fail early on a corrupt manifest

    report = ProductReport(source=str(source), library=str(library), dry_run=dry_run,
                           status="dry-run" if dry_run else "imported")
    warnings: List[str] = []

    created_staging_root = False
    if staging_dir is not None:
        staging_root = Path(staging_dir)
    elif dry_run:
        staging_root = Path(tempfile.gettempdir())
    else:
        staging_root = library / STAGING_DIRNAME
    if not staging_root.exists():
        staging_root.mkdir(parents=True, exist_ok=True)
        created_staging_root = True
    stage = Path(tempfile.mkdtemp(prefix="ia-", dir=str(staging_root)))
    stage_prefix = str(stage) + os.sep

    try:
        sha = sha256_tree(source) if is_dir else sha256_file(source)
        budget = Budget(limits)
        exclude: Set[str] = set()
        tops: List[Tuple[str, int]] = []
        nested_names: List[str] = []
        counter = 0
        if is_dir:
            tops.append((str(source), 0))
        else:
            dest = stage / "a0"
            extract_archive(source, dest, budget, warnings)
            tops.append((str(dest), 1))

        # nested archives: each is unpacked into its own staging tree
        i = 0
        while i < len(tops):
            top, depth = tops[i]
            i += 1
            for src, rel in layout_mod._walk_files(top, exclude):
                if ext_of(rel[-1]) not in ARCHIVE_EXTS:
                    continue
                if detect_kind(src) not in ("zip", "rar", "7z"):
                    continue
                exclude.add(src)
                shown = "/".join(rel)
                if depth >= limits.max_depth:
                    warnings.append("nested archive %s not unpacked: nesting limit (%d) reached"
                                    % (shown, limits.max_depth))
                    continue
                counter += 1
                dest = stage / ("a%d" % counter)
                try:
                    extract_archive(src, dest, budget, warnings)
                except LayfigureImportError as exc:
                    warnings.append("nested archive %s could not be unpacked: %s" % (shown, exc))
                    shutil.rmtree(dest, ignore_errors=True)
                    continue
                nested_names.append(rel[-1])
                tops.append((str(dest), depth + 1))
                if not is_dir or src.startswith(stage_prefix):
                    try:
                        os.unlink(src)   # free staging space; it is our copy
                    except OSError:
                        pass

        # ---- product identity -------------------------------------------
        supplements: List[str] = []
        for top, _ in tops:
            supplements.extend(_find_supplement_names(top, exclude))
        supplements = list(dict.fromkeys(supplements))
        stem = source.name if is_dir else source.stem
        if name:
            product_name = name
        elif len(supplements) == 1:
            product_name = supplements[0]
        else:
            product_name = stem
            if len(supplements) > 1:
                warnings.append("bundle contains %d DAZ Install Manager packages (%s); "
                                "recorded as one product" % (len(supplements),
                                                             ", ".join(supplements)))
        group = None
        for cand in [source.name] + (nested_names if len(nested_names) == 1 else []):
            m = _DIM_NAME.match(cand)
            if m:
                group = m.group(1).upper()
                break

        # ---- layout ------------------------------------------------------
        layouts = [layout_mod.analyze(top, product_name, exclude) for top, _ in tops]
        mapped = [(src, parts) for lay in layouts for src, parts in lay.files]
        for lay in layouts:
            warnings.extend(lay.warnings)
        if convert_models:
            mapped = _convert_loose_models(mapped, stage, model_scale, warnings, report)
        has_roots = any(lay.roots for lay in layouts)
        has_content = any(lay.content_files for lay in layouts)
        has_runtime = any(parts[0] == "Runtime" for _, parts in mapped)
        if not mapped or not (has_content or (has_roots and has_runtime)):
            raise NoContentError(
                "no DAZ Studio / Poser content found in %s (no content folders such as "
                "data/, Runtime/, People/ and no .duf/.dsf/Poser files)" % source.name)

        # ---- plan --------------------------------------------------------
        resolver = CaseResolver(library)
        planned: Dict[str, str] = {}
        actions: List[Action] = []
        blocked_cache: Dict[Tuple[str, ...], bool] = {}

        def blocked_by_file(resolved: Tuple[str, ...]) -> Optional[str]:
            for n in range(1, len(resolved)):
                prefix = resolved[:n]
                hit = blocked_cache.get(prefix)
                if hit is None:
                    hit = (resolver.exists_on_disk(prefix)
                           and not os.path.isdir(library.joinpath(*prefix)))
                    blocked_cache[prefix] = hit
                if hit:
                    return "/".join(prefix)
            return None

        for src, parts in mapped:
            clean = tuple(sanitize_component(p) for p in parts)
            if clean != tuple(parts):
                warnings.append("renamed %r to %r (characters not allowed on NTFS)"
                                % ("/".join(parts), "/".join(clean)))
            resolved = resolver.resolve(clean)
            rel = "/".join(resolved)
            if len(resolved) == 1 and rel.lower() == MANIFEST_NAME:
                warnings.append("bundle ships its own %s; ignored" % MANIFEST_NAME)
                continue
            if rel in planned:
                if not _same_content(planned[rel], src):
                    warnings.append("bundle contains two different files for %s "
                                    "(names differ only by case or location); kept the first" % rel)
                continue
            planned[rel] = src
            target = str(library / rel)
            blocker = blocked_by_file(resolved)
            if blocker:
                actions.append(Action("skip", rel, "%s exists in the library as a file" % blocker))
                warnings.append("cannot place %s: %s exists in the library as a file"
                                % (rel, blocker))
            elif resolver.exists_on_disk(resolved):
                if os.path.isdir(target):
                    actions.append(Action("skip", rel, "a folder with this name exists"))
                    warnings.append("cannot place %s: a folder with this name exists" % rel)
                elif _same_content(src, target):
                    actions.append(Action("identical", rel))
                elif overwrite:
                    actions.append(Action("overwrite", rel, "replaced differing file"))
                    warnings.append("overwrote existing file with different content: %s" % rel)
                else:
                    actions.append(Action("conflict", rel, "kept existing file"))
                    warnings.append("conflict: %s already exists with different content; "
                                    "kept the existing file (use --overwrite to replace)" % rel)
            else:
                actions.append(Action("copy", rel))
        report.library_warnings = cap_warnings(resolver.warnings)
        for act in actions:
            if act.op in ("copy", "overwrite"):
                try:
                    report.bytes_planned += os.path.getsize(planned[act.path])
                except OSError:
                    pass

        # ---- execute -----------------------------------------------------
        if not dry_run:
            library.mkdir(parents=True, exist_ok=True)
            made: Set[str] = set()
            tmp_n = 0
            for act in actions:
                if act.op not in ("copy", "overwrite"):
                    continue
                src = planned[act.path]
                target = str(library / act.path)
                parent = os.path.dirname(target)
                try:
                    if parent not in made:
                        os.makedirs(parent, exist_ok=True)
                        made.add(parent)
                    size = os.path.getsize(src)
                    moved = False
                    if src.startswith(stage_prefix):
                        try:
                            os.replace(src, target)
                            moved = True
                            planned[act.path] = target
                        except OSError:
                            moved = False
                    if not moved:
                        tmp_n += 1
                        tmp = os.path.join(parent, ".ia-tmp-%d-%d" % (os.getpid(), tmp_n))
                        try:
                            shutil.copyfile(src, tmp)
                            os.replace(tmp, target)
                        finally:
                            if os.path.exists(tmp):
                                os.unlink(tmp)
                    report.bytes_written += size
                except OSError as exc:
                    warnings.append("failed to write %s: %s" % (act.path, exc))
                    act.op, act.detail = "failed", str(exc)

        # ---- product entry + manifest -----------------------------------
        files = [a.path for a in actions if a.op in ("copy", "overwrite", "identical", "conflict")]
        in_library = {a.path for a in actions
                      if a.op == "conflict" or (not dry_run and a.op != "failed")}

        def reader(rel: str) -> Optional[str]:
            return str(library / rel) if rel in in_library else planned.get(rel)

        def thumb_lookup(rel: str) -> Optional[str]:
            hit = resolver.lookup(rel.split("/"))
            return "/".join(hit) if hit and resolver.exists_on_disk(hit) else None

        # sets modelled at another scale (a unit mix-up): recorded, and said once per set
        scales = scale_mod.product_scale(files, reader)
        warnings.extend(scale_mod.scale_warning(e) for e in scales)

        product_id = choose_product_id(manifest, slugify(product_name), sha)
        previous = next((p for p in manifest["products"] if p.get("sha256") == sha), None) or next(
            (p for p in manifest["products"] if p.get("id") == product_id), None)

        def reader_all(rel: str) -> Optional[str]:      # also the converted files kept from `previous`
            return reader(rel) or (str(library / rel) if (library / rel).is_file() else None)

        product = build_product(
            id=product_id, name=product_name, source=source.name, sha256=sha, files=files,
            reader=reader_all, warnings=warnings, group=group, extra_exists=thumb_lookup,
            previous=previous)
        product.pop("scale", None)
        if scales:
            product["scale"] = scales
        report.product = product
        report.warnings = product["warnings"]
        report.actions = actions
        report.counts = {op: sum(1 for a in actions if a.op == op) for op in OPS}
        if not dry_run:
            upsert_product(manifest, product)
            write_manifest(manifest_path, manifest)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        if created_staging_root or staging_root == library / STAGING_DIRNAME:
            try:
                staging_root.rmdir()   # only succeeds when empty
            except OSError:
                pass
        report.elapsed = time.monotonic() - t0
    return report


def import_many(sources: Sequence, library, **kwargs) -> List[ProductReport]:
    """Import several bundles; one bad bundle never aborts the batch.

    Failures come back as reports with ``status`` ``unsupported``,
    ``no-content`` or ``error`` and the message in ``error``. A warning about the
    library itself (``library_warnings``) is on the first report that met it only."""
    reports = []
    told: Set[str] = set()
    for source in sources:
        t0 = time.monotonic()
        try:
            report = import_bundle(source, library, **kwargs)
            # the library's own problems once per run, with the first product that met them
            report.library_warnings = [w for w in report.library_warnings if w not in told]
            told.update(report.library_warnings)
            reports.append(report)
            continue
        except UnsupportedFormatError as exc:
            status, msg = "unsupported", str(exc)
        except NoContentError as exc:
            status, msg = "no-content", str(exc)
        except LayfigureImportError as exc:
            status, msg = "error", str(exc)
        except OSError as exc:
            status, msg = "error", "%s: %s" % (type(exc).__name__, exc)
        reports.append(ProductReport(
            source=str(source), library=str(library), status=status,
            dry_run=bool(kwargs.get("dry_run")), error=msg,
            warnings=cap_warnings([msg]), elapsed=time.monotonic() - t0))
    return reports
