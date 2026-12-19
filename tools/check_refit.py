"""Check what the `refit` command made of some presets: read the source and the converted preset back through
the DSON reader and compare them.

    blender -b --factory-startup --python tools/check_refit.py -- \
        <converted root> <preset>... [--library DIR]... [--layfigure DIR] [--guides PICTURE.png]

<converted root> is the library the refit wrote into; <preset> a source wearable preset as given to
`refit --preset` (library-relative); --library adds the roots the sources and Genesis 9 are read from;
--layfigure is the Layfigure folder (default: beside this repo, or LAYFIGURE_PATH).

For each preset it prints:
- every modifier of the source scene, KEPT (and what it now points at) or gone: dials, skin bindings,
  mesh smoothing, dForce and strand-hair settings;
- each converted figure's own modifiers;
- DANGLING for any modifier of the converted preset whose file or id does not resolve;
- per item, the dials the preset sets, applied to the source and to the converted figure: how far they
  move the vertices in each, and how alike (a carried dial moves the same vertices by about the same).
--guides also draws the guide lines of the converted strand-based hair on Genesis 9 (front and side of
the head), to see they root on the scalp or skin. Nothing else is written.
"""
import math
import os
import sys
from urllib.parse import unquote

args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
roots, layfigure, guides, rest = [], None, None, []
i = 0
while i < len(args):
    if args[i] == "--library":
        roots.append(os.path.abspath(args[i + 1])); i += 2
    elif args[i] == "--layfigure":
        layfigure = args[i + 1]; i += 2
    elif args[i] == "--guides":
        guides = os.path.abspath(args[i + 1]); i += 2
    else:
        rest.append(args[i]); i += 1
if len(rest) < 2:
    sys.exit(__doc__)
out, presets = os.path.abspath(rest[0]), rest[1:]
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
layfigure = layfigure or os.environ.get("LAYFIGURE_PATH") or os.path.join(os.path.dirname(REPO), "Layfigure")
sys.path.insert(0, layfigure)
sys.path.insert(0, REPO)

import bpy  # noqa: E402
import numpy as np  # noqa: E402
import layfigure.dson.figure  # noqa: E402,F401
import layfigure.dson.library  # noqa: E402,F401
import layfigure.dson.morphs  # noqa: E402,F401
import layfigure.dson.scene  # noqa: E402,F401
from layfigure import dson  # noqa: E402
from layfigure_import.convert import g9fit  # noqa: E402

lib = dson.library.Library([out] + roots)


def has_modifier(path, frag, own_doc):
    """Whether a modifier url resolves: a file (or the preset itself) holding a modifier of that id."""
    if not path:
        doc = own_doc
    else:
        real = lib.resolve(unquote(path))
        if not real:
            return False
        doc = dson.library.read_dson(real)
    return any(m.get("id") == unquote(frag) for m in doc.get("modifier_library") or ())


def dialled(preset):
    """{item label: (vertex count, how far the preset's dials move each vertex, dials applied, dials missing)}"""
    sc = dson.scene.parse_scene(lib, preset)
    own = {m.get("id"): m for m in lib.load(preset).get("modifier_library") or () if "morph" in m}
    res = {}
    for f in sc.figures:
        if not f.conform_target:
            continue
        fig = dson.figure.load_figure(lib, f.path, f.node_id, f.geometry_id)
        moved = np.zeros((len(fig.verts), 3))
        mdir = f.path.rsplit("/", 1)[0] + "/Morphs"
        index = dson.morphs.build_index(lib, mdir, None) if lib.resolve(mdir) else {"entries": []}
        by_id = {e["id"]: e for e in index["entries"]}
        applied, missing = [], []
        values = dict(sc.morph_values.get(f.id) or {})
        for k, m in own.items():                             # saved in the preset: the value is in the morph
            ch = m.get("channel") or {}
            values.setdefault(k, ch.get("current_value", ch.get("value", 0)) or 0)
        for k, v in values.items():
            if not v:
                continue
            if k in by_id:
                d = dson.morphs.load_deltas(lib, by_id[k])
            elif k in own:
                d = own[k]["morph"]["deltas"]["values"]
            else:
                missing.append(k)
                continue
            if d is None or not len(d):
                continue
            d = np.asarray(d, dtype=np.float64)
            moved[d[:, 0].astype(np.int64)] += v * d[:, 1:4]
            applied.append(f"{k}={round(v, 3)}")
        res[f.label] = (len(fig.verts), np.linalg.norm(moved, axis=1), applied, missing)
    return res


