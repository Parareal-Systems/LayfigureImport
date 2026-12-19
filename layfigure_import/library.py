"""Layfigure library helpers: case-insensitive path resolution, the manifest,
product entries, ``scan`` and ``doctor``."""
from __future__ import annotations

import datetime
import filecmp
import json
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import dson
from .constants import (ARCHIVE_DIRNAME, MANIFEST_FORMAT, MANIFEST_NAME, MANIFEST_VERSION, ext_of,
                        is_dson, is_junk_dir, is_junk_file, is_poser)
from .errors import ManifestError

MAX_WARNINGS = 200


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "product"


def cap_warnings(warnings: Sequence[str]) -> List[str]:
    seen, out = set(), []
    for w in warnings:
        if w not in seen:
            seen.add(w)
            out.append(w)
    if len(out) > MAX_WARNINGS:
        extra = len(out) - MAX_WARNINGS
        out = out[:MAX_WARNINGS] + ["... and %d more warning(s)" % extra]
    return out


# --------------------------------------------------------------------------
# case-insensitive resolution
# --------------------------------------------------------------------------

class CaseResolver:
    """Maps library-relative paths onto the spelling that already exists.

    DAZ paths are case-insensitive; the filesystem may not be.  ``resolve``
    walks a path component by component and reuses whatever spelling is on
    disk (or was handed out earlier in this session), so two siblings that
    differ only by case are never created.
    """

    def __init__(self, root):
        self.root = Path(root)
        self._cache: Dict[Tuple[str, ...], Dict[str, str]] = {}
        self._on_disk: Dict[Tuple[str, ...], set] = {}
        self.warnings: List[str] = []

    def _entries(self, parts: Tuple[str, ...]) -> Dict[str, str]:
        table = self._cache.get(parts)
        if table is None:
            table = {}
            disk = set()
            try:
                names = sorted(os.listdir(self.root.joinpath(*parts)))
            except OSError:
                names = []
            for name in names:
                low = name.lower()
                disk.add(name)
                if low in table:
                    self.warnings.append(
                        "library already has case-colliding entries %r and %r in %s; "
                        "using %r (run 'doctor --fix' to merge them)"
                        % (table[low], name, "/".join(parts) or ".", table[low]))
                else:
                    table[low] = name
            self._cache[parts] = table
            self._on_disk[parts] = disk
        return table

    def resolve(self, parts: Iterable[str]) -> Tuple[str, ...]:
        out: Tuple[str, ...] = ()
        for p in parts:
            table = self._entries(out)
            actual = table.setdefault(p.lower(), p)
            out += (actual,)
        return out

    def lookup(self, parts: Iterable[str]) -> Optional[Tuple[str, ...]]:
        """Like resolve, but returns None when the path is not known."""
        out: Tuple[str, ...] = ()
        for p in parts:
            actual = self._entries(out).get(p.lower())
            if actual is None:
                return None
            out += (actual,)
        return out

    def exists_on_disk(self, parts: Tuple[str, ...]) -> bool:
        if not parts:
            return True
        self._entries(parts[:-1])
        return parts[-1] in self._on_disk.get(parts[:-1], ())


# --------------------------------------------------------------------------
# manifest
# --------------------------------------------------------------------------

def empty_manifest() -> dict:
    return {"format": MANIFEST_FORMAT, "version": MANIFEST_VERSION, "products": []}


def load_manifest(path) -> dict:
    """Read a manifest; a missing file yields an empty manifest."""
    path = Path(path)
    if not path.exists():
        return empty_manifest()
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ManifestError("cannot read manifest %s: %s" % (path, exc))
    if not isinstance(data, dict) or data.get("format") != MANIFEST_FORMAT:
        raise ManifestError("%s is not a layfigure-library manifest" % path)
    if data.get("version") != MANIFEST_VERSION:
        raise ManifestError("%s has unsupported manifest version %r"
                            % (path, data.get("version")))
    if not isinstance(data.get("products"), list):
        data["products"] = []
    return data


