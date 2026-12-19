"""Blender-side entry point for the Genesis 9 refit.

    blender -b --factory-startup --python run_g9fit.py -- <job.json>

The job file holds: roots (library folders, read), out (library folder to write into),
layfigure (path to the Layfigure folder, for its DSON reader), presets (library-relative
wearable .duf paths, or empty to convert every non-Genesis-9 wearable under People/;
Genesis 1 era clothing is stored as "scene_subset", so those are tried too),
overwrite, within (optional: library-relative files to look in instead of all of People/),
report (where to write the JSON report).

The report's "files" maps each source preset to the library-relative files written for it.
"""
import json
import os
import sys
import time


def main():
    job = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, job["layfigure"])
    sys.path.insert(0, os.path.dirname(os.path.dirname(here)))
    import layfigure.dson.figure  # noqa: F401
    import layfigure.dson.library  # noqa: F401
    import layfigure.dson.morphs  # noqa: F401
    import layfigure.dson.scene  # noqa: F401
    from layfigure import dson
    from layfigure_import.convert import g9fit

    roots = list(dict.fromkeys(job["roots"] + [job["out"]]))
    lib = dson.library.Library(roots)
    result = {"converted": [], "skipped": [], "failed": [], "copied": 0, "files": {}}

    def collect(rel):
        new = g9fit.take_written(job["out"])
        if new:
            result["files"].setdefault(rel, []).extend(new)
    try:
        body = g9fit.G9Body(lib, dson)
    except FileNotFoundError as e:
        result["failed"].append({"source": "*", "error": f"Genesis 9 base figure not in the library: {e}"})
        json.dump(result, open(job["report"], "w", encoding="utf-8"), indent=1)
        return

    presets = job.get("presets") or []
    within = job.get("within")
    if not presets and within is not None:
        # only these files (what an import just brought in), with the same rules as the full scan below
        for rel in within:
            rel = "/" + rel.strip("/")
            low = rel.lower()
            if not low.startswith("/people/") or low.startswith("/people/genesis 9") or not low.endswith(".duf"):
                continue
            path = next((os.path.join(r, rel.lstrip("/")) for r in lib.roots
                         if os.path.isfile(os.path.join(r, rel.lstrip("/")))), None)
            if path and dson.scene.asset_type(path) in ("wearable", "scene_subset"):
                presets.append(rel)
    elif not presets:
        for root in lib.roots:
            people = os.path.join(root, "People")
            for d, _dirs, files in os.walk(people):
                rel_dir = "/" + os.path.relpath(d, root).replace(os.sep, "/")
                if rel_dir.lower().startswith("/people/genesis 9"):
                    continue
                for n in files:
                    if n.lower().endswith(".duf") and dson.scene.asset_type(os.path.join(d, n)) in ("wearable", "scene_subset"):
                        presets.append(f"{rel_dir}/{n}")

    folders = {}
    for rel in presets:
        t = time.time()
        try:
            rep = g9fit.convert_preset(lib, dson, body, rel, job["out"], overwrite=job.get("overwrite", False))
            rep["seconds"] = round(time.time() - t, 1)
            result["converted"].append(rep)
            folders.setdefault(rel.rsplit("/", 1)[0], rel)
            print("G9FIT ok  ", rel, rep["seconds"], "s", flush=True)
        except g9fit.Skip as e:
            result["skipped"].append({"source": rel, "reason": str(e)})
            print("G9FIT skip", rel, "-", e, flush=True)
        except Exception as e:  # keep the batch going; the report carries the failure
            import traceback
            result["failed"].append({"source": rel, "error": f"{type(e).__name__}: {e}",
                                     "trace": traceback.format_exc(limit=4)})
            print("G9FIT FAIL", rel, "-", e, flush=True)
        collect(rel)
    for folder, rel in sorted(folders.items()):
        result["copied"] += g9fit.mirror_companions(lib, dson, folder, job["out"])
        collect(rel)                     # filed with the first preset converted from that folder
    json.dump(result, open(job["report"], "w", encoding="utf-8"), indent=1)
    print(f"G9FIT done: {len(result['converted'])} converted, {len(result['skipped'])} skipped, "
          f"{len(result['failed'])} failed, {result['copied']} companion files copied", flush=True)


main()
