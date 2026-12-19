"""Check what the `humanoid` command wrote: read it back through the DSON reader, put it on Genesis 9
with the converted morphs applied (and the pieces' own morphs that go with them), bend the figure, and
render both.

    blender -b --factory-startup --python tools/preview_humanoid.py -- \
        <converted root> <picture.png> [--library DIR]... [--layfigure DIR] [--name TEXT] [--plain]
        [--pieces] [--close]

<converted root> is the folder the command wrote into (its --out, or the library). --library adds
roots to read Genesis 9 from; --layfigure is the Layfigure folder (default: beside this repo, or
LAYFIGURE_PATH); --name keeps only presets and morphs whose path contains TEXT (spaces and underscores
alike); --plain shows the pieces on Genesis 9's base shape, without the converted morphs; --pieces gives
each piece a flat colour of its own instead of its texture (to see where one piece ends and the next
begins); --close also writes <picture>_close.png: the shoulders close, at rest, bent and from 35 degrees
to the side (where a drooping shoulder line shows).

Writes <picture.png> (rest pose left, bent right), <picture>_head.png (the head, close) and, with
--close, <picture>_close.png, and prints one line per file read: counts, bones, texture, reader
warnings. Nothing else is written.
Genesis 9's own eyes are a figure of their own and not shown: the sockets show empty.
"""
import glob
import math
import os
import sys
from urllib.parse import unquote

args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
roots, layfigure, name, rest, plain, pieces, close = [], None, "", [], False, False, False
i = 0
while i < len(args):
    if args[i] == "--library":
        roots.append(args[i + 1]); i += 2
    elif args[i] == "--layfigure":
        layfigure = args[i + 1]; i += 2
    elif args[i] == "--plain":
        plain = True; i += 1
    elif args[i] == "--pieces":
        pieces = True; i += 1
    elif args[i] == "--close":
        close = True; i += 1
    elif args[i] == "--name":
        name = args[i + 1].lower().replace("_", " "); i += 2
    else:
        rest.append(args[i]); i += 1
if len(rest) != 2:
    sys.exit(__doc__)
out, png = os.path.abspath(rest[0]), os.path.abspath(rest[1])
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
layfigure = layfigure or os.environ.get("LAYFIGURE_PATH") or os.path.join(os.path.dirname(REPO), "Layfigure")
sys.path.insert(0, layfigure)
sys.path.insert(0, REPO)

import bpy  # noqa: E402
import numpy as np  # noqa: E402
from mathutils import Matrix, Vector  # noqa: E402
import layfigure.dson.figure  # noqa: E402,F401
import layfigure.dson.library  # noqa: E402,F401
import layfigure.dson.morphs  # noqa: E402,F401
import layfigure.dson.scene  # noqa: E402,F401
from layfigure import dson  # noqa: E402
from layfigure_import.convert import character_g9, g9fit  # noqa: E402

lib = dson.library.Library([out] + [os.path.abspath(r) for r in roots])
body = g9fit.G9Body(lib, dson)
G = body.verts.copy()
on = set()                                                   # ids of the figure morphs applied
for morph in ([] if plain else sorted(glob.glob(out + character_g9.MORPH_DIR + "/Converted_*.dsf"))):
    if name and name not in morph.lower().replace("_", " "):
        continue
    m = dson.library.read_dson(morph)["modifier_library"][0]
    d = np.array(m["morph"]["deltas"]["values"])
    G[d[:, 0].astype(int)] += d[:, 1:4]
    on.add(m["id"])
    print("PREVIEW morph %s: group %s, %d deltas, %d joint formulas" % (m["id"], m["group"], len(d), len(m["formulas"])))

POSE = {"l_upperarm": ((0, 0, 1), 40), "r_upperarm": ((0, 0, 1), -25), "r_forearm": ((0, 1, 0), -80),
        "l_thigh": ((1, 0, 0), -45), "l_shin": ((1, 0, 0), 55), "spine3": ((0, 1, 0), 18), "head": ((0, 1, 0), -30)}
