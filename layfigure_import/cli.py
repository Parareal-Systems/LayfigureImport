"""Command line interface: ``python -m layfigure_import``."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from .constants import MANIFEST_NAME
from .errors import LayfigureImportError
from .extract import Limits
from .importer import ProductReport, import_many
from .library import find_case_collisions, fix_case_collisions, register_converted, scan_library

SUBCOMMANDS = ("import", "scan", "doctor", "refit", "characters", "poser", "humanoid")


def _import_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m layfigure_import",
        description="Unpack DAZ Studio / Poser bundles (zip, rar, 7z, folders) and merge "
                    "them into a Layfigure library.  Other commands: 'scan', 'doctor', 'refit', "
                    "'characters', 'poser' (see 'python -m layfigure_import scan --help').")
    p.add_argument("sources", nargs="+", metavar="archive-or-dir",
                   help="archives or already-unpacked folders to import")
    p.add_argument("--library", required=True, help="Layfigure library root (created if missing)")
    p.add_argument("--dry-run", action="store_true",
                   help="print the plan; write nothing to the library")
    p.add_argument("--overwrite", action="store_true",
                   help="replace library files whose content differs (default: keep existing)")
    p.add_argument("--json", action="store_true", help="machine-readable report on stdout")
    p.add_argument("--staging-dir", default=None,
                   help="where to unpack (default: <library>/%s, or the system temp dir "
                        "with --dry-run)" % ".layfigure_import-staging")
    p.add_argument("--max-depth", type=int, default=Limits.max_depth,
                   help="nesting limit for archives inside archives (default %(default)s)")
    p.add_argument("--verbose", "-v", action="store_true", help="list every file action")
    p.add_argument("--no-refit", action="store_true",
                   help="skip the automatic Genesis 9 refit of older-generation wearables")
    p.add_argument("--no-models", action="store_true",
                   help="leave loose .obj models as they are instead of converting them to DSON props")
    p.add_argument("--model-scale", type=float, default=100.0, metavar="CM",
                   help="centimetres per unit of a loose .obj model (default %(default)s: metres)")
    p.add_argument("--no-characters", action="store_true",
                   help="skip the automatic conversion of older-generation characters to Genesis 9")
    p.add_argument("--base-library", action="append", default=[], metavar="DIR",
                   help="another library to read the Genesis 9 base figure from (repeatable)")
    arch = p.add_mutually_exclusive_group()
    arch.add_argument("--archive", dest="archive", action="store_true", default=None,
                      help="afterwards, move the imported bundle files into <library>/archive without asking")
    arch.add_argument("--no-archive", dest="archive", action="store_false",
                      help="leave the imported bundle files where they are without asking")
    p.add_argument("--version", action="version", version=__version__)
    return p


def _characters_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m layfigure_import characters",
        description="Convert characters made for Genesis, Genesis 2/3/8 into Genesis 9 "
                    "characters: a shape morph, the skin baked onto Genesis 9's UVs and a "
                    "preset under People/Genesis 9/Characters/Converted/. Needs Blender and "
                    "the Genesis 9 Starter Essentials in the library.")
    p.add_argument("library_pos", nargs="?", metavar="library", help="library root")
    p.add_argument("--library", help="library root holding the characters")
    p.add_argument("--base-library", action="append", default=[], metavar="DIR",
                   help="another library to read from, e.g. one holding Genesis 9 (repeatable)")
    p.add_argument("--out", default=None, metavar="DIR",
                   help="where to write the converted files (default: the library)")
    p.add_argument("--character", action="append", default=[], metavar="REL",
                   help="library-relative character .duf to convert (default: all that need it; of "
                        "one saved for several figures, the newest figure's)")
    p.add_argument("--resolution", type=int, default=2048, metavar="PX",
                   help="size of the baked skin maps (default %(default)s)")
    p.add_argument("--no-bake", action="store_true", help="convert the shape only, not the skin")
    p.add_argument("--overwrite", action="store_true", help="redo characters already converted")
    p.add_argument("--blender", default=None, help="Blender executable (default: from PATH)")
    p.add_argument("--layfigure", default=None, help="path to the Layfigure folder")
    p.add_argument("--verbose", "-v", action="store_true", help="show progress per character")
    p.add_argument("--json", action="store_true")
    return p


def _refit_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m layfigure_import refit",
        description="Refit and re-rig wearables made for Genesis, Genesis 2/3/8 onto "
                    "Genesis 9 and file them under People/Genesis 9/. Needs Blender and "
                    "the Genesis 9 Starter Essentials in the library.")
    p.add_argument("library_pos", nargs="?", metavar="library", help="library root")
    p.add_argument("--library", help="library root (converted files are written here)")
    p.add_argument("--base-library", action="append", default=[], metavar="DIR",
                   help="another library to read from, e.g. one holding Genesis 9 (repeatable)")
    p.add_argument("--preset", action="append", default=[], metavar="REL",
                   help="library-relative wearable .duf to convert (default: all that need it)")
    p.add_argument("--overwrite", action="store_true", help="redo items already converted")
    p.add_argument("--blender", default=None, help="Blender executable (default: from PATH)")
    p.add_argument("--layfigure", default=None, help="path to the Layfigure folder")
    p.add_argument("--json", action="store_true")
    return p


def _humanoid_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m layfigure_import humanoid",
        description="Turn generated humanoid models (.glb / .gltf / .obj: one character as a single "
                    "textured mesh, best in a T-pose) into Genesis 9 content: clothing and hair "
                    "as wearables rigged to Genesis 9, the face as a head morph. Needs Blender and "
                    "the Genesis 9 Starter Essentials; the head morph also needs the optional "
                    "dependency in requirements.txt.")
    p.add_argument("models", nargs="+", metavar="model", help="model files to convert")
    p.add_argument("--library", required=True, help="library root (Genesis 9 is read from it)")
    p.add_argument("--base-library", action="append", default=[], metavar="DIR",
                   help="another library to read from, e.g. one holding Genesis 9 (repeatable)")
    p.add_argument("--out", default=None, metavar="DIR",
                   help="where to write the converted files (default: the library)")
    p.add_argument("--name", default=None, help="name for the result (one model only; default: from the file)")
    p.add_argument("--faces", type=int, default=200000, metavar="N",
                   help="polygons of the rigged copy (default %(default)s)")
    p.add_argument("--no-head-morph", action="store_true", help="do not make the Genesis 9 head morph")
    p.add_argument("--overwrite", action="store_true", help="redo models already converted")
    p.add_argument("--blender", default=None, help="Blender executable (default: from PATH)")
    p.add_argument("--layfigure", default=None, help="path to the Layfigure folder")
    p.add_argument("--verbose", "-v", action="store_true", help="show progress per model")
    p.add_argument("--json", action="store_true")
    return p


def _poser_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m layfigure_import poser",
        description="Convert Poser generation-4 items (clothing and props for Victoria 4, "
                    "Michael 4, The Kids 4 and relatives, .cr2/.pp2 under Runtime/Libraries) "
                    "to Genesis 9 DSON files, and their .pz2 material poses to material "
                    "presets. Needs Blender, and the Genesis and Genesis 9 Starter Essentials.")
    p.add_argument("library_pos", nargs="?", metavar="library", help="library root")
    p.add_argument("--library", help="library root holding the Poser files")
    p.add_argument("--base-library", action="append", default=[], metavar="DIR",
                   help="another library to read from, e.g. one holding Genesis / Genesis 9 (repeatable)")
    p.add_argument("--out", default=None, metavar="DIR",
                   help="where to write the converted files (default: the library)")
    p.add_argument("--item", action="append", default=[], metavar="REL",
                   help="library-relative .cr2/.pp2/.pz2 to convert (default: all without a DSON twin)")
    p.add_argument("--overwrite", action="store_true", help="redo items already converted")
    p.add_argument("--blender", default=None, help="Blender executable (default: from PATH)")
    p.add_argument("--layfigure", default=None, help="path to the Layfigure folder")
    p.add_argument("--json", action="store_true")
    return p


def _scan_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m layfigure_import scan",
        description="(Re)build %s for an existing unpacked library without importing "
                    "anything." % MANIFEST_NAME)
    p.add_argument("library_pos", nargs="?", metavar="library", help="library root")
    p.add_argument("--library", help="library root")
    p.add_argument("--manifest-out", default=None,
                   help="write the manifest here instead of <library>/%s (nothing is "
                        "written into the library)" % MANIFEST_NAME)
    p.add_argument("--dry-run", action="store_true", help="do not write the manifest")
    p.add_argument("--json", action="store_true", help="print the manifest as JSON")
    return p


def _doctor_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m layfigure_import doctor",
        description="Report sibling folders/files that differ only by case.")
    p.add_argument("library_pos", nargs="?", metavar="library", help="library root")
    p.add_argument("--library", help="library root")
    p.add_argument("--fix", action="store_true",
                   help="merge colliding folders in place (modifies the library)")
    p.add_argument("--json", action="store_true")
    return p


def _human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return "%.1f %s" % (size, unit) if unit != "B" else "%d B" % n
        size /= 1024
    return "%d B" % n


def _print_report(r: ProductReport, verbose: bool, out=None) -> None:
    out = out or sys.stdout
    if not r.ok:
        out.write("[%s] %s\n    %s\n" % (r.status.upper(), r.source, r.error))
        return
    p = r.product or {}
    c = r.counts
    tag = "DRY-RUN" if r.dry_run else "OK"
    out.write("[%s] %s\n" % (tag, r.source))
    out.write("    product : %s (id %s)\n" % (p.get("name"), p.get("id")))
    out.write("    formats : %s   figures: %s\n"
              % (", ".join(p.get("formats", [])), ", ".join(p.get("figures", [])) or "-"))
    verb = "would copy" if r.dry_run else "copied"
    out.write("    files   : %d total; %s %d, identical %d, conflicts kept %d, "
              "overwritten %d, skipped %d, failed %d\n"
              % (len(p.get("files", [])), verb, c.get("copy", 0), c.get("identical", 0),
                 c.get("conflict", 0), c.get("overwrite", 0), c.get("skip", 0),
                 c.get("failed", 0)))
    out.write("    loadable: %d   %s: %s   time: %.1fs\n"
              % (len(p.get("loadable", [])), "would write" if r.dry_run else "written",
                 _human(r.bytes_planned if r.dry_run else r.bytes_written), r.elapsed))
    if verbose or r.dry_run:
        acts = r.actions if verbose else [a for a in r.actions if a.op != "copy"][:50]
        for a in acts:
            out.write("      %-9s %s%s\n" % (a.op, a.path, "  (%s)" % a.detail if a.detail else ""))
        if not verbose:
            copies = [a for a in r.actions if a.op == "copy"]
            for a in copies[:20]:
                out.write("      %-9s %s\n" % (a.op, a.path))
            if len(copies) > 20:
                out.write("      ... and %d more file(s) to copy (use -v to list all)\n"
                          % (len(copies) - 20))
    for m in r.models:
        out.write("    model   : %s -> %s  (%d vertices, %d polygons, %s cm at %g cm per unit, "
                  "%d texture(s))\n"
                  % (m["label"], m["preset"], m["vertices"], m["polygons"],
                     " x ".join("%g" % c for c in m["size_cm"]), m["scale"], m["textures"]))
    for s in p.get("scale", []):
        out.write("    scale   : %s is %gx life size (scale by %g)\n"
                  % (s["path"], 1.0 / s["factor"], s["factor"]))
    shown = r.warnings if verbose else r.warnings[:15]
    for w in shown:
        out.write("    warning: %s\n" % w)
    if len(r.warnings) > len(shown):
        out.write("    ... and %d more warning(s) (use -v, or see the manifest)\n"
                  % (len(r.warnings) - len(shown)))


def _cmd_import(argv: List[str]) -> int:
    args = _import_parser().parse_args(argv)
    limits = Limits(max_depth=args.max_depth)
    reports = import_many(args.sources, args.library, overwrite=args.overwrite,
                          dry_run=args.dry_run, staging_dir=args.staging_dir, limits=limits,
                          convert_models=not args.no_models, model_scale=args.model_scale)
    if args.json:
        json.dump([r.to_dict() for r in reports], sys.stdout, indent=1, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        for r in reports:
            _print_report(r, args.verbose)
        ok = sum(1 for r in reports if r.ok)
        sys.stdout.write("%d of %d source(s) %s\n"
                         % (ok, len(reports), "planned" if args.dry_run else "imported"))
        for r in reports:                    # about the library, not a product: once per run
            for w in r.library_warnings:
                sys.stdout.write("library warning: %s\n" % w)
    if not args.dry_run:
        _maybe_archive(reports, args.library, args.archive, quiet=args.json)
    if not args.dry_run and any(r.ok for r in reports):
        within = imported_files(reports)
        if not args.no_refit:
            _auto_convert("refit", args.library, args.base_library, quiet=args.json, within=within)
        if not args.no_characters:
            _auto_convert("characters", args.library, args.base_library, quiet=args.json, within=within)
    return 0 if all(r.ok for r in reports) else 1


def _maybe_archive(reports, library, answer, quiet=False) -> None:
    """Offer to put the imported bundle files away in ``<library>/archive``: ``answer`` True / False
    decides without asking; None asks when there is someone at the terminal to answer."""
    from . import archive
    sources = archive.archivable(reports)
    if not sources or answer is False:
        return
    if answer is None:
        if quiet or not (sys.stdin.isatty() and sys.stdout.isatty()):
            return
        sys.stdout.write("Archive %d imported file(s) into %s? [y/N] "
                         % (len(sources), archive.archive_dir(library)))
        sys.stdout.flush()
        try:
            if sys.stdin.readline().strip().lower() not in ("y", "yes"):
                return
        except (EOFError, KeyboardInterrupt):
            sys.stdout.write("\n")
            return
    records = archive.archive_sources(sources, library)
    if not quiet:
        sys.stdout.write(archive.summary(records, library))


def _record_converted(out, result) -> None:
    """List what a conversion wrote in the manifest of ``out``: with the product each file was
    made from, or, for sources no product lists, by a rescan."""
    out = Path(out)
    if not (out / MANIFEST_NAME).is_file() or not result.get("files"):
        return
    if register_converted(out, result["files"])["unowned"]:
        scan_library(out)


def imported_files(reports) -> List[str]:
    """The library files the imported products hold that a conversion could take (see
    ``launcher.convertible``)."""
    from .convert import launcher
    files = []
    for r in reports:
        if r.status == "imported" and r.product:
            files += r.product.get("files") or []
    return sorted(set(launcher.convertible(files)))


def _auto_convert(what, library, base_libraries, quiet=False, within=None) -> None:
    """After an import, bring older-generation wearables ("refit") or characters onto Genesis 9
    if we can: only among ``within`` (the files just imported), or the whole library when None."""
    from .convert import launcher
    label = "Genesis 9 refit" if what == "refit" else "Character conversion"
    if within is not None and not within:
        if not quiet:
            sys.stdout.write("%s: nothing in the imported bundle(s) to bring onto Genesis 9\n" % label)
        return
    try:
        result = getattr(launcher, what)(library, extra_roots=base_libraries, within=within)
    except launcher.RefitUnavailable as exc:
        sys.stderr.write("%s not run: %s\n" % (label, exc))
        return
    _record_converted(library, result)       # the manifest should list the new files
    if not quiet:
        summary = launcher.summarize if what == "refit" else launcher.summarize_characters
        sys.stdout.write(summary(result) + "\n")


def _cmd_refit(argv: List[str]) -> int:
    from .convert import launcher
    parser = _refit_parser()
    args = parser.parse_args(argv)
    library = _library_arg(parser, args)
    try:
        result = launcher.refit(library, extra_roots=args.base_library, presets=args.preset,
                                overwrite=args.overwrite, blender=args.blender, layfigure=args.layfigure)
    except launcher.RefitUnavailable as exc:
        raise LayfigureImportError(str(exc))
    _record_converted(library, result)
    if args.json:
        json.dump(result, sys.stdout, indent=1, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(launcher.summarize(result) + "\n")
    return 1 if result["failed"] else 0


def _cmd_characters(argv: List[str]) -> int:
    from .convert import launcher
    parser = _characters_parser()
    args = parser.parse_args(argv)
    library = _library_arg(parser, args)
    try:
        result = launcher.characters(
            library, extra_roots=args.base_library, out=args.out, presets=args.character,
            overwrite=args.overwrite, resolution=args.resolution, bake=not args.no_bake,
            blender=args.blender, layfigure=args.layfigure, verbose=args.verbose and not args.json)
    except launcher.RefitUnavailable as exc:
        raise LayfigureImportError(str(exc))
    _record_converted(Path(args.out) if args.out else library, result)
    if args.json:
        json.dump(result, sys.stdout, indent=1, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(launcher.summarize_characters(result) + "\n")
    return 1 if result["failed"] else 0


def _cmd_humanoid(argv: List[str]) -> int:
    from .convert import launcher
    parser = _humanoid_parser()
    args = parser.parse_args(argv)
    if args.name and len(args.models) > 1:
        parser.error("--name names one model; give one model file with it")
    try:
        result = launcher.humanoid(
            args.library, args.models, extra_roots=args.base_library, out=args.out, name=args.name,
            faces=args.faces, overwrite=args.overwrite, head=not args.no_head_morph,
            blender=args.blender, layfigure=args.layfigure, verbose=args.verbose and not args.json)
    except launcher.RefitUnavailable as exc:
        raise LayfigureImportError(str(exc))
    out = Path(args.out) if args.out else Path(args.library)
    if (out / MANIFEST_NAME).is_file() and result.get("files"):
        scan_library(out)                    # the sources are not library files: nothing to register them with
    if args.json:
        json.dump(result, sys.stdout, indent=1, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(launcher.summarize_humanoid(result) + "\n")
    return 1 if result["failed"] else 0


def _cmd_poser(argv: List[str]) -> int:
    from .convert import launcher
    parser = _poser_parser()
    args = parser.parse_args(argv)
    library = _library_arg(parser, args)
    try:
        result = launcher.poser(library, extra_roots=args.base_library, out=args.out, items=args.item,
                                overwrite=args.overwrite, blender=args.blender, layfigure=args.layfigure)
    except launcher.RefitUnavailable as exc:
        raise LayfigureImportError(str(exc))
    _record_converted(Path(args.out) if args.out else library, result)
    if args.json:
        json.dump(result, sys.stdout, indent=1, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(launcher.summarize_poser(result) + "\n")
    return 1 if result["failed"] else 0


def _library_arg(parser: argparse.ArgumentParser, args) -> Path:
    lib = args.library or args.library_pos
    if not lib:
        parser.error("a library root is required (--library <root>)")
    return Path(lib)


def scan_summary(library, manifest, *, dry_run=False, manifest_out=None) -> str:
    products = manifest["products"]
    total = sum(len(p["files"]) for p in products)
    loadable = sum(len(p["loadable"]) for p in products)
    lines = ["scanned %s: %d product(s), %d file(s), %d loadable .duf" % (library, len(products), total, loadable)]
    for p in products:
        lines.append("  %-50s %6d files  %5d loadable  [%s]  %s"
                     % (p["id"][:50], len(p["files"]), len(p["loadable"]),
                        ",".join(p["formats"]), ", ".join(p["figures"])))
    if dry_run:
        lines.append("dry-run: manifest not written")
    else:
        lines.append("manifest written to %s" % (manifest_out or Path(library) / MANIFEST_NAME))
    return "\n".join(lines) + "\n"


def doctor(library, fix=False) -> dict:
    library = Path(library)
    if not library.is_dir():
        raise LayfigureImportError("library %s is not a directory" % library)
    collisions = find_case_collisions(library)
    result = {"library": str(library), "collisions": collisions}
    if fix and collisions:
        result["fix"] = fix_case_collisions(library)
    return result


def doctor_summary(result: dict) -> str:
    library, collisions = result["library"], result["collisions"]
    lines = []
    if not collisions:
        lines.append("%s: no case collisions found" % library)
    else:
        lines.append("%s: %d case collision(s)" % (library, len(collisions)))
        for c in collisions:
            lines.append("  in %s: %s" % (
                c["dir"] or ".",
                "  <->  ".join("%r (%s)" % (n, k) for n, k in zip(c["names"], c["kinds"]))))
    if "fix" in result:
        fix = result["fix"]
        lines.append("fix: merged %d folder(s), moved %d entr(ies), removed %d duplicate "
                     "file(s); %d unresolved; %d collision(s) remain"
                     % (len(fix["merged"]), fix["moved"], fix["duplicates_removed"],
                        len(fix["unresolved"]), len(fix["remaining"])))
        lines.extend("  merged %s" % m for m in fix["merged"])
        lines.extend("  unresolved: %s" % u for u in fix["unresolved"])
        lines.append("run 'scan' to refresh %s after a fix" % MANIFEST_NAME)
    elif collisions:
        lines.append("re-run with --fix to merge them")
    return "\n".join(lines) + "\n"


def _cmd_scan(argv: List[str]) -> int:
    parser = _scan_parser()
    args = parser.parse_args(argv)
    library = _library_arg(parser, args)
    manifest = scan_library(library, manifest_out=args.manifest_out, write=not args.dry_run)
    if args.json:
        json.dump(manifest, sys.stdout, indent=1, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0
    sys.stdout.write(scan_summary(library, manifest, dry_run=args.dry_run, manifest_out=args.manifest_out))
    return 0


def _cmd_doctor(argv: List[str]) -> int:
    parser = _doctor_parser()
    args = parser.parse_args(argv)
    result = doctor(_library_arg(parser, args), fix=args.fix)
    if args.json:
        json.dump(result, sys.stdout, indent=1, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(doctor_summary(result))
    remaining = result.get("fix", {}).get("remaining", result["collisions"])
    return 1 if remaining else 0


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv and argv[0] == "scan":
            return _cmd_scan(argv[1:])
        if argv and argv[0] == "doctor":
            return _cmd_doctor(argv[1:])
        if argv and argv[0] == "refit":
            return _cmd_refit(argv[1:])
        if argv and argv[0] == "characters":
            return _cmd_characters(argv[1:])
        if argv and argv[0] == "humanoid":
            return _cmd_humanoid(argv[1:])
        if argv and argv[0] == "poser":
            return _cmd_poser(argv[1:])
        if argv and argv[0] == "import":
            argv = argv[1:]
        return _cmd_import(argv)
    except LayfigureImportError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2
    except KeyboardInterrupt:
        sys.stderr.write("interrupted\n")
        return 130