def write_manifest(path, manifest: dict) -> None:
    """Write atomically: temp file in the same directory, fsync, rename."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%d" % os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(manifest, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def upsert_product(manifest: dict, product: dict) -> None:
    """Replace the entry with the same sha256 (or id), else append."""
    products = manifest["products"]
    for i, existing in enumerate(products):
        same_sha = product.get("sha256") and existing.get("sha256") == product["sha256"]
        if same_sha or existing.get("id") == product["id"]:
            products[i] = product
            # drop any further duplicates of the same archive
            manifest["products"] = products[:i + 1] + [
                p for p in products[i + 1:]
                if not (product.get("sha256") and p.get("sha256") == product["sha256"])
                and p.get("id") != product["id"]]
            return
    products.append(product)


def choose_product_id(manifest: dict, base: str, sha256: Optional[str]) -> str:
    """Stable id: reuse the id of an entry with the same sha256, otherwise
    ``base``; if ``base`` belongs to a different archive, add a sha suffix."""
    for p in manifest["products"]:
        if sha256 and p.get("sha256") == sha256:
            return p["id"]
    taken = {p.get("id"): p.get("sha256") for p in manifest["products"]}
    if base not in taken or taken[base] == sha256:
        return base
    suffix = (sha256 or "")[:8] or "x"
    cand, n = "%s-%s" % (base, suffix), 2
    while cand in taken and taken[cand] != sha256:
        cand = "%s-%s-%d" % (base, suffix, n)
        n += 1
    return cand


# --------------------------------------------------------------------------
# product entries
# --------------------------------------------------------------------------

_FIGURE_RE = re.compile(
    r"^(genesis(\s*\d+)?(\s+(female|male|toon))?|victoria\s*\d+(\.\d+)?|"
    r"michael\s*\d+(\.\d+)?|aiko\s*\d+|hiro\s*\d+|stephanie\s*\d+|the\s+freak\s*\d*|"
    r"kids\s*\d+|david\s*\d+|la\s*femme|l'homme|dawn|dusk)$", re.I)
_GENESIS_N = re.compile(r"^genesis\s*\d+$", re.I)


def figures_from_paths(files: Iterable[str]) -> List[str]:
    """Figure families a product targets, derived from its paths."""
    found: Dict[str, str] = {}

    def add(name: str) -> None:
        name = " ".join(name.split())
        found.setdefault(name.lower(), name)

    for rel in files:
        parts = rel.split("/")
        top = parts[0].lower()
        if top == "people" and len(parts) > 2:
            add(parts[1])
        elif top == "data" and len(parts) > 3 and _FIGURE_RE.match(parts[2].strip()):
            fig = parts[2]
            # Genesis 3/8 store data as data/DAZ 3D/Genesis 8/Female/...
            # (also "Female 8_1", "Male Eyelashes", ...)
            sex = re.match(r"(female|male)\b", parts[3], re.I) if len(parts) > 4 else None
            if _GENESIS_N.match(fig.strip()) and sex:
                fig = "%s %s" % (fig, sex.group(1).title())
            add(fig)
    return sorted(found.values(), key=str.lower)


def ordered_figures(files: Iterable[str], first: Sequence[str] = ()) -> List[str]:
    """``figures_from_paths``, with the figures named in ``first`` kept in front in that order.

    A product keeps the figures it was made for ahead of "Genesis 9" once its content has
    been converted, so ``figures[0]`` stays what the product was made for."""
    found = figures_from_paths(files)
    low = {f.lower(): f for f in found}
    head = []
    for f in first:
        hit = low.get(str(f).lower())
        if hit and hit not in head:
            head.append(hit)
    return head + [f for f in found if f not in head]


def formats_from_paths(files: Iterable[str]) -> List[str]:
    """``dson`` / ``poser`` when such files are present; ``other`` when the
    product contains neither (textures or documentation only)."""
    has_dson = has_poser = False
    for rel in files:
        if is_dson(rel):
            has_dson = True
        elif is_poser(rel):
            has_poser = True
        if has_dson and has_poser:
            break
    out = []
    if has_dson:
        out.append("dson")
    if has_poser:
        out.append("poser")
    return out or ["other"]


def build_loadable(files: Sequence[str], reader: Callable[[str], Optional[str]],
                   extra_exists: Optional[Callable[[str], Optional[str]]] = None) -> List[dict]:
    """User-facing .duf files outside ``data/`` with type and thumbnail.

    ``reader(rel)`` returns a filesystem path from which the file can be read
    (staging copy or library copy).  ``extra_exists(rel)`` may resolve a
    thumbnail that is in the library but not part of this product.
    """
    by_lower = {f.lower(): f for f in files}
    out = []
    for rel in sorted(files, key=str.lower):
        if ext_of(rel) != ".duf":
            continue
        if rel.split("/", 1)[0].lower() == "data":
            continue
        src = reader(rel)
        typ = dson.read_asset_type(src) if src else None
        stem = rel[:-4]
        thumb = None
        for cand in (rel + ".png", stem + ".png", stem + ".jpg"):
            hit = by_lower.get(cand.lower())
            if hit is None and extra_exists is not None:
                hit = extra_exists(cand)
            if hit:
                thumb = hit
                break
        out.append({"path": rel, "type": typ,
                    "name": os.path.basename(stem), "thumbnail": thumb})
    return out


def build_product(*, id: str, name: str, source: Optional[str], sha256: Optional[str],
                  files: Sequence[str], reader: Callable[[str], Optional[str]],
                  warnings: Sequence[str] = (), group: Optional[str] = None,
                  extra_exists: Optional[Callable[[str], Optional[str]]] = None,
                  installed: Optional[str] = None, previous: Optional[dict] = None) -> dict:
    """``previous``: the entry this one replaces. What a conversion or the scale check added to
    it is kept: the converted files (``genesis9``; those in ``files`` or that ``extra_exists``
    still finds in the library), the order of ``figures`` and ``scale``."""
    files = set(files)
    genesis9: Dict[str, List[str]] = {}
    first: List[str] = []
    if previous:
        own = {f.lower(): f for f in files}
        for src, made in (previous.get("genesis9") or {}).items():
            kept = []
            for f in made:
                hit = own.get(str(f).lower()) or (extra_exists(f) if extra_exists else None)
                if hit:
                    kept.append(hit)
            if kept:
                genesis9[src] = sorted(set(kept), key=str.lower)
        converted = {f for made in genesis9.values() for f in made}
        first = ordered_figures(files - converted, previous.get("figures") or ())
        files |= converted
    files = sorted(files, key=str.lower)
    formats = formats_from_paths(files)
    warnings = list(warnings)
    if "poser" in formats and "dson" not in formats:
        warnings.append(
            "Poser-only content: files were copied but Layfigure cannot load them "
            "(it reads DSON .duf/.dsf only; Layfigure Import does not convert Poser formats)")
    elif formats == ["other"]:
        warnings.append("no DSON or Poser content files in this product "
                        "(textures/documentation only)")
    product = {
        "id": id,
        "name": name,
        "source": source,
        "sha256": sha256,
        "installed": installed or now_iso(),
        "group": group,
        "files": files,
        "formats": formats,
        "figures": ordered_figures(files, first),
        "loadable": build_loadable(files, reader, extra_exists),
        "warnings": cap_warnings(warnings),
    }
    if genesis9:
        product["genesis9"] = genesis9
    if previous and previous.get("scale"):
        product["scale"] = previous["scale"]
    return product


def register_converted(library, files_by_source: Dict[str, Sequence[str]], *, write: bool = True) -> dict:
    """List converted files in the manifest entry of the product they were made from.

    ``files_by_source``: library-relative source file (the older wearable or character preset, the
    Poser file) -> the files a conversion wrote for it, as the converters report them ("files").
    The owner is the product whose ``files`` hold the source. Its ``files`` and ``loadable`` gain
    the new files, ``genesis9`` records source -> files made from it, and ``figures`` gains what
    the new files are for (Genesis 9) behind the figures it had.

    Returns ``{"products": [ids changed], "unowned": [files whose source no product lists]}``.
    """
    library = Path(library)
    mpath = library / MANIFEST_NAME
    manifest = load_manifest(mpath)
    owner: Dict[str, dict] = {}
    for p in sorted(manifest["products"], key=lambda q: not q.get("sha256")):     # imported products first
        for f in p.get("files", []):
            owner.setdefault(str(f).lower(), p)
    changed: Dict[str, dict] = {}
    unowned: List[str] = []
    for src, made in files_by_source.items():
        src = str(src).lstrip("/")
        new = [f for f in (str(m).lstrip("/") for m in made) if (library / f).is_file()]
        if not new:
            continue
        p = owner.get(src.lower())
        if p is None:
            unowned.extend(new)
            continue
        have = {f.lower() for f in p.get("files", [])}
        p["files"] = sorted(list(p.get("files", [])) + [f for f in dict.fromkeys(new) if f.lower() not in have],
                            key=str.lower)
        g9 = p.setdefault("genesis9", {})
        g9[src] = sorted(set(g9.get(src, [])) | set(new), key=str.lower)
        changed[p["id"]] = p
    for p in changed.values():
        by_lower = {f.lower(): f for f in p["files"]}
        p["loadable"] = build_loadable(
            p["files"], lambda rel: str(library / rel) if (library / rel).is_file() else None,
            lambda rel: by_lower.get(rel.lower()))
        p["figures"] = ordered_figures(p["files"], p.get("figures") or ())
    if changed and write:
        write_manifest(mpath, manifest)
    return {"products": sorted(changed), "unowned": sorted(set(unowned), key=str.lower)}


# --------------------------------------------------------------------------
# scan: (re)build the manifest of an existing library
# --------------------------------------------------------------------------

def walk_library(library) -> List[str]:
    """All content files of a library as relative POSIX paths.

    Skips the manifest, junk files, dot-folders (staging dirs, DAZ's
    ``.daz_library`` lock folder) and the top-level ``archive/`` of imported bundles."""
    library = str(library)
    out = []
    for dirpath, dirnames, filenames in os.walk(library, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith(".") and not is_junk_dir(d)
                             and not os.path.islink(os.path.join(dirpath, d)))
        rel_dir = os.path.relpath(dirpath, library)
        rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
        if not rel_dir:
            dirnames[:] = [d for d in dirnames if d.lower() != ARCHIVE_DIRNAME]
        for f in sorted(filenames):
            if is_junk_file(f) or f.startswith("."):
                continue
            if not rel_dir and (f == MANIFEST_NAME or f.startswith(MANIFEST_NAME + ".tmp-")):
                continue
            out.append(rel_dir + "/" + f if rel_dir else f)
    return out


def _parse_dim_support(path) -> List[Tuple[str, List[str]]]:
    """Parse a DIM ``Runtime/Support/*.dsx`` file -> [(product name, [paths])]."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return []
    out = []
    for prod in root.iter("Product"):
        name = prod.get("VALUE") or ""
        paths = []
        for tag in ("Asset", "SupportAsset"):
            for el in prod.iter(tag):
                v = el.get("VALUE")
                if v:
                    paths.append(urllib.parse.unquote(v).replace("\\", "/").lstrip("/"))
        sa = prod.find("SupportAssets")
        if sa is not None and sa.get("VALUE"):
            paths.append(sa.get("VALUE").lstrip("/"))
        out.append((name, paths))
    return out


def scan_library(library, *, manifest_out=None, write: bool = True) -> dict:
    """(Re)build ``layfigure_library.json`` for an unpacked library.

    Nothing in the library is modified except the manifest itself, and not
    even that when ``manifest_out`` points elsewhere or ``write`` is False.

    Grouping: products already recorded by an import are kept (minus files
    that have vanished); files listed by DAZ Install Manager metadata in
    ``Runtime/Support/*.dsx`` become one product per metadata file; whatever
    is left becomes a single ``pre-existing`` product.
    """
    library = Path(library)
    if not library.is_dir():
        raise ManifestError("library %s is not a directory" % library)
    all_files = walk_library(library)
    by_lower: Dict[str, str] = {}
    for f in all_files:
        by_lower.setdefault(f.lower(), f)
    claimed: set = set()
    products: List[dict] = []
    used_ids: set = set()

    def reader(rel: str) -> str:
        return str(library / rel)

    def thumb_lookup(rel: str) -> Optional[str]:
        return by_lower.get(rel.lower())

    def unique_id(base: str) -> str:
        cand, n = base, 2
        while cand in used_ids:
            cand = "%s-%d" % (base, n)
            n += 1
        used_ids.add(cand)
        return cand

    # 1. products recorded by earlier imports
    try:
        old = load_manifest(library / MANIFEST_NAME)
    except ManifestError:
        old = empty_manifest()
    imported_claims: set = set()
    for p in old["products"]:
        if not p.get("sha256"):
            continue  # scan-generated entries are rebuilt below
        files = []
        for rel in p.get("files", []):
            # imported products may legitimately share files with each other
            actual = by_lower.get(str(rel).lower())
            if actual:
                files.append(actual)
        if not files:
            continue
        imported_claims.update(files)
        missing = len(p.get("files", [])) - len(files)
        # (older manifests repeat the library's case collisions on every product: 'doctor' lists them)
        warnings = [w for w in p.get("warnings", [])
                    if not w.startswith(("scan:", "library already has case-colliding entries"))]
        if missing:
            warnings.append("scan: %d file(s) recorded at import are no longer present" % missing)
        products.append(build_product(
            id=unique_id(p.get("id") or slugify(p.get("name", "product"))),
            name=p.get("name", ""), source=p.get("source"), sha256=p.get("sha256"),
            files=files, reader=reader, warnings=warnings, group=p.get("group"),
            extra_exists=thumb_lookup, installed=p.get("installed"), previous=p))

    claimed.update(imported_claims)

    # 2. DAZ Install Manager metadata
    support_dir = None
    for f in all_files:
        parts = f.split("/")
        if len(parts) == 3 and parts[0].lower() == "runtime" and parts[1].lower() == "support":
            support_dir = "/".join(parts[:2])
            break
    if support_dir:
        dsx = [f for f in all_files
               if f.startswith(support_dir + "/") and f.count("/") == 2 and ext_of(f) == ".dsx"]
        for meta in dsx:
            parsed = _parse_dim_support(library / meta)
            if not parsed:
                continue
            stem = meta[:-4]
            name = parsed[0][0] or os.path.basename(stem)
            files = []
            for _, paths in parsed:
                for rel in paths:
                    actual = by_lower.get(rel.lower())
                    if actual and actual not in claimed and actual not in files:
                        files.append(actual)
            for f in all_files:  # the metadata file, its script and icon
                if f.startswith(stem + ".") and f not in claimed and f not in files:
                    files.append(f)
            if not files:
                continue
            claimed.update(files)
            products.append(build_product(
                id=unique_id(slugify(os.path.basename(stem))), name=name, source=None,
                sha256=None, files=files, reader=reader, extra_exists=thumb_lookup,
                warnings=["scan: grouped from DAZ Install Manager metadata %s" % meta]))

    # 3. everything else
    rest = [f for f in all_files if f not in claimed]
    if rest:
        products.append(build_product(
            id=unique_id("pre-existing"), name="Pre-existing content", source=None,
            sha256=None, files=rest, reader=reader, extra_exists=thumb_lookup,
            warnings=["scan: files not attributable to a known product"]))

    manifest = empty_manifest()
    manifest["products"] = products
    if write:
        write_manifest(manifest_out or (library / MANIFEST_NAME), manifest)
    return manifest


# --------------------------------------------------------------------------
# doctor: case collisions
# --------------------------------------------------------------------------

def find_case_collisions(library) -> List[dict]:
    """Report sibling entries that differ only by case.

    Returns ``[{"dir": rel, "names": [...], "kinds": [...]}, ...]``.
    Read-only."""
    library = str(library)
    out = []
    for dirpath, dirnames, filenames in os.walk(library, followlinks=False):
        if dirpath == library:
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        dirnames.sort()
        groups: Dict[str, List[Tuple[str, str]]] = {}
        for d in dirnames:
            groups.setdefault(d.lower(), []).append((d, "dir"))
        for f in sorted(filenames):
            groups.setdefault(f.lower(), []).append((f, "file"))
        rel = os.path.relpath(dirpath, library)
        rel = "" if rel == "." else rel.replace(os.sep, "/")
        for low in sorted(groups):
            g = groups[low]
            if len(g) > 1:
                out.append({"dir": rel, "names": [n for n, _ in g],
                            "kinds": [k for _, k in g]})
    return out


def _count_files(path: str) -> int:
    return sum(len(fs) for _, _, fs in os.walk(path))


def _ci_listing(path: str) -> Dict[str, str]:
    table: Dict[str, str] = {}
    for name in sorted(os.listdir(path)):
        table.setdefault(name.lower(), name)
    return table


def _merge_dir(src: str, dst: str, log: dict) -> None:
    listing = _ci_listing(dst)
    for name in sorted(os.listdir(src)):
        s = os.path.join(src, name)
        match = listing.get(name.lower())
        if match is None:
            os.rename(s, os.path.join(dst, name))
            listing[name.lower()] = name
            log["moved"] += 1
            continue
        d = os.path.join(dst, match)
        s_dir = os.path.isdir(s) and not os.path.islink(s)
        d_dir = os.path.isdir(d) and not os.path.islink(d)
        if s_dir and d_dir:
            _merge_dir(s, d, log)
        elif not s_dir and not d_dir and filecmp.cmp(s, d, shallow=False):
            os.unlink(s)
            log["duplicates_removed"] += 1
        else:
            log["unresolved"].append("%s vs %s (different content or kind; left in place)" % (s, d))
    try:
        os.rmdir(src)
        log["dirs_removed"] += 1
    except OSError:
        pass


def fix_case_collisions(library) -> dict:
    """Merge case-colliding siblings in place.

    Directories are merged into the spelling holding the most files (ties:
    first in sort order).  Identical files are de-duplicated; files that
    differ are left untouched and listed under ``unresolved``.
    """
    library = str(library)
    log = {"merged": [], "moved": 0, "duplicates_removed": 0, "dirs_removed": 0,
           "unresolved": []}

    def process(dirpath: str, top: bool) -> None:
        groups: Dict[str, List[str]] = {}
        for name in sorted(os.listdir(dirpath)):
            if top and name.startswith("."):
                continue
            groups.setdefault(name.lower(), []).append(name)
        for low in sorted(groups):
            names = groups[low]
            if len(names) < 2:
                continue
            paths = [os.path.join(dirpath, n) for n in names]
            are_dirs = [os.path.isdir(p) and not os.path.islink(p) for p in paths]
            if all(are_dirs):
                keep = max(names, key=lambda n: (_count_files(os.path.join(dirpath, n)),
                                                 -names.index(n)))
                for n in names:
                    if n != keep:
                        _merge_dir(os.path.join(dirpath, n), os.path.join(dirpath, keep), log)
                        log["merged"].append("%s -> %s" % (
                            os.path.relpath(os.path.join(dirpath, n), library),
                            os.path.relpath(os.path.join(dirpath, keep), library)))
            elif not any(are_dirs):
                keep = paths[0]
                for p in paths[1:]:
                    if filecmp.cmp(keep, p, shallow=False):
                        os.unlink(p)
                        log["duplicates_removed"] += 1
                    else:
                        log["unresolved"].append(
                            "%s vs %s (files differ; left in place)" % (keep, p))
            else:
                log["unresolved"].append(
                    "%s: file and directory share a name (%s)" % (dirpath, ", ".join(names)))
        for name in sorted(os.listdir(dirpath)):
            if top and name.startswith("."):
                continue
            full = os.path.join(dirpath, name)
            if os.path.isdir(full) and not os.path.islink(full):
                process(full, False)

    process(library, True)
    log["remaining"] = find_case_collisions(library)
    return log
