"""Convert older-generation characters (Genesis 1, 2, 3, 8) into Genesis 9 characters.

Runs inside Blender (geometry with ``mathutils``, skin transfer with Cycles baking); see
``run_characters.py``. For each character preset this writes:

* a Genesis 9 shape morph that reproduces the character's body, with joint offsets so
  "Fit Skeleton to Shape" moves the skeleton with it;
* the character's skin on Genesis 9's own UV layout: every map the older skin's surfaces use (colour, gloss,
  bump, translucency ...) baked once per UV tile, and each Genesis 9 surface given the older surface's own
  material (the one most of it lies on) with those maps in place of the old ones;
* a Genesis 9 character preset that loads Genesis 9 with that shape and skin, and Genesis 9's own eyes, mouth,
  eyelashes and tear (its base preset loads the body alone: DAZ Studio adds them with a script), the eyes with the
  character's own iris, pupil and sclera baked onto them.

Not carried over, and said so in the report (``not_carried``): HD morph detail (.dhdm), dials that are not in the
library or that only scale or move bones, geografts, and the hair and clothing the character file wears (those
are for the refit).

How the two bodies are matched: Genesis 9 ships clone shapes that turn its mesh into each
older figure. The older figure is re-posed into Genesis 9's rest pose (the same calibrated
pose the clothing refit uses), so the cloned Genesis 9 and the older body coincide to a few
millimetres. Every Genesis 9 vertex is tied to the nearest point of the older body; the
character's own shape is carried across at those points, and the bake reads the older skin
there.
"""
from __future__ import annotations

import copy
import os
import re
import shutil
import time

import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import g9fit

G9_PRESET = "/People/Genesis 9/Genesis 9.duf"
G9_UV = "/data/Daz 3D/Genesis 9/Base/UV Sets/Daz 3D/Base/Base Multi UDIM.dsf#Base Multi UDIM"
MORPH_DIR = "/data/Daz 3D/Genesis 9/Base/Morphs/Converted"
PRESET_DIR = "/People/Genesis 9/Characters/Converted"
TEXTURE_DIR = "/Runtime/Textures/Converted"

# figure .dsf file name -> generation key used by g9fit (clone shape, calibrated pose)
FIGURE_KEYS = {
    "genesis8female": "/genesis 8/female", "genesis8_1female": "/genesis 8/female",
    "genesis8male": "/genesis 8/male", "genesis8_1male": "/genesis 8/male",
    "genesis3female": "/genesis 3/female", "genesis3male": "/genesis 3/male",
    "genesis2female": "/genesis 2/female", "genesis2male": "/genesis 2/male",
    "genesis": "/genesis",
}
GENERATION_LABEL = {
    "/genesis 8/female": "Genesis 8 Female", "/genesis 8/male": "Genesis 8 Male",
    "/genesis 3/female": "Genesis 3 Female", "/genesis 3/male": "Genesis 3 Male",
    "/genesis 2/female": "Genesis 2 Female", "/genesis 2/male": "Genesis 2 Male",
    "/genesis": "Genesis",
}
# Older surfaces that are not skin: they must not be sampled for the Genesis 9 body.
NOT_SKIN = re.compile(r"iris|irises|pupil|sclera|cornea|eyemoisture|eye moisture|eyesocket|eyelash|lashes|"
                      r"teeth|tongue|tear|eyereflection|lacrimal", re.I)
NORMAL_CHANNELS = {"Normal Map"}           # baked as tangent normals of the Genesis 9 surface, not as colours
COLOR_TYPES = {"float_color", "color"}      # channel types whose maps are colours (sRGB); the others are data
# Genesis 9's own eyes, mouth, eyelashes and tear: wearables beside the base preset, merged into the character
G9_ANATOMY_DIR = "/People/Genesis 9/Anatomy/Daz Originals/Base Anatomy"
# ("Genesis 9 Tear" is a refractive film along the lids: a renderer without refraction draws it as a white rim
# round the eye)
G9_ANATOMY = ("Genesis 9 Eyes", "Genesis 9 Mouth", "Genesis 9 Eyelashes", "Genesis 9 Tear")
# what DAZ Studio's "Character Addon Loader" script loads after the base preset: the same figures, and the material
# preset that gives each its look (the wearables alone are bare: white eyes, lashes as solid cards)
G9_EYES_FIGURE = "/data/Daz 3D/Genesis 9/Genesis 9 Eyes/Genesis9Eyes.dsf"
EYE_SOURCE = re.compile(r"iris|irises|pupil|sclera", re.I)     # the older eyeball itself (not cornea / moisture)
EYE_CHANNELS = ("diffuse", "Translucency Color")               # what the baked eye map goes on
G9_SCRIPT_LOADS = "/data/Daz 3D/Genesis 9/{name}/Tools/Script Loads/{name}{mat}.duf"


class Skip(Exception):
    pass


def generation(fig_path):
    key = FIGURE_KEYS.get(os.path.splitext(os.path.basename(fig_path))[0].lower())
    if key is None:
        raise Skip(f"not an older Genesis base figure: {fig_path}")
    return key


def _slug(text):
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")