strands = []
for rel in presets:
    new_rel = g9fit.g9_preset_path(rel)
    print(f"===== {rel}\n  -> {new_rel}")
    if not lib.resolve(new_rel):
        print("  not converted")
        continue
    src, new = lib.load(rel), lib.load(new_rel)
    new_mods = {m.get("id"): m for m in (new.get("scene") or {}).get("modifiers") or ()}
    for m in (src.get("scene") or {}).get("modifiers") or ():
        ch = m.get("channel") or {}
        v = ch.get("current_value", ch.get("value"))
        k = new_mods.get(m.get("id"))
        print(f"  {'KEPT' if k else 'gone'}  {m.get('id')} (on {m.get('parent')}{'' if v is None else f', value {v}'})"
              + (f" -> {unquote(k['url'])}" if k else ""))
    print("  the preset's own modifiers:", [m.get("id") for m in new.get("modifier_library") or ()])
    for n in (new.get("scene") or {}).get("nodes") or ():
        path = unquote((n.get("url") or "").split("#")[0])
        if not path:
            continue
        real = lib.resolve(path)
        if not real:
            print("  MISSING figure", path)
            continue
        fig_doc = dson.library.read_dson(real)
        print("  figure", path, "modifiers:", [m.get("id") for m in fig_doc.get("modifier_library") or ()])
        geo = (fig_doc.get("geometry_library") or [{}])[0]
        if (geo.get("polyline_list") or {}).get("count"):
            strands.append(path)
    for m in new_mods.values():
        path, _, frag = (m.get("url") or "").partition("#")
        if not has_modifier(path, frag, new):
            print("  DANGLING", m.get("id"), m.get("url"))
    before, after = dialled(rel), dialled(new_rel)
    for label, (n, m1, applied, missing) in before.items():
        if label not in after:
            print(f"  {label}: not in the converted preset")
            continue
        n2, m2, applied2, missing2 = after[label]
        print(f"  {label}: {n} / {n2} vertices; dials set: source {applied or 'none'}"
              f"{f' (not found: {missing})' if missing else ''}, Genesis 9 {applied2 or 'none'}"
              f"{f' (not found: {missing2})' if missing2 else ''}")
        if m1.max() > 0 and n == n2:
            same = ((m1 > 1e-3) == (m2 > 1e-3)).mean() * 100
            print(f"     moved up to {m1.max():.3f} / {m2.max():.3f} cm; same vertices moved {same:.1f}%; "
                  f"difference in how far, 95th percentile {np.percentile(np.abs(m1 - m2), 95):.4f} cm")

if guides and strands:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    def to_blender(P):
        P = np.asarray(P, dtype=np.float64) / 100.0
        return np.stack([P[:, 0], -P[:, 2], P[:, 1]], axis=1)

    body = dson.figure.load_figure(lib, g9fit.G9_FIGURE)
    V = to_blender(body.verts)
    me = bpy.data.meshes.new("Genesis9")
    me.from_pydata(V.tolist(), [], [list(p) for p in body.polys])
    scene.collection.objects.link(bpy.data.objects.new("Genesis9", me))
    skin = bpy.data.materials.new("skin")
    skin.diffuse_color = (0.8, 0.62, 0.52, 1)
    me.materials.append(skin)
    colours = [(0.05, 0.05, 0.05, 1), (0.6, 0.1, 0.05, 1), (0.1, 0.2, 0.7, 1), (0.1, 0.5, 0.1, 1)]
    for k, path in enumerate(dict.fromkeys(strands)):
        fig = dson.figure.load_figure(lib, path)
        P = to_blender(fig.verts)
        cu = bpy.data.curves.new(f"guides{k}", "CURVE")
        cu.dimensions, cu.bevel_depth = "3D", 0.0006
        for line in fig.lines[::max(1, len(fig.lines) // 6000)]:
            sp = cu.splines.new("POLY")
            sp.points.add(len(line) - 1)
            for j, v in enumerate(line):
                sp.points[j].co = (*P[v], 1)
        mat = bpy.data.materials.new(f"guides{k}")
        mat.diffuse_color = colours[k % len(colours)]
        cu.materials.append(mat)
        scene.collection.objects.link(bpy.data.objects.new(f"guides{k}", cu))
        print("GUIDES", path, len(fig.lines), "lines")
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.color_type = "MATERIAL"
    scene.render.resolution_x, scene.render.resolution_y = 700, 800
    cam = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    cam.data.type, cam.data.ortho_scale = "ORTHO", 0.5
    scene.collection.objects.link(cam)
    scene.camera = cam
    top = V[:, 2].max()
    centre = V[V[:, 2] > top - 0.3].mean(0)
    shots = []
    for turn in (0.0, 90.0):
        r = math.radians(turn)
        cam.location = (centre[0] + 2 * math.sin(r), centre[1] - 2 * math.cos(r), top - 0.17)
        cam.rotation_euler = (math.radians(90), 0, r)
        scene.render.filepath = os.path.splitext(guides)[0] + f"_{int(turn)}.png"
        bpy.ops.render.render(write_still=True)
        shots.append(scene.render.filepath)
    row = np.concatenate([np.array(bpy.data.images.load(f).pixels[:], np.float32).reshape(800, 700, 4)
                          for f in shots], axis=1)
    image = bpy.data.images.new("guides", 1400, 800)
    image.pixels.foreach_set(row.ravel())
    image.filepath_raw, image.file_format = guides, "PNG"
    image.save()
    for f in shots:
        os.remove(f)
    print("GUIDES picture", guides)
elif guides:
    print("GUIDES none: no converted strand-based hair among these presets")