world = {}
for b in body.fig.bones:                                     # parents first
    M = world.get(b.parent, np.eye(4))
    if b.id in POSE:
        axis, degrees = POSE[b.id]
        to, back = np.eye(4), np.eye(4)
        to[:3, 3], back[:3, 3] = b.center, -np.asarray(b.center)
        M = M @ to @ np.asarray(Matrix.Rotation(math.radians(degrees), 4, Vector(axis))) @ back
    world[b.id] = M


def skin(P, weights):
    moved, total = np.zeros_like(P), np.zeros(len(P))
    for bone, vals in weights.items():
        a = np.asarray(vals).reshape(-1, 2)
        idx, A = a[:, 0].astype(int), world[bone]
        moved[idx] += a[:, 1:2] * (P[idx] @ A[:3, :3].T + A[:3, 3])
        total[idx] += a[:, 1]
    moved[total > 0] /= total[total > 0, None]
    moved[total == 0] = P[total == 0]
    return moved


items = []
for preset in sorted(glob.glob(out + "/People/Genesis 9/*/*/*/*.duf")):
    rel = "/" + os.path.relpath(preset, out).replace(os.sep, "/")
    if name and name not in rel.lower().replace("_", " "):
        continue
    scene = dson.scene.parse_scene(lib, rel)
    if not scene.figures:
        continue
    inst = scene.figures[0]
    fig = dson.figure.load_figure(lib, inst.path, inst.node_id, inst.geometry_id)
    uvs = dson.figure.load_uvs(lib, fig)
    image = (scene.materials[0].channels.get("diffuse") or {}).get("image") if scene.materials else None
    tex = lib.resolve(image) if image else None
    print("PREVIEW %s: %s, conforms to %s, %d vertices, %d polygons, %d bones (%d weighted), texture %s, warnings %s" % (
        rel.rsplit("/", 1)[-1], scene.type, inst.conform_target, len(fig.verts), len(fig.polys), len(fig.bones),
        len(fig.weights), "yes" if tex else "no", fig.warnings or "none"))
    P = np.asarray(fig.verts, float)
    for own in sorted(glob.glob(os.path.dirname(lib.resolve(inst.path)) + "/Morphs/**/*.dsf", recursive=True)):
        m = dson.library.read_dson(own)["modifier_library"][0]
        if m["id"] in on:                                    # the piece's own morph under the figure morph's id
            d = np.array(m["morph"]["deltas"]["values"])
            P[d[:, 0].astype(int)] += d[:, 1:4]
            print("PREVIEW   its own %s: %d deltas" % (m["id"], len(d)))
    items.append((P, [list(p) for p in fig.polys],
                  np.asarray(uvs) if uvs is not None else None, fig.weights, tex))
if not items:
    sys.exit("PREVIEW nothing found under %s/People/Genesis 9/" % out)

for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
sc = bpy.context.scene


FLAT = [(0.9, 0.2, 0.2, 1), (0.2, 0.8, 0.2, 1), (0.2, 0.4, 0.95, 1), (0.95, 0.85, 0.1, 1), (0.8, 0.2, 0.9, 1)]


def add(P, faces, dx, uv=None, tex=None, flat=None):
    me = bpy.data.meshes.new("piece")
    me.from_pydata((P[:, [0, 2, 1]] * [0.01, -0.01, 0.01] + [dx, 0, 0]).tolist(), [], faces)   # DSON -> Blender
    mat = bpy.data.materials.new("piece")
    mat.use_nodes = True
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Roughness"].default_value = 0.75
    if flat is not None:
        bsdf.inputs["Base Color"].default_value = flat
    elif tex and uv is not None:
        me.uv_layers.new(name="UV").data.foreach_set("uv", uv.astype(np.float32).ravel())
        node = mat.node_tree.nodes.new("ShaderNodeTexImage")
        node.image = bpy.data.images.load(tex, check_existing=True)
        mat.node_tree.links.new(node.outputs["Color"], bsdf.inputs["Base Color"])
    else:
        bsdf.inputs["Base Color"].default_value = (0.8, 0.6, 0.5, 1)
    me.materials.append(mat)
    for p in me.polygons:
        p.use_smooth = True
    sc.collection.objects.link(bpy.data.objects.new("piece", me))