# -- geometry -------------------------------------------------------------------------
def character_shape(lib, dson, fig, values):
    """Vertices of the older figure with the character's dials applied (DAZ space, cm), the number of shape
    morphs summed, and what of the dials is not in that shape: {"hd": [labels], "missing": [ids],
    "bone_only": [labels], "scaled_bones": [bone ids]}."""
    base = np.asarray(fig.verts, dtype=np.float64)
    lost = {"hd": [], "missing": [], "bone_only": [], "scaled_bones": []}
    if not values:
        return base.copy(), 0, lost
    index = dson.morphs.build_index(lib, fig.morph_dir, None)
    graph = dson.morphs.MorphGraph(index["entries"])
    active, bones = graph.evaluate(values)
    shaped = base.copy()
    used = 0
    for mid, v in active.items():
        entry = graph.by_id.get(mid)
        if abs(v) < 1e-6:
            continue
        if not entry:
            lost["missing"].append(mid)                  # set by the character, its morph file is not installed
            continue
        if not entry["deltas"]:
            if not graph.forward.get(mid) and graph.bone_by_input.get(mid):
                lost["bone_only"].append(entry["label"])     # drives bones and no shape (a scale or pose dial)
            continue
        d = dson.morphs.load_deltas(lib, entry)
        if not d:
            continue
        a = np.asarray(d, dtype=np.float64)
        idx = a[:, 0].astype(np.int64)
        ok = idx < len(shaped)
        shaped[idx[ok]] += v * a[ok, 1:4]
        used += 1
        if lib.resolve(os.path.splitext(entry["file"])[0] + ".dhdm"):
            lost["hd"].append(entry["label"])            # its subdivision-level detail stays behind
    for (bone, prop), (add, mult) in bones.items():
        if "scale" in prop and (abs(add) > 1e-4 or abs(mult - 1.0) > 1e-4):
            lost["scaled_bones"].append(bone)
    return shaped, used, {k: sorted(set(v)) for k, v in lost.items()}


def worn_items(lib, scene, inst):
    """What the character file loads besides the body: ([geograft labels], [other worn labels]). A geograft is a
    figure whose geometry replaces faces of the body ("graft" in its geometry)."""
    grafts, worn = [], []
    for f in scene.figures:
        if f is inst or not f.path:
            continue
        try:
            geos = lib.load(f.path).get("geometry_library") or ()
        except (FileNotFoundError, ValueError):
            geos = ()
        geo = next((g for g in geos if g.get("id") == f.geometry_id), geos[0] if len(geos) == 1 else {})
        (grafts if geo.get("graft") else worn).append(f.label)
    return grafts, worn


def _some(names, limit=6):
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def not_carried(lost, grafts, worn):
    """Report lines for what the Genesis 9 character does not have that the older one had."""
    out = []
    if lost["hd"]:
        out.append(f"HD detail of {len(lost['hd'])} morph(s) (.dhdm; only the base-resolution shape is "
                   f"carried): {_some(lost['hd'])}")
    if lost["missing"]:
        out.append(f"{len(lost['missing'])} dial(s) the character sets are not in the library (their morph "
                   f"files are missing, the shape is without them): {_some(lost['missing'])}")
    if lost["bone_only"]:
        out.append(f"{len(lost['bone_only'])} dial(s) that move or scale bones and have no shape of their own: "
                   f"{_some(lost['bone_only'])}")
    if lost["scaled_bones"]:
        out.append(f"bone scaling by the character's dials ({len(lost['scaled_bones'])} bone(s): "
                   f"{_some(lost['scaled_bones'])})")
    if grafts:
        out.append(f"geograft(s): {_some(grafts)}")
    if worn:
        out.append(f"{len(worn)} item(s) the character file wears (convert them with 'refit'; eyes, mouth, "
                   f"eyelashes and tear are Genesis 9's own): {_some(worn)}")
    return out


def _tris(polys):
    tris, owner = [], []
    for pi, p in enumerate(polys):
        for i in range(1, len(p) - 1):
            tris.append((p[0], p[i], p[i + 1]))
            owner.append(pi)
    return np.asarray(tris, dtype=np.int64), np.asarray(owner, dtype=np.int64)


def correspondence(body, key, old_posed_base, old_polys):
    """For each Genesis 9 vertex: (triangle of the older mesh, barycentric weights, offset, gap, older polygon)."""
    clone_shape, _tree = body.clone(key)
    tris, owner = _tris(old_polys)
    tree = BVHTree.FromPolygons([Vector(v) for v in old_posed_base], [tuple(int(i) for i in t) for t in tris])
    n = len(clone_shape)
    tri = np.zeros(n, dtype=np.int64)
    near = np.zeros((n, 3))
    gap = np.zeros(n)
    for i in range(n):
        hit = tree.find_nearest(Vector(clone_shape[i]))
        near[i], tri[i], gap[i] = hit[0], hit[2], hit[3]
    tv = tris[tri]
    bc = g9fit._barycentric(near, old_posed_base[tv[:, 0]], old_posed_base[tv[:, 1]], old_posed_base[tv[:, 2]])
    offset = clone_shape - near            # how far the cloned skin sits off the older skin
    return tv, bc, offset, gap, owner[tri]


def surface_votes(g9_polys, g9_groups, g9_poly_group, vert_poly, old_groups, old_poly_group):
    """{Genesis 9 surface: the older skin surface most of its faces lie on, or None}. Not by name: Genesis 8 has
    Face / Lips / Ears / Torso, Genesis 2 Head / Hips / Shoulders / Forearms, Genesis 9 Head / Body / Arms / Legs."""
    count = {g: {} for g in g9_groups}
    for pi, p in enumerate(g9_polys):
        og = old_groups[int(old_poly_group[int(vert_poly[p[0]])])]
        if NOT_SKIN.search(og):
            continue
        c = count[g9_groups[int(g9_poly_group[pi])]]
        c[og] = c.get(og, 0) + 1
    return {g: (max(sorted(c), key=c.get) if c else None) for g, c in count.items()}


def converted_shape(body, tv, bc, offset, old_posed_char):
    """Genesis 9 vertices that follow the character's surface at the matched points."""
    on_char = (old_posed_char[tv] * bc[:, :, None]).sum(axis=1)
    return on_char + offset


def joint_offsets(body, deltas, radius=6.0):
    """Per bone, how far its head and tail move with the new shape (cm, DAZ space)."""
    verts = body.verts
    out = {}
    for b in body.fig.bones:
        moves = {}
        for name, point in (("center_point", np.array(b.center)), ("end_point", np.array(b.end))):
            d = np.linalg.norm(verts - point, axis=1)
            near = np.argsort(d)[:24]
            near = near[d[near] < radius] if (d[near] < radius).sum() >= 4 else near[:8]
            w = 1.0 / (d[near] + 0.5)
            moves[name] = (deltas[near] * w[:, None]).sum(axis=0) / w.sum()
        out[b.id] = moves
    return out


