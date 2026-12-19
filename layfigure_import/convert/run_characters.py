"""Blender-side entry point for the character conversion.

    blender -b --factory-startup --python run_characters.py -- <job.json>

Job: roots, out, layfigure, characters (library-relative presets; empty = all older ones, and of a
character saved for several figures the newest figure's only), within (optional: library-relative
files to look in instead of all of People/), overwrite, resolution, bake, report.

The report's "files" maps each source preset to the library-relative files written for it.
"""
import json
import os
import sys
import time
import traceback


def main():
    job = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, job["layfigure"])
    sys.path.insert(0, os.path.dirname(os.path.dirname(here)))
    import bpy
    import layfigure.dson.figure  # noqa: F401
    import layfigure.dson.library  # noqa: F401
    import layfigure.dson.morphs  # noqa: F401
    import layfigure.dson.scene  # noqa: F401
    from layfigure import dson
    from layfigure_import.convert import character_g9, g9fit

    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    lib = dson.library.Library(list(dict.fromkeys(job["roots"] + [job["out"]])))
    result = {"converted": [], "skipped": [], "failed": [], "files": {}}
    try:
        body = g9fit.G9Body(lib, dson)
    except FileNotFoundError as e:
        result["failed"].append({"source": "*", "error": f"Genesis 9 base figure not in the library: {e}"})
        json.dump(result, open(job["report"], "w", encoding="utf-8"), indent=1)
        return
    todo = ["/" + c.strip("/") for c in job.get("characters") or ()]
    if not todo:
        todo, older = character_g9.newest_figures(character_g9.find_characters(lib, dson, within=job.get("within")))
        for rel, kept in sorted(older.items()):
            result["skipped"].append({"source": rel, "reason": "saved for a newer figure too",
                                      "instead": kept})
            print("CHAR skip", rel, "- saved for a newer figure too:", kept, flush=True)
    for rel in todo:
        t = time.time()
        try:
            rep = character_g9.convert_character(bpy, lib, dson, body, rel, job["out"],
                                                 overwrite=job.get("overwrite", False),
                                                 resolution=int(job.get("resolution", 2048)),
                                                 bake=job.get("bake", True))
            result["converted"].append(rep)
            print("CHAR ok  ", rel, f"{time.time() - t:.0f}s", flush=True)
        except character_g9.Skip as e:
            result["skipped"].append({"source": rel, "reason": str(e)})
            print("CHAR skip", rel, "-", e, flush=True)
        except Exception as e:
            result["failed"].append({"source": rel, "error": f"{type(e).__name__}: {e}",
                                     "trace": traceback.format_exc(limit=6)})
            print("CHAR FAIL", rel, "-", e, flush=True)
            traceback.print_exc()
        new = g9fit.take_written(job["out"])
        if new:
            result["files"][rel] = new
    json.dump(result, open(job["report"], "w", encoding="utf-8"), indent=1)
    print(f"CHAR done: {len(result['converted'])} converted, {len(result['skipped'])} skipped, "
          f"{len(result['failed'])} failed", flush=True)


main()