# Genesis 9's skin as the character preset has it: a tone, and the painted face on the Head surface
tone, face = (0.8, 0.6, 0.5), None
for preset in ([] if plain else sorted(glob.glob(out + "/People/Genesis 9/Characters/*/*.duf"))):
    if name and name not in preset.lower().replace("_", " "):
        continue
    for m in dson.library.read_dson(preset)["scene"]["materials"]:
        ch = (m.get("diffuse") or {}).get("channel") or {}
        if m.get("groups") == ["Head"] and ch.get("image_file"):
            face = lib.resolve(unquote(ch["image_file"]))
        elif m.get("groups") == ["Body"]:
            tone = ch.get("current_value") or tone
    print("PREVIEW character %s: skin tone %s, face map %s" % (os.path.basename(preset), [round(c, 2) for c in tone],
                                                              "yes" if face else "no"))
faces9 = [list(p) for p in body.fig.polys]
uv9 = np.asarray(dson.figure.load_uvs(lib, body.fig), float)
head9 = np.asarray(body.fig.poly_material) == list(body.fig.material_names).index("Head")


def add_body(P, dx):
    add(P, faces9, dx, uv9 % 1.0 if face else None, face)
    me = sc.collection.objects[-1].data
    mat = bpy.data.materials.new("skin")
    mat.use_nodes = True
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (*[c ** 2.2 for c in tone[:3]], 1)
    bsdf.inputs["Roughness"].default_value = 0.75
    me.materials.append(mat)
    me.polygons.foreach_set("material_index", (~head9).astype(np.int32) if face else np.ones(len(faces9), np.int32))


for dx, bent in ((-1.1, False), (1.0, True)):
    add_body(skin(G, body.fig.weights) if bent else G, dx)
    for k, (P, faces, uv, weights, tex) in enumerate(items):
        add(skin(P, weights) if bent else P, faces, dx, uv, tex, FLAT[k % len(FLAT)] if pieces else None)
cam = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
sc.collection.objects.link(cam)
sc.camera = cam
cam.data.type = "ORTHO"
cam.rotation_euler = (math.radians(90), 0, 0)
for energy, rx, rz in ((3.0, 55, 20), (1.5, 60, -50)):
    sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
    sun.data.energy = energy
    sun.rotation_euler = (math.radians(rx), 0, math.radians(rz))
    sc.collection.objects.link(sun)
for path, span, where, size in ((png, 4.4, (0, -8, 0.95), (1500, 720)),
                                (os.path.splitext(png)[0] + "_head.png", 1.0, (-1.1, -8, 1.6), (700, 500))):
    cam.data.ortho_scale, cam.location = span, where
    sc.render.resolution_x, sc.render.resolution_y = size
    sc.render.filepath = path
    bpy.ops.render.render(write_still=True)
    print("PREVIEW picture", path)
if close:
    shots = []
    for k, (x, turn) in enumerate(((-1.1, 0), (1.0, 0), (-1.1, 35))):
        r = math.radians(turn)
        cam.data.ortho_scale, cam.location = 1.0, (x + 8 * math.sin(r), -8 * math.cos(r), 1.35)
        cam.rotation_euler = (math.radians(90), 0, r)
        sc.render.resolution_x, sc.render.resolution_y = 1000, 700
        sc.render.filepath = os.path.splitext(png)[0] + f"_close{k}.png"
        bpy.ops.render.render(write_still=True)
        shots.append(sc.render.filepath)
    row = np.concatenate([np.array(bpy.data.images.load(f).pixels[:], np.float32).reshape(700, 1000, 4)
                          for f in shots], axis=1)
    image = bpy.data.images.new("close", 3000, 700)
    image.pixels.foreach_set(row.ravel())
    image.filepath_raw, image.file_format = os.path.splitext(png)[0] + "_close.png", "PNG"
    image.save()
    for f in shots:
        os.remove(f)
    print("PREVIEW picture", image.filepath_raw)