# -- writing --------------------------------------------------------------------------
def morph_group(key, name):
    """DAZ-style group path, which also tells Layfigure the shape's sex."""
    sex = "Feminine" if key.endswith("/female") else "Masculine" if key.endswith("/male") else \
        "Feminine" if "female" in name.lower() else "Masculine" if re.search(r"(?<!fe)male", name.lower()) else ""
    return f"/Full Body/People/{sex}/Converted" if sex else "/Full Body/Converted"


def write_morph(out_root, morph_id, label, deltas, joints, group="/Full Body/Converted", auto_follow=False):
    rel = f"{MORPH_DIR}/{morph_id}.dsf"
    keep = np.nonzero(np.abs(deltas).max(axis=1) > 1e-4)[0]
    fig_url = g9fit._url(g9fit.G9_FIGURE)
    formulas = []
    for bone, moves in joints.items():
        for prop, v in moves.items():
            for axis, val in zip("xyz", v):
                if abs(val) < 1e-3:
                    continue
                formulas.append({
                    "output": f"Genesis9:{fig_url}#{bone}?{prop}/{axis}",
                    "operations": [{"op": "push", "url": f"Genesis9:#{morph_id}?value"},
                                   {"op": "push", "val": round(float(val), 4)}, {"op": "mult"}]})
    doc = {
        "file_version": "0.6.0.0",
        "asset_info": {"id": g9fit._url(rel), "type": "modifier",
                       "contributor": {"author": "Layfigure Import"},
                       "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        "modifier_library": [{
            "id": morph_id, "name": morph_id, "parent": f"{fig_url}#Genesis9",
            "presentation": {"type": "Modifier/Shape", "label": label},
            "channel": dict({"id": "value", "type": "float", "name": morph_id, "label": label, "value": 0,
                             "min": 0, "max": 1, "clamped": True, "visible": True},
                            **({"auto_follow": True} if auto_follow else {})),
            "region": "Actor", "group": group,
            "morph": {"vertex_count": len(deltas),
                      "deltas": {"count": int(len(keep)),
                                 "values": [[int(i), *[round(float(c), 5) for c in deltas[i]]] for i in keep]}},
            "formulas": formulas}]}
    g9fit._write_json(g9fit.out_path(out_root, rel), doc)
    return rel, len(keep), len(formulas)


def _channels_of(mat):
    """Every channel dict of a material entry (scene instance or library definition)."""
    for v in mat.values():
        if isinstance(v, dict) and isinstance(v.get("channel"), dict):
            yield v["channel"]
    for e in mat.get("extra") or ():
        for c in e.get("channels") or ():
            if isinstance(c.get("channel"), dict):
                yield c["channel"]


def _retarget_images(mat, tex):
    """The maps of a copied older material: each one baked for this surface (``tex``: channel id -> library path)
    in place of the old one, the others dropped (they are laid out for the older figure's UVs)."""
    for ch in _channels_of(mat):
        had = ch.pop("image_file", None) or ch.pop("image", None)
        ch.pop("image", None)
        if ch.get("id") in tex:
            ch["image_file"] = g9fit._url(tex[ch["id"]])
        elif had:
            ch.pop("image_modification", None)


def channel_types(src_doc):
    """channel id -> type ("float_color", "float" ...) over the materials of a character file."""
    out = {}
    for m in list(src_doc.get("material_library") or ()) + list((src_doc.get("scene") or {}).get("materials") or ()):
        for ch in _channels_of(m):
            if ch.get("id") and ch.get("type"):
                out.setdefault(ch["id"], ch["type"])
    return out


