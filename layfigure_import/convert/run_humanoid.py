"""Blender-side entry point for the generated-humanoid conversion.

    blender -b --factory-startup --python run_humanoid.py -- <job.json>

Job: roots (libraries to read Genesis 9 from), out (where to write), layfigure, models (files: .glb,
.gltf, .obj), name (for a single model), faces, overwrite, head, report.

The report's "files" maps each model file to the library-relative files written for it.
"""
import json
import os
import sys
import time
import traceback


def main():
    job = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
    here = os.path.dirname(os.path.abspath(__file__))
    sys.dont_write_bytecode = True
    sys.path.insert(0, job["layfigure"])
    sys.path.insert(0, os.path.dirname(os.path.dirname(here)))
    import bpy
    import layfigure.dson.figure  # noqa: F401
    import layfigure.dson.library  # noqa: F401
    import layfigure.dson.morphs  # noqa: F401
    import layfigure.dson.scene  # noqa: F401
    from layfigure import dson
    from layfigure_import.convert import g9fit, humanoid_g9

    os.makedirs(job["out"], exist_ok=True)
    lib = dson.library.Library(list(dict.fromkeys(job["roots"] + [job["out"]])))
    result = {"converted": [], "skipped": [], "failed": [], "files": {}}
    try:
        body = g9fit.G9Body(lib, dson)
    except FileNotFoundError as e:
        result["failed"].append({"source": "*", "error": f"Genesis 9 base figure not in the library: {e}"})
        json.dump(result, open(job["report"], "w", encoding="utf-8"), indent=1)
        return
    for path in job["models"]:
        t = time.time()
        try:
            rep = humanoid_g9.convert_model(bpy, lib, dson, body, path, job["out"], name=job.get("name"),
                                            faces=int(job.get("faces", 200000)),
                                            overwrite=job.get("overwrite", False), head=job.get("head", True))
            result["converted"].append(rep)
            print("HUMANOID ok  ", path, f"{time.time() - t:.0f}s", flush=True)
        except humanoid_g9.Skip as e:
            result["skipped"].append({"source": path, "reason": str(e)})
            print("HUMANOID skip", path, "-", e, flush=True)
        except Exception as e:
            result["failed"].append({"source": path, "error": f"{type(e).__name__}: {e}",
                                     "trace": traceback.format_exc(limit=6)})
            print("HUMANOID FAIL", path, "-", e, flush=True)
            traceback.print_exc()
        new = g9fit.take_written(job["out"])
        if new:
            result["files"][path] = new
    json.dump(result, open(job["report"], "w", encoding="utf-8"), indent=1)
    print(f"HUMANOID done: {len(result['converted'])} converted, {len(result['skipped'])} skipped, "
          f"{len(result['failed'])} failed", flush=True)


main()
