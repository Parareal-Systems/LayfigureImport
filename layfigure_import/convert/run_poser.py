"""Blender-side entry point for the Poser generation-4 -> Genesis 9 conversion.

    blender -b --factory-startup --python run_poser.py -- <job.json>

The job file holds: roots (library folders, read), out (folder to write into; it is read as a
library root too), layfigure (path to the Layfigure folder, for its DSON reader), items
(library-relative .cr2/.pp2/.pz2 paths, or empty for every Poser file under Runtime/Libraries
that has no DSON twin), overwrite, report (where to write the JSON report).
"""
import json
import os
import sys


def main():
    job = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
    here = os.path.dirname(os.path.abspath(__file__))
    sys.dont_write_bytecode = True
    sys.path.insert(0, job["layfigure"])
    sys.path.insert(0, os.path.dirname(os.path.dirname(here)))
    import layfigure.dson.figure  # noqa: F401
    import layfigure.dson.library  # noqa: F401
    import layfigure.dson.scene  # noqa: F401
    from layfigure import dson
    from layfigure_import.convert import poser_g9

    os.makedirs(job["out"], exist_ok=True)
    roots = list(dict.fromkeys(job["roots"] + [job["out"]]))
    lib = dson.library.Library(roots)
    try:
        result = poser_g9.run(lib, dson, job["out"], items=job.get("items") or (),
                              overwrite=job.get("overwrite", False),
                              log=lambda *a: print(*a, flush=True))
    except Exception as e:
        import traceback
        result = {"converted": [], "materials": [], "skipped": [],
                  "failed": [{"source": "*", "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc(limit=6)}]}
    json.dump(result, open(job["report"], "w", encoding="utf-8"), indent=1)
    print(f"POSER done: {len(result['converted'])} converted, {len(result['materials'])} material presets, "
          f"{len(result['skipped'])} skipped, {len(result['failed'])} failed", flush=True)


main()