def merge_anatomy(lib, base, log=None):
    """Genesis 9's eyes, mouth, eyelashes and tear into the character's scene, fitted to "#Genesis9". Their files
    are wearables for a selected figure with bone node ids of their own ("hip", "head": the body's too), so ids
    already in the scene get a suffix. Their look comes from the "MAT" material preset DAZ's loader script applies:
    its materials replace the bare ones, and its channel keys ("animations", where such presets keep values and
    maps) are kept as they are - they name the figure's node, which keeps its id. -> the names merged."""
    from urllib.parse import quote, unquote
    scene = base.setdefault("scene", {})
    done = []
    for k, name in enumerate(G9_ANATOMY, 1):
        rel = next((r for r in (f"{G9_ANATOMY_DIR}/{name}.duf", G9_SCRIPT_LOADS.format(name=name, mat=""))
                    if lib.resolve(r)), None)
        if rel is None:
            continue
        doc = copy.deepcopy(lib.load(rel))
        add = doc.get("scene") or {}
        mat_rel = G9_SCRIPT_LOADS.format(name=name, mat=" MAT")
        if lib.resolve(mat_rel):
            mat_doc = copy.deepcopy(lib.load(mat_rel))
            look = mat_doc.get("scene") or {}
            named = {g for m in look.get("materials") or () for g in m.get("groups") or ()}
            own = {g for m in add.get("materials") or () for g in m.get("groups") or ()}
            keys = [a for a in look.get("animations") or () if "#materials/" in a.get("url", "")]
            # a look named for a surface the figure does not have goes on the figure's surfaces it leaves bare
            # (the eyelashes' preset says "Eyelashes", the mesh has "Eyelashes Lower" and "Eyelashes Upper")
            stray = [m for m in look.get("materials") or () if not set(m.get("groups") or ()) & own]
            bare = [m for m in add.get("materials") or () if not set(m.get("groups") or ()) & named]
            extra = []
            if len(stray) == 1 and bare:
                src_group = (stray[0].get("groups") or [""])[0]
                mark = "#materials/" + quote(src_group, safe="") + ":"
                for m in bare:
                    group = (m.get("groups") or [""])[0]
                    twin = copy.deepcopy(stray[0])
                    twin["id"], twin["groups"] = m.get("id"), [group]
                    extra.append(twin)
                    keys += [dict(a, url=a["url"].replace(mark, "#materials/" + quote(group, safe="") + ":"))
                             for a in look.get("animations") or () if mark in a.get("url", "")]
                bare = []
            add["materials"] = [m for m in look.get("materials") or () if m not in stray or not extra] + extra + bare
            have = {m.get("id") for m in mat_doc.get("material_library") or ()}
            doc["material_library"] = list(mat_doc.get("material_library") or ()) + [
                m for m in doc.get("material_library") or () if m.get("id") not in have]
            doc["image_library"] = list(mat_doc.get("image_library") or ()) + list(doc.get("image_library") or ())
            scene.setdefault("animations", []).extend(keys)
        used = {n.get("id") for n in scene.get("nodes") or ()}
        rename = {n["id"]: f"{n['id']}-a{k}" for n in add.get("nodes") or () if n.get("id") in used}
        for n in add.get("nodes") or ():
            for key in ("parent", "conform_target"):
                ref = n.get(key)
                if not ref:
                    continue
                if "@selection" in ref:
                    n[key] = "#Genesis9"
                elif ref.startswith("#") and unquote(ref[1:]) in rename:
                    n[key] = "#" + quote(rename[unquote(ref[1:])], safe="")
            n["id"] = rename.get(n["id"], n["id"])
        scene.setdefault("nodes", []).extend(add.get("nodes") or ())
        used_mod = {m.get("id") for m in scene.get("modifiers") or ()}
        for m in add.get("modifiers") or ():
            if m.get("id") in used_mod:
                m["id"] = f"{m['id']}-a{k}"
            scene.setdefault("modifiers", []).append(m)
        lib_ids = {m.get("id") for m in base.get("material_library") or ()}
        lib_rename = {}
        for m in doc.get("material_library") or ():
            if m.get("id") in lib_ids:
                lib_rename[m["id"]] = f"{m['id']} a{k}"
                m["id"] = lib_rename[m["id"]]
            base.setdefault("material_library", []).append(m)
        used_mat = {m.get("id") for m in scene.get("materials") or ()}
        for m in add.get("materials") or ():
            if m.get("id") in used_mat:
                m["id"] = f"{m['id']}-a{k}"
            url = m.get("url") or ""
            if url.startswith("#") and unquote(url[1:]) in lib_rename:
                m["url"] = "#" + quote(lib_rename[unquote(url[1:])], safe="")
            scene.setdefault("materials", []).append(m)
        have_img = {i.get("id") for i in base.get("image_library") or ()}
        for im in doc.get("image_library") or ():
            if im.get("id") not in have_img:
                base.setdefault("image_library", []).append(im)
        done.append(name)
    return done


