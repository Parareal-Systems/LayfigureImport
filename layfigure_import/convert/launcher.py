"""Start the Genesis 9 conversions (refit, characters, Poser items) in a headless Blender and collect their
reports. Stdlib only."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))


class RefitUnavailable(Exception):
    pass


def default_layfigure() -> str:
    """Layfigure normally sits next to the Layfigure Import folder."""
    return os.environ.get("LAYFIGURE_PATH") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "Layfigure")


def _run(script, tag, what, job, *, blender=None, layfigure=None, verbose=False, progress=None, cancel=None,
         env=None) -> dict:
    """Run one of the Blender-side scripts with ``job`` and return its report.

    ``progress(line)`` is called with each progress line (those starting with ``tag``); ``cancel`` is an
    object with ``is_set()`` (a ``threading.Event``) that stops the run; ``env`` adds environment variables."""
    blender = blender or os.environ.get("BLENDER") or shutil.which("blender")
    if not blender:
        raise RefitUnavailable("Blender not found (install it, or pass --blender / set BLENDER)")
    layfigure = layfigure or default_layfigure()
    if not os.path.isdir(os.path.join(layfigure, "layfigure", "dson")):
        raise RefitUnavailable(f"Layfigure not found at {layfigure} (pass --layfigure / set LAYFIGURE_PATH)")
    with tempfile.TemporaryDirectory(prefix="layfigure_import-") as tmp:
        job = dict(job, layfigure=layfigure, report=os.path.join(tmp, "report.json"))
        job_file = os.path.join(tmp, "job.json")
        with open(job_file, "w", encoding="utf-8") as f:
            json.dump(job, f)
        cmd = [blender, "-b", "--factory-startup", "--python", os.path.join(HERE, script), "--", job_file]
        proc_env = dict(os.environ, **env) if env else None
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace", env=proc_env)
        tail = []
        watcher = None
        if cancel is not None:
            def watch():
                while proc.poll() is None:
                    if cancel.wait(0.5):
                        proc.terminate()
                        return
            watcher = threading.Thread(target=watch, daemon=True)
            watcher.start()
        with proc:
            for line in proc.stdout:
                tail = (tail + [line.rstrip("\n")])[-15:]
                if line.startswith(tag):
                    if verbose:
                        print(line, end="", flush=True)
                    if progress:
                        progress(line.rstrip("\n"))
        if cancel is not None and cancel.is_set():
            raise RefitUnavailable(f"{what} cancelled")
        if not os.path.isfile(job["report"]):
            raise RefitUnavailable(f"{what} did not produce a report (exit {proc.returncode}):\n" + "\n".join(tail))
        with open(job["report"], encoding="utf-8") as f:
            return json.load(f)


def convertible(files):
    """Of library-relative files (an imported product's), those the refit or character conversion could
    take: .duf presets under People/, not already for Genesis 9. Empty: nothing to convert."""
    out = []
    for f in files:
        low = "/" + f.strip("/").lower()
        if low.startswith("/people/") and not low.startswith("/people/genesis 9") and low.endswith(".duf"):
            out.append("/" + f.strip("/"))
    return out


def _roots(library, extra_roots):
    return [library] + [os.path.abspath(str(r)) for r in extra_roots]


def refit(library, *, extra_roots=(), presets=(), within=None, overwrite=False, blender=None, layfigure=None,
          verbose=False, **run_opts) -> dict:
    """Convert non-Genesis-9 wearables in ``library`` to Genesis 9.

    ``extra_roots`` are other libraries to read from (for example the one that holds the
    Genesis 9 base figure). Output always goes into ``library``.
    Returns ``{"converted": [...], "skipped": [...], "failed": [...], "copied": n, "files": {...}}``.
    """
    library = os.path.abspath(str(library))
    job = {"roots": _roots(library, extra_roots), "out": library, "presets": list(presets),
           "within": None if within is None else list(within), "overwrite": overwrite}
    return _run("run_g9fit.py", "G9FIT", "refit", job, blender=blender, layfigure=layfigure, verbose=verbose, **run_opts)


def characters(library, *, extra_roots=(), out=None, presets=(), within=None, overwrite=False, resolution=2048,
               bake=True, blender=None, layfigure=None, verbose=False, **run_opts) -> dict:
    """Convert older-generation character presets in ``library`` to Genesis 9 characters.

    ``presets``: library-relative character .duf files; empty converts every one under People/
    made for Genesis, Genesis 2, 3 or 8 (of a character saved for several figures, the newest
    figure's only). Output goes to ``out`` (default: ``library``). ``bake=False`` writes the shape
    without the skin. Returns ``{"converted": [...], "skipped": [...], "failed": [...], "files": {...}}``.
    """
    library = os.path.abspath(str(library))
    out = os.path.abspath(str(out)) if out else library
    job = {"roots": _roots(library, extra_roots), "out": out, "characters": list(presets),
           "within": None if within is None else list(within), "overwrite": overwrite, "resolution": int(resolution), "bake": bool(bake)}
    return _run("run_characters.py", "CHAR", "character conversion", job, blender=blender, layfigure=layfigure,
                verbose=verbose, **run_opts)


def poser(library, *, extra_roots=(), out=None, items=(), overwrite=False, blender=None, layfigure=None,
          verbose=False, **run_opts) -> dict:
    """Convert Poser generation-4 items found in ``library`` (and ``extra_roots``) to Genesis 9.

    Output goes to ``out`` (default: ``library``). Returns
    ``{"converted": [...], "materials": [...], "skipped": [...], "failed": [...], "files": {...}}``.
    """
    library = os.path.abspath(str(library))
    out = os.path.abspath(str(out)) if out else library
    job = {"roots": _roots(library, extra_roots), "out": out, "items": list(items), "overwrite": overwrite}
    return _run("run_poser.py", "POSER", "Poser conversion", job, blender=blender, layfigure=layfigure, verbose=verbose, **run_opts)


def humanoid(library, models, *, extra_roots=(), out=None, name=None, faces=200000, overwrite=False,
             head=True, blender=None, layfigure=None, verbose=False, **run_opts) -> dict:
    """Convert generated humanoid models (``.glb`` / ``.gltf`` / ``.obj``: one character as a single
    textured mesh) to Genesis 9 content: its garments and hair as wearables, its face and build as
    morphs, and a character preset that puts them on Genesis 9.

    Genesis 9 is read from ``library`` and ``extra_roots``; output goes to ``out`` (default:
    ``library``). ``name`` names a single model; ``faces`` is the size of the rigged copy;
    ``head=False`` leaves the head morph out. Returns
    ``{"converted": [...], "skipped": [...], "failed": [...], "files": {...}}``.
    """
    library = os.path.abspath(str(library))
    out = os.path.abspath(str(out)) if out else library
    job = {"roots": _roots(library, extra_roots), "out": out, "models": [os.path.abspath(str(m)) for m in models],
           "name": name, "faces": int(faces), "overwrite": overwrite, "head": bool(head)}
    return _run("run_humanoid.py", "HUMANOID", "humanoid conversion", job, blender=blender, layfigure=layfigure,
                verbose=verbose, **run_opts)


def summarize_humanoid(result: dict) -> str:
    lines = [f"Humanoid models -> Genesis 9: {len(result['converted'])} converted, "
             f"{len(result['skipped'])} skipped, {len(result['failed'])} failed"]
    for c in result["converted"]:
        gap = c["fit_gap_cm"]
        lines.append(f"  {c['label']}: body found to {gap['mean']} cm (worst {gap['worst']} at {gap['worst_joint']}), "
                     f"{c['source_polygons']} -> {c['bound_polygons']} polygons, "
                     f"{c['bind']['bridges_cut']} bridging faces cut, {c['seconds']} s")
        for p in c["pieces"]:
            lift = p.get("lifted_off_body") or {}
            lines.append(f"    {p['piece']}: {p['polygons']} polygons, {p['bones_used']} bones, "
                         f"{lift.get('vertices', 0)} vertices lifted off the base body (up to {lift.get('max_cm', 0)} cm)"
                         + (", with its own shape for the converted morph" if p.get("follows") else "")
                         + f"  ({p['preset']})")
        m = c.get("head_morph")
        if m:
            lines.append(f"    head morph: {m['landmarks']} facial points, head was turned {m['head_turned_deg']} deg, "
                         f"moves up to {m['moved_cm']['max']} cm  ({m['morph']})")
            if m.get("face_map"):
                lines.append(f"    face painted on Genesis 9's head map  ({m['face_map']['texture']})")
        b = c.get("body_morph")
        if b:
            lines.append(f"    body morph: the model's build under its clothes, moves up to {b['moved_cm']['max']} cm  "
                         f"({b['morph']})")
        ch = c.get("character")
        if ch:
            lines.append(f"    character: Genesis 9 with {len(ch['morphs'])} morph(s), the skin tone and "
                         f"{', '.join(ch['anatomy']) or 'no anatomy'}  ({ch['preset']})")
        left = c["left_out"]
        lines.append(f"    left out (Genesis 9 has its own): {left['face_polygons']} face and "
                     f"{left['hand_polygons']} hand polygons")
        lines.extend(f"    note: {w}" for w in c.get("warnings", ()))
    for k in result["skipped"]:
        lines.append(f"  skipped ({k['reason']}): {k['source']}")
    for f in result["failed"]:
        lines.append(f"  FAILED {f['source']}: {f['error']}")
    return "\n".join(lines)


def summarize_characters(result: dict) -> str:
    lines = [f"Characters -> Genesis 9: {len(result['converted'])} converted, "
             f"{len(result['skipped'])} skipped, {len(result['failed'])} failed"]
    for c in result["converted"]:
        gap = c.get("match_gap_cm") or {}
        skin = "not baked"
        if c.get("skin_baked"):
            skin = (f"{len(c.get('maps') or ())} channel(s) baked at {c.get('resolution')} px on "
                    f"{len(c.get('surfaces') or ())} surface(s)")
        lines.append(f"  {c['source'].rsplit('/', 1)[-1]} ({c.get('generation')}): shape from {c.get('dials')} "
                     f"morph(s), {c.get('joint_formulas')} joint offsets, body match {gap.get('mean')} cm "
                     f"(p95 {gap.get('p95')}); skin {skin}; eyes "
                     f"{'baked' if c.get('eyes_baked') else 'stock'}; {c.get('seconds')} s  ({c['preset']})")
        missing = [a for a in ("Genesis 9 Eyes", "Genesis 9 Mouth", "Genesis 9 Eyelashes", "Genesis 9 Tear")
                   if a not in (c.get("anatomy") or ())]
        if missing:
            lines.append(f"    note: not in the library, so not added: {', '.join(missing)}")
        lines.extend(f"    note: {w}" for w in c.get("warnings", ()))
        lines.extend(f"    not carried over: {w}" for w in c.get("not_carried", ()))
    reasons = {}
    for k in result["skipped"]:
        reasons.setdefault(k["reason"], []).append(k["source"])
    for reason, sources in sorted(reasons.items()):
        lines.append(f"  skipped ({reason}): {len(sources)}")
        if reason != "already converted":
            lines.extend(f"    {x}" for x in sources[:12])
    for f in result["failed"]:
        lines.append(f"  FAILED {f['source']}: {f['error']}")
    return "\n".join(lines)


def summarize_poser(result: dict) -> str:
    lines = [f"Poser -> Genesis 9: {len(result['converted'])} item(s) converted, "
             f"{len(result.get('materials', []))} material preset(s), "
             f"{len(result['skipped'])} skipped, {len(result['failed'])} failed"]
    for c in result["converted"]:
        name = c["source"].rsplit("/", 1)[-1]
        if c["kind"] == "prop":
            lines.append(f"  {name}: free prop, {c['vertices']} vertices  ({c['preset']})")
        else:
            how = "rigid on " + c.get("bone", "?") if c["kind"] == "rigid" else f"{c['bones_used']} bones"
            lines.append(f"  {name}: {c['family']}, gap {c['gap_before_cm']['mean']} (p95 {c['gap_before_cm']['p95']})"
                         f" -> {c['gap_after_cm']['mean']} (p95 {c['gap_after_cm']['p95']}) cm, "
                         f"{c['vertices']} vertices, {how}"
                         f"{'  LOOSE' if c.get('fit') == 'loose' else ''}  ({c['preset']})")
        for w in c["warnings"]:
            lines.append(f"    note: {w}")
    by_item = {}
    for m in result.get("materials", []):
        by_item.setdefault(m["for"].rsplit("/", 1)[-1], []).append(m)
    for item, mats in sorted(by_item.items()):
        lines.append(f"  {len(mats)} material preset(s) for {item}  ({mats[0]['preset'].rsplit('/', 1)[0]}/)")
        notes = sorted({w.split(": ", 1)[-1] for m in mats for w in m["warnings"]})
        lines.extend(f"    note: {w}" for w in notes)
    reasons = {}
    for k in result["skipped"]:
        reasons.setdefault(k["reason"], []).append(k["source"])
    for reason, sources in sorted(reasons.items()):
        lines.append(f"  skipped ({reason}): {len(sources)}")
        if reason not in ("already converted", "not a material pose") and not reason.startswith("no converted item"):
            lines.extend(f"    {x}" for x in sources[:12])
    for f in result["failed"]:
        lines.append(f"  FAILED {f['source']}: {f['error']}")
    return "\n".join(lines)


def summarize(result: dict) -> str:
    poor = sum(1 for c in result["converted"] for i in c["items"] if i.get("fit") == "poor")
    lines = [f"Genesis 9 refit: {len(result['converted'])} preset(s) converted ({poor} item(s) with poor fit), "
             f"{len(result['skipped'])} skipped, {len(result['failed'])} failed, "
             f"{result.get('copied', 0)} companion file(s) copied"]
    for c in result["converted"]:
        for i in c["items"]:
            lines.append(f"  {i['label']}: {i['source_base'].strip('/')} -> Genesis 9, "
                         f"gap {i['gap_before_cm']['mean']} -> {i['gap_after_cm']['mean']} cm, "
                         f"{i['source_bones']} -> {i['bones_used']} bones"
                         f"{', %d morph(s)' % i['morphs'] if i.get('morphs') else ''}"
                         f"{'  reposed (was %s cm)' % i['gap_unposed_cm'] if i.get('reposed') else ''}"
                         f"{'  POOR FIT' if i.get('fit') == 'poor' else ''}  ({c['preset']})")
        for w in c["warnings"]:
            lines.append(f"    note: {w}")
    reasons = {}
    for k in result["skipped"]:
        reasons.setdefault(k["reason"], []).append(k["source"])
    for reason, sources in sorted(reasons.items()):
        lines.append(f"  skipped ({reason}): {len(sources)}")
        if reason != "already converted":
            lines.extend(f"    {x}" for x in sources[:12])
    for f in result["failed"]:
        lines.append(f"  FAILED {f['source']}: {f['error']}")
    return "\n".join(lines)