def write_preset(lib, out_root, preset_rel, morph_rel, morph_id, label, textures, thumb_src, src_doc=None,
                 votes=None, eyes=None):
    """Genesis 9 character preset: the base Genesis 9 file plus the shape, the older skin and Genesis 9's own
    eyes, mouth, eyelashes and tear. ``textures``: {Genesis 9 surface: {channel id: baked map}}; ``votes``:
    {Genesis 9 surface: older surface}, whose material (in ``src_doc``) that surface gets."""
    from urllib.parse import quote, unquote
    base = copy.deepcopy(lib.load(G9_PRESET))
    base["asset_info"] = dict(base.get("asset_info") or {}, id=g9fit._url(preset_rel),
                              modified=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    scene = base.setdefault("scene", {})
    scene.setdefault("modifiers", []).append({
        "id": morph_id, "url": f"{g9fit._url(morph_rel)}#{morph_id}", "parent": "#Genesis9",
        "channel": {"id": "value", "type": "float", "name": "Value", "value": 0, "current_value": 1}})
    old_scene = {g: m for m in ((src_doc or {}).get("scene") or {}).get("materials") or () for g in m.get("groups") or ()}
    old_lib = {m.get("id"): m for m in (src_doc or {}).get("material_library") or ()}
    surfaces = []
    for n, m in enumerate(list(scene.get("materials") or ())):
        group = (m.get("groups") or [""])[0]
        old = old_scene.get((votes or {}).get(group))
        if old is None or not textures.get(group):
            continue                                   # nothing to carry over: Genesis 9's stock surface stays
        new = copy.deepcopy(old)
        new["id"], new["geometry"], new["groups"] = m.get("id"), m.get("geometry"), [group]
        if m.get("uv_set"):
            new["uv_set"] = m["uv_set"]
        else:
            new.pop("uv_set", None)
        _retarget_images(new, textures[group])
        url = old.get("url") or ""
        if url.startswith("#") and unquote(url[1:]) in old_lib:     # its definition travels with it
            definition = copy.deepcopy(old_lib[unquote(url[1:])])
            definition["id"] = f"Converted {group}"
            _retarget_images(definition, textures[group])
            base.setdefault("material_library", []).append(definition)
            new["url"] = "#" + quote(definition["id"], safe="")
        scene["materials"][n] = new
        surfaces.append(group)
    anatomy = merge_anatomy(lib, base)
    if eyes and eyes[0] and "Genesis 9 Eyes" in anatomy:
        eye_look(base, *eyes)
    real = g9fit.out_path(out_root, preset_rel)
    g9fit._write_json(real, base)
    if thumb_src and os.path.isfile(thumb_src):
        g9fit._copy(thumb_src, real[:-4] + ".png")
    return real, surfaces, anatomy


# -- skin transfer (Cycles bake) -------------------------------------------------------
def _mesh_object(bpy, name, verts, polys, uvs, uv_name, material_index=None):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], [tuple(p) for p in polys])
    if material_index is not None and len(material_index) == len(me.polygons):
        me.polygons.foreach_set("material_index", list(material_index))
    if uvs is not None:
        if len(uvs) != len(me.loops):
            raise RuntimeError(f"{name}: {len(uvs)} UV corners for {len(me.loops)} mesh corners "
                               f"({len(polys)} faces in, {len(me.polygons)} made)")
        layer = me.uv_layers.new(name=uv_name)
        layer.data.foreach_set("uv", np.asarray(uvs, dtype=np.float32).ravel())
    me.update()
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _source_material(bpy, name, real, colorspace, normal, color=(1.0, 1.0, 1.0), tint=None):
    """An emission (or normal-mapped) material showing one map of an older surface; white without one, so the
    surface's own value stays what multiplies it (``color``: what a surface without a map shows instead;
    ``tint``: a colour the map is multiplied by, where the value does not travel with the material)."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    image = None
    if real:
        try:
            image = bpy.data.images.load(real, check_existing=True)
            image.colorspace_settings.name = colorspace
        except RuntimeError:
            image = None
    if normal:
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        nt.links.new(bsdf.outputs[0], out.inputs["Surface"])
        if image is not None:
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.image = image
            nm = nt.nodes.new("ShaderNodeNormalMap")
            nm.uv_map = "SOURCE_UV"
            nt.links.new(tex.outputs["Color"], nm.inputs["Color"])
            nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
        return mat
    emit = nt.nodes.new("ShaderNodeEmission")
    nt.links.new(emit.outputs[0], out.inputs["Surface"])
    if image is not None:
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = image
        if tint is not None:
            mul = nt.nodes.new("ShaderNodeMixRGB")
            mul.blend_type = "MULTIPLY"
            mul.inputs["Fac"].default_value = 1.0
            mul.inputs["Color2"].default_value = (*[float(c) for c in tint[:3]], 1.0)
            nt.links.new(tex.outputs["Color"], mul.inputs["Color1"])
            nt.links.new(mul.outputs["Color"], emit.inputs["Color"])
        else:
            nt.links.new(tex.outputs["Color"], emit.inputs["Color"])
    else:
        emit.inputs["Color"].default_value = (*[float(c) for c in color[:3]], 1.0)
    return mat


def bake_skin(bpy, lib, g9_verts, g9_polys, g9_uvs, g9_groups, g9_poly_group, old_verts, old_polys,
              old_uvs, old_groups, old_poly_group, old_channels, out_dir_real, out_dir_rel, stem,
              resolution=2048, types=None):
    """Bake the older skin onto Genesis 9 UV tiles: every channel an older skin surface has a map on, each
    distinct set of maps once (one face map often feeds eight channels). ``types``: channel id -> type (colour
    channels are sRGB). Returns {g9 surface: {channel id: library path}}."""
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 1
    scene.render.bake.use_selected_to_active = True
    scene.render.bake.cage_extrusion = 0.6       # cm: the two bodies coincide to a few millimetres
    scene.render.bake.max_ray_distance = 1.5
    scene.render.bake.margin = 8

    # Older body: only skin surfaces, so eyes, lashes and teeth are never sampled.
    skin_groups = [i for i, g in enumerate(old_groups) if not NOT_SKIN.search(g)]
    keep = [pi for pi, gi in enumerate(old_poly_group) if gi in skin_groups]
    polys = [old_polys[pi] for pi in keep]
    loops = []
    corner = 0
    starts = []
    for p in old_polys:
        starts.append(corner)
        corner += len(p)
    for pi in keep:
        loops.extend(old_uvs[starts[pi]:starts[pi] + len(old_polys[pi])])
    src = _mesh_object(bpy, "BakeSource", old_verts, polys, loops, "SOURCE_UV")
    src_material_index = [int(old_poly_group[pi]) for pi in keep]

    # Genesis 9 faces grouped by UV tile (1001 = u in 0..1, 1002 = 1..2, ...).
    g9_starts, corner = [], 0
    for p in g9_polys:
        g9_starts.append(corner)
        corner += len(p)
    face_tile = [1001 + int(np.floor(np.mean([g9_uvs[g9_starts[pi] + k][0] for k in range(len(p))])))
                 for pi, p in enumerate(g9_polys)]
    tiles = {}
    for gi, g in enumerate(g9_groups):
        ts = [face_tile[pi] for pi, pg in enumerate(g9_poly_group) if pg == gi]
        if ts:
            tiles[g] = int(np.bincount(ts).argmax())
    targets = {}
    for t in sorted(set(face_tile)):
        faces = [pi for pi, ft in enumerate(face_tile) if ft == t]
        uv = []
        for pi in faces:
            for k in range(len(g9_polys[pi])):
                u, v = g9_uvs[g9_starts[pi] + k]
                uv.append((u - (t - 1001), v))
        targets[t] = _mesh_object(bpy, f"BakeTarget {t}", g9_verts, [g9_polys[pi] for pi in faces], uv, "UVMap")

    results = {g: {} for g in g9_groups}
    os.makedirs(out_dir_real, exist_ok=True)
    types = types or {}
    ids = sorted({cid for gi in skin_groups for cid, c in (old_channels.get(old_groups[gi]) or {}).items()
                  if c.get("image")}, key=lambda c: (c != "diffuse", c))
    baked = {}                                   # (maps per older surface, colour space, normal) -> file stem
    for cid in ids:
        reals = tuple((lib.resolve(c["image"]) or c["image"]) if (c := (old_channels.get(g) or {}).get(cid)) and c.get("image")
                      and gi in skin_groups else None for gi, g in enumerate(old_groups))
        reals = tuple(r if r and os.path.isfile(r) else None for r in reals)
        if not any(reals):
            continue
        normal = cid in NORMAL_CHANNELS
        colorspace = "sRGB" if types.get(cid) in COLOR_TYPES else "Non-Color"
        key = (reals, colorspace, normal)
        if key not in baked:
            name = f"{stem}_{len(baked) + 1:02d}"
            baked[key] = name
            src.data.materials.clear()
            for gi, g in enumerate(old_groups):
                src.data.materials.append(_source_material(bpy, f"S {g} {name}", reals[gi], colorspace, normal))
            # Only now: Blender clamps face material numbers to the slots that exist.
            src.data.polygons.foreach_set("material_index", src_material_index)
            src.data.update()
            for t, dst in targets.items():
                img = bpy.data.images.new(f"{name}_{t}", resolution, resolution, alpha=False)
                img.colorspace_settings.name = colorspace
                tmat = bpy.data.materials.new(f"T {name} {t}")
                tmat.use_nodes = True
                node = tmat.node_tree.nodes.new("ShaderNodeTexImage")
                node.image = img
                tmat.node_tree.nodes.active = node
                dst.data.materials.clear()
                dst.data.materials.append(tmat)
                for o in list(bpy.context.scene.objects):
                    if o is not None:
                        o.select_set(False)
                src.select_set(True)
                dst.select_set(True)
                bpy.context.view_layer.objects.active = dst
                if normal:
                    bpy.ops.object.bake(type="NORMAL", normal_space="TANGENT", use_selected_to_active=True)
                else:
                    bpy.ops.object.bake(type="EMIT", use_selected_to_active=True)
                img.filepath_raw = os.path.join(out_dir_real, f"{name}_{t}.png")
                img.file_format = "PNG"
                img.save()
                g9fit.WRITTEN.append(img.filepath_raw)
                bpy.data.images.remove(img)
        for g, t in tiles.items():
            results[g][cid] = f"{out_dir_rel}/{baked[key]}_{t}.png"
    for o in [src] + list(targets.values()):
        me = o.data
        bpy.data.objects.remove(o)
        bpy.data.meshes.remove(me)
    return results


def bake_eyes(bpy, lib, dson, old_verts, old_polys, old_uvs, old_groups, old_poly_group, old_channels,
              out_dir_real, out_dir_rel, stem, resolution=1024):
    """The older figure's own eyes (iris, pupil, sclera: part of its body mesh) baked onto the UVs of Genesis 9's
    eye figure. For the bake both are made balls about the older eye's centre, Genesis 9's just outside, the iris
    and pupil just outside the sclera: read along the surface, the recessed iris and the sclera's lip around it came
    out as rings, and the pupil (a surface without a map) as the back of the eye seen through a hole.
    -> (library path of the map, the Genesis 9 eye surfaces it is for), or (None, []) without eye maps to carry.
    Genesis 9's stock eye look is a sclera with the iris as a placed layer; a character has its own iris."""
    if not lib.resolve(G9_EYES_FIGURE):
        return None, []
    src_groups = [i for i, g in enumerate(old_groups) if EYE_SOURCE.search(g)]
    keep = [pi for pi, gi in enumerate(old_poly_group) if gi in src_groups]
    if not keep or not any(((old_channels.get(old_groups[i]) or {}).get("diffuse") or {}).get("image")
                           for i in src_groups):
        return None, []
    old_verts = np.asarray(old_verts, dtype=np.float64).copy()
    front = {i for i in src_groups if not re.search(r"sclera", old_groups[i], re.I)}     # iris, pupil
    eyes = dson.figure.load_figure(lib, G9_EYES_FIGURE)
    ev = np.asarray(eyes.verts, dtype=np.float64).copy()
    e_uvs = dson.figure.load_uvs(lib, eyes)
    surfaces = [i for i, g in enumerate(eyes.material_names) if re.match(r"eye\b(?!\s*moisture)", g, re.I)]
    e_starts, corner = [], 0
    for p in eyes.polys:
        e_starts.append(corner)
        corner += len(p)
    e_keep = [pi for pi, gi in enumerate(eyes.poly_material) if gi in surfaces]
    old_ids = np.unique([v for pi in keep for v in old_polys[pi]])
    for gi in surfaces:                                  # each eyeball over the older one of its side
        ids = np.unique([v for pi in e_keep if eyes.poly_material[pi] == gi for v in eyes.polys[pi]])
        c9 = ev[ids].mean(axis=0)
        side = old_ids[np.sign(old_verts[old_ids, 0]) == np.sign(c9[0])]
        if not len(ids) or not len(side):
            return None, []
        c0 = old_verts[side].mean(axis=0)
        r0 = np.linalg.norm(old_verts[side] - c0, axis=1).mean()

        def ball(points, centre, radius):
            d = points - centre
            return c0 + radius * d / np.maximum(np.linalg.norm(d, axis=1, keepdims=True), 1e-9)
        in_front = np.unique([v for pi in keep if old_poly_group[pi] in front for v in old_polys[pi]])
        old_verts[side] = ball(old_verts[side], c0, r0)
        mine = in_front[np.sign(old_verts[in_front, 0]) == np.sign(c9[0])] if len(in_front) else in_front
        old_verts[mine] = ball(old_verts[mine], c0, r0 * 1.02)
        # Genesis 9's pupil is a pit reaching the middle of the eyeball: from the centre its floor points backwards
        # and read the back of the older eye. What lies inside the ball is brought forward (+z) to the pupil's middle.
        d9 = ev[ids] - c9
        r9 = float(np.median(np.linalg.norm(d9, axis=1)))
        pit = np.linalg.norm(d9, axis=1) < 0.85 * r9
        d9[pit, :2] *= 0.05                              # onto the middle of the pupil: all of the pit is pupil
        d9[pit, 2] = r9
        ev[ids] = ball(c9 + d9, c9, r0 * 1.04)
    starts, corner = [], 0
    for p in old_polys:
        starts.append(corner)
        corner += len(p)
    loops = [uv for pi in keep for uv in old_uvs[starts[pi]:starts[pi] + len(old_polys[pi])]]
    src = _mesh_object(bpy, "EyeSource", old_verts, [old_polys[pi] for pi in keep], loops, "SOURCE_UV")
    for gi, g in enumerate(old_groups):
        c = (old_channels.get(g) or {}).get("diffuse") or {}
        real = lib.resolve(c["image"]) or c["image"] if c.get("image") and gi in src_groups else None
        v = c.get("value")
        v = v if isinstance(v, (list, tuple)) and len(v) >= 3 else None
        if re.search(r"pupil", g, re.I):                 # a pupil is black, whatever map its surface was given
            real, v = None, (0.0, 0.0, 0.0)              # (it can be the eye map, white at that spot)
        # the map times the surface's own colour
        src.data.materials.append(_source_material(
            bpy, f"E {g}", real if real and os.path.isfile(real) else None, "sRGB", False,
            color=v or (0.0, 0.0, 0.0), tint=v))
    src.data.polygons.foreach_set("material_index", [int(old_poly_group[pi]) for pi in keep])
    src.data.update()
    uv = [tuple(e_uvs[e_starts[pi] + k]) for pi in e_keep for k in range(len(eyes.polys[pi]))]
    uv = [(u - np.floor(u) if u > 1 else u, v) for u, v in uv]
    dst = _mesh_object(bpy, "EyeTarget", ev, [eyes.polys[pi] for pi in e_keep], uv, "UVMap")
    bake = bpy.context.scene.render.bake
    was = (bake.cage_extrusion, bake.max_ray_distance, bake.use_selected_to_active)
    bpy.context.scene.render.engine = "CYCLES"
    bpy.context.scene.cycles.samples = 1
    bake.use_selected_to_active, bake.cage_extrusion, bake.max_ray_distance, bake.margin = True, 0.05, 0.4, 8
    img = bpy.data.images.new(f"{stem}_eyes", resolution, resolution, alpha=False)
    tmat = bpy.data.materials.new("T eyes")
    tmat.use_nodes = True
    node = tmat.node_tree.nodes.new("ShaderNodeTexImage")
    node.image = img
    tmat.node_tree.nodes.active = node
    dst.data.materials.append(tmat)
    for o in list(bpy.context.scene.objects):
        o.select_set(False)
    src.select_set(True)
    dst.select_set(True)
    bpy.context.view_layer.objects.active = dst
    try:
        bpy.ops.object.bake(type="EMIT", use_selected_to_active=True)
        os.makedirs(out_dir_real, exist_ok=True)
        img.filepath_raw = os.path.join(out_dir_real, f"{stem}_eyes.png")
        img.file_format = "PNG"
        img.save()
        g9fit.WRITTEN.append(img.filepath_raw)
    finally:
        bake.cage_extrusion, bake.max_ray_distance, bake.use_selected_to_active = was
        bpy.data.images.remove(img)
        for o in (src, dst):
            me = o.data
            bpy.data.objects.remove(o)
            bpy.data.meshes.remove(me)
    return f"{out_dir_rel}/{stem}_eyes.png", [eyes.material_names[gi] for gi in surfaces]


def eye_look(base, path, surfaces):
    """The baked eye map on Genesis 9's eye surfaces of a character scene: in place of the stock layered colour
    (channel keys), and without the stock normal map, whose iris is a placed layer of another eye."""
    from urllib.parse import quote
    scene = base.get("scene") or {}
    marks = ["#materials/" + quote(g, safe="") + ":?" for g in surfaces]
    chans = [quote(c, safe="") for c in EYE_CHANNELS + ("Normal Map",)]

    def stock(url):
        if not any(m in url for m in marks) or not url.endswith(("/image", "/image_file")):
            return False
        return any(f"?{c}/" in url or f"/channels/{c}/" in url for c in chans)
    keys = [a for a in scene.get("animations") or () if not stock(a.get("url", ""))]
    for g in surfaces:
        for c in EYE_CHANNELS:
            where = "diffuse" if c == "diffuse" else f"extra/studio_material_channels/channels/{quote(c, safe='')}"
            keys.append({"url": f"Genesis9Eyes#materials/{quote(g, safe='')}:?{where}/image_file",
                         "keys": [[0, g9fit._url(path)]]})
    scene["animations"] = keys


# -- driver ---------------------------------------------------------------------------
def convert_character(bpy, lib, dson, body, preset_rel, out_root, overwrite=False, resolution=2048,
                      bake=True):
    scene = dson.scene.parse_scene(lib, preset_rel)
    bases = [f for f in scene.figures if not f.conform_target]
    if not bases:
        raise Skip("no figure in this file")
    inst = bases[0]
    key = generation(inst.path)
    name = os.path.splitext(os.path.basename(preset_rel))[0]
    gen_label = GENERATION_LABEL[key]
    label = f"{name} (from {gen_label})"
    morph_id = "Converted_" + _slug(f"{gen_label} {name}")
    preset_out = f"{PRESET_DIR}/{label}.duf"
    if os.path.exists(g9fit.out_path(out_root, preset_out)) and not overwrite:
        raise Skip("already converted")
    t0 = time.time()

    fig = dson.figure.load_figure(lib, inst.path, inst.node_id, inst.geometry_id)
    values = scene.morph_values.get(inst.id, {})
    shaped, dials, lost = character_shape(lib, dson, fig, values)
    grafts, worn = worn_items(lib, scene, inst)
    src_doc = lib.load(inst.path)
    weights = g9fit.source_weights(src_doc)
    posed_base, _angle, info = g9fit.repose(body, key, fig.bones, weights, np.asarray(fig.verts, dtype=np.float64))
    posed_char, _a, _i = g9fit.repose(body, key, fig.bones, weights, shaped)
    tv, bc, offset, gap, vert_poly = correspondence(body, key, posed_base, fig.polys)
    g9_new = converted_shape(body, tv, bc, offset, posed_char)
    deltas = g9_new - body.verts
    joints = joint_offsets(body, deltas)
    morph_rel, n_deltas, n_formulas = write_morph(out_root, morph_id, label, deltas, joints,
                                                  morph_group(key, name))

    textures, baked, eyes, eye_error = {}, False, (None, []), None
    g9fig = body.fig
    votes = surface_votes(g9fig.polys, g9fig.material_names, g9fig.poly_material, vert_poly,
                          fig.material_names, fig.poly_material)
    char_doc = lib.load(preset_rel)
    mats = [m for m in scene.materials if m.geometry_inst in (inst.geometry_inst, inst.geometry_id)]
    channels = {}
    for m in mats:
        for g in m.groups:
            channels[g] = m.channels
    uv_url = next((m.uv_set for m in mats if m.uv_set), None)
    if bake and any(c.get("image") for g, cs in channels.items() if not NOT_SKIN.search(g) for c in cs.values()):
        old_uvs = dson.figure.load_uvs(lib, fig, uv_url)
        g9_uvs = dson.figure.load_uvs(lib, g9fig)
        out_dir_rel = f"{TEXTURE_DIR}/{_slug(gen_label)}/{_slug(name)}"
        out_dir_real = g9fit.out_path(out_root, out_dir_rel)
        textures = bake_skin(bpy, lib, g9_new, g9fig.polys, g9_uvs, g9fig.material_names, g9fig.poly_material,
                             posed_char, fig.polys, old_uvs, fig.material_names, fig.poly_material, channels,
                             out_dir_real, out_dir_rel, _slug(name), resolution=resolution,
                             types=channel_types(char_doc))
        baked = True
        try:
            eyes = bake_eyes(bpy, lib, dson, posed_char, fig.polys, old_uvs, fig.material_names, fig.poly_material,
                             channels, out_dir_real, out_dir_rel, _slug(name))
        except Exception as e:                       # noqa: BLE001 - the character still gets Genesis 9's stock eyes
            eyes, eye_error = (None, []), f"{type(e).__name__}: {e}"
    thumb = lib.resolve(preset_rel)
    thumb = next((t for t in ((thumb[:-4] + ".png", thumb + ".png") if thumb else ()) if os.path.isfile(t)), None)
    _real, surfaces, anatomy = write_preset(lib, out_root, preset_out, morph_rel, morph_id, label, textures, thumb,
                                            src_doc=char_doc, votes=votes, eyes=eyes)
    return {
        "source": preset_rel, "preset": preset_out, "morph": morph_rel, "generation": gen_label,
        "dials": dials, "deltas": n_deltas, "joint_formulas": n_formulas,
        "match_gap_cm": {"mean": round(float(gap.mean()), 3), "p95": round(float(np.percentile(gap, 95)), 3)},
        "rest_pose_method": info.get("method"), "skin_baked": baked,
        "maps": sorted({k for t in textures.values() for k in t}), "resolution": resolution if baked else 0,
        "surfaces": {g: votes.get(g) for g in surfaces}, "anatomy": anatomy,
        "eyes_baked": bool(eyes[0]), "not_carried": not_carried(lost, grafts, worn),
        "warnings": [f"eyes not carried over ({eye_error}): Genesis 9's stock eyes"] if eye_error else [],
        "seconds": round(time.time() - t0, 1),
    }


def figure_generation(rel):
    """The figure generation a People/<figure>/ file is made for (8, 3 ...; "Genesis" alone 1), 0 elsewhere."""
    parts = rel.strip("/").split("/")
    if len(parts) < 2 or parts[0].lower() != "people":
        return 0
    m = re.match(r"genesis(?:\s+(\d+))?", parts[1], re.I)
    return (int(m.group(1)) if m.group(1) else 1) if m else 0


def newest_figures(rels):
    """Of one character saved for several figures (the same path under People/Genesis 3 Female/ and
    People/Genesis 8 Female/), the newest figure's file only. -> (kept, {dropped: the one kept instead})"""
    best = {}
    for rel in sorted(rels):
        parts = rel.strip("/").split("/")
        key = "/".join(parts[2:]).lower() if len(parts) > 2 and parts[0].lower() == "people" else rel.lower()
        if key not in best or figure_generation(rel) > figure_generation(best[key]):
            best[key] = rel
    kept = sorted(best.values())
    dropped = {}
    for rel in rels:
        if rel not in kept:
            parts = rel.strip("/").split("/")
            dropped[rel] = best["/".join(parts[2:]).lower()]
    return kept, dropped


def find_characters(lib, dson, within=None):
    """Older-generation character presets under People/ (not developer loads). Of a character saved for several
    figures every file is returned: see ``newest_figures``. ``within``: only these library-relative files
    (what an import just brought in) instead of everything under People/."""
    def wanted(rel_dir):
        low = rel_dir.lower()
        return not low.startswith("/people/genesis 9") and "developer kit" not in low

    out = []
    if within is not None:
        for rel in within:
            rel = "/" + rel.strip("/")
            if not rel.lower().startswith("/people/") or not rel.lower().endswith(".duf"):
                continue
            if not wanted(rel.rsplit("/", 1)[0]):
                continue
            for root in lib.roots:
                path = os.path.join(root, rel.lstrip("/"))
                if os.path.isfile(path):
                    if dson.scene.asset_type(path) == "character":
                        out.append(rel)
                    break
        return sorted(set(out))
    for root in lib.roots:
        people = os.path.join(root, "People")
        for d, _dirs, files in os.walk(people):
            rel_dir = "/" + os.path.relpath(d, root).replace(os.sep, "/")
            if not wanted(rel_dir):
                continue
            for n in files:
                if n.lower().endswith(".duf") and dson.scene.asset_type(os.path.join(d, n)) == "character":
                    out.append(f"{rel_dir}/{n}")
    return sorted(set(out))
