"""Bring Poser generation-4 items (Victoria 4, Michael 4, The Kids 4 and their relatives) onto Genesis 9.

Runs inside Blender's Python (``mathutils`` + ``numpy``); see ``run_poser.py``.

How it works
------------
Genesis 9 has no clone shape for the generation-4 figures, but Genesis (1) does:
``CloneVictoria4`` / ``CloneMichael4`` / ``CloneKids4`` push the Genesis mesh into those
figures' shapes, in the same T-pose. So the item takes two hops through real space:

1. Poser units -> centimetres. Each vertex is tied to the nearest point of Genesis in the
   generation-4 clone shape and carried along as that clone is removed. The item now fits
   plain Genesis. Genesis' skin weights are sampled at the same points.
2. The existing Genesis -> Genesis 9 path of ``g9fit``: re-pose from the T-pose into Genesis 9's
   rest pose (through the sampled weights), then bind to Genesis 9 in ``CloneGenesis`` shape,
   remove that clone and sample Genesis 9's skin weights.

The Poser rig (joint falloff zones, extra bones) is not carried over; the result is rigged to
Genesis 9. Props that Poser parents to a body part ("smart props": helmets, shoulder pads)
are moved rigidly with that body part instead of being deformed, and weighted to one bone.
"""
from __future__ import annotations

import os
import shutil
import time
from urllib.parse import quote

import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from ..poser import obj as poser_obj
from ..poser import reader as poser_reader
from . import g9fit
from .g9fit import Skip

POSER_UNIT_CM = 243.84                    # one Poser unit is 8 feet
G1_KEY = "/genesis"
G1_FIGURE = g9fit.BASE_FIGURES[G1_KEY]
G1_CLONE_DIR = "/data/DAZ 3D/Genesis/Base/Morphs/DAZ 3D/Base"
#: Figure family -> Genesis clone morph. Stephanie 4, Aiko 4 and The Girl 4 ship clones identical
#: to Victoria 4's; Hiro 4 and Freak 4 ones identical to Michael 4's.
FAMILIES = {
    "Victoria 4": "CloneVictoria4.dsf",
    "Michael 4": "CloneMichael4.dsf",
    "The Kids 4": "CloneKids4.dsf",
}
#: Genesis 9 bone for a generation-4 body part a prop is parented to.
G9_PART = {"hip": "pelvis", "pelvis": "pelvis", "abdomen": "spine1", "abdomen2": "spine2", "chest": "spine3",
           "neck": "neck1", "head": "head"}
G9_LIMB = {"Collar": "shoulder", "Shldr": "upperarm", "ForeArm": "forearm", "Hand": "hand",
           "Thigh": "thigh", "Shin": "shin", "Foot": "foot", "Toe": "toes"}
NOT_A_FIT_CM = 15.0        # median distance beyond which a figure is not clothing for these bodies
LOOSE_FIT_CM = 2.5         # mean distance beyond which the nearest-surface method gets rough
AUTHOR = "Layfigure Import (converted from Poser)"


# -- Genesis 1 ------------------------------------------------------------------------
def _tree(verts, tris):
    return BVHTree.FromPolygons([Vector(v) for v in verts], [tuple(int(i) for i in t) for t in tris])


class G1Body:
    """Genesis base mesh and weights, plus the generation-4 clone shapes."""

    def __init__(self, lib, dson):
        self.lib, self.dson = lib, dson
        if not lib.resolve(G1_FIGURE):
            raise FileNotFoundError(G1_FIGURE)
        fig = dson.figure.load_figure(lib, G1_FIGURE)
        self.fig = fig
        self.verts = np.asarray(fig.verts, dtype=np.float64)
        self.tris = np.asarray([(p[0], p[i], p[i + 1]) for p in fig.polys for i in range(1, len(p) - 1)],
                               dtype=np.int64)
        weights = g9fit.source_weights(lib.load(G1_FIGURE))
        self.bone_ids = sorted(weights)
        self.weights = np.zeros((len(self.verts), len(self.bone_ids)), dtype=np.float32)
        for j, bone in enumerate(self.bone_ids):
            idx, w = weights[bone]
            ok = idx < len(self.verts)
            self.weights[idx[ok], j] = w[ok]
        self.parent = {b.id: b.parent for b in fig.bones}
        self._clones = {}

    def families(self):
        return [f for f, name in FAMILIES.items() if self.lib.resolve(f"{G1_CLONE_DIR}/{name}")]

    def clone(self, family):
        hit = self._clones.get(family)
        if hit is None:
            real = self.lib.resolve(f"{G1_CLONE_DIR}/{FAMILIES[family]}")
            if not real:
                raise Skip(f"Genesis clone shape missing from the library: {FAMILIES[family]}")
            shape = self.verts.copy()
            for m in self.dson.library.read_dson(real).get("modifier_library", ()):
                d = np.asarray(m["morph"]["deltas"]["values"], dtype=np.float64)
                shape[d[:, 0].astype(np.int64)] += d[:, 1:4]
                break
            hit = self._clones[family] = (shape, _tree(shape, self.tris))
        return hit

    def part(self, bone, minimum=40):
        """Vertices carried mostly by ``bone`` (and, if those are few, by its descendants too)."""
        if bone not in self.bone_ids:
            return np.zeros(0, dtype=np.int64)
        strongest = self.weights.argmax(1)
        want = {bone}
        sel = np.nonzero(strongest == self.bone_ids.index(bone))[0]
        if len(sel) < minimum or bone.endswith("Hand"):
            for b in self.fig.bones:            # parents come first, so one pass collects all descendants
                if b.parent in want:
                    want.add(b.id)
            cols = [self.bone_ids.index(b) for b in want if b in self.bone_ids]
            sel = np.nonzero(np.isin(strongest, cols))[0]
        return sel


def gap_stats(tree, pts, limit=None):
    """Distance statistics from points to a body surface, and how many lie inside it."""
    pts = np.asarray(pts, dtype=np.float64)
    if limit and len(pts) > limit:
        pts = pts[:: max(1, len(pts) // limit)]
    d = np.zeros(len(pts))
    inside = 0
    for i, p in enumerate(pts):
        v = Vector(p)
        hit = tree.find_nearest(v)
        d[i] = hit[3]
        if (v - hit[0]).dot(hit[1]) < 0.0:
            inside += 1
    if not len(d):
        return {"mean": 0.0, "median": 0.0, "p95": 0.0, "inside": 0.0}
    return {"mean": round(float(d.mean()), 3), "median": round(float(np.median(d)), 3),
            "p95": round(float(np.percentile(d, 95)), 3), "inside": round(inside / len(d), 4)}


def detect_family(g1: G1Body, verts, limit=3000):
    """Which generation-4 body the item was modelled on: the clone it sits on best.

    Clothing lies just outside its own figure. On the wrong figure it is farther away or
    partly inside, so vertices inside the body count against a candidate.
    Returns ``(family, {family: {mean, median, p95, inside, score}})``.
    """
    scores = {}
    for family in g1.families():
        s = gap_stats(g1.clone(family)[1], verts, limit)
        s["score"] = round(s["mean"] * (1.0 + 2.0 * s["inside"]), 3)
        scores[family] = s
    if not scores:
        raise Skip("no generation-4 clone shapes for Genesis in the library "
                   f"({', '.join(FAMILIES.values())} from the Genesis Starter Essentials)")
    return min(scores, key=lambda f: scores[f]["score"]), scores


def hop1(g1: G1Body, family, verts, polys, smooth_iterations=12):
    """Carry an item from the generation-4 shape to plain Genesis.

    Returns ``(vertices, per-vertex Genesis bone weights (dense, columns = g1.bone_ids))``.
    """
    clone_shape, tree = g1.clone(family)
    P = np.asarray(verts, dtype=np.float64)
    n = len(P)
    loc = np.zeros((n, 3))
    tri_idx = np.zeros(n, dtype=np.int64)
    for i in range(n):
        hit = tree.find_nearest(Vector(P[i]))
        loc[i] = hit[0]
        tri_idx[i] = hit[2]
    tv = g1.tris[tri_idx]
    bc = g9fit._barycentric(loc, clone_shape[tv[:, 0]], clone_shape[tv[:, 1]], clone_shape[tv[:, 2]])
    offset = ((g1.verts - clone_shape)[tv] * bc[:, :, None]).sum(1)
    src, dst, deg = g9fit._edges(polys, n)
    offset = g9fit._smooth(offset, src, dst, deg, smooth_iterations)
    w = (g1.weights[tv] * bc[:, :, None].astype(np.float32)).sum(1).astype(np.float64)
    w = g9fit._smooth(w, src, dst, deg, max(2, smooth_iterations // 3))
    return P + offset, w


def _weight_dict(g1: G1Body, w, floor=1e-4):
    out = {}
    for j, bone in enumerate(g1.bone_ids):
        idx = np.nonzero(w[:, j] > floor)[0]
        if len(idx):
            out[bone] = (idx, w[idx, j])
    return out


def genesis_to_g9(body, g1: G1Body, verts, w, polys):
    """The existing Genesis -> Genesis 9 path for an item that has no DSON file of its own."""
    tree = body.clone(G1_KEY)[1]
    posed, angle, info = g9fit.repose(body, G1_KEY, [], _weight_dict(g1, w), verts)
    gap_raw = g9fit._mean_gap(tree, verts)
    reposed = False
    if angle >= g9fit.MIN_REPOSE_DEG and g9fit._mean_gap(tree, posed) < gap_raw:
        verts, reposed = posed, True
    new, weights, stats = g9fit.fit_vertices(body, G1_KEY, verts, polys)
    stats["reposed"] = reposed
    stats["rest_pose_method"] = info.get("method")
    return new, weights, stats


def similarity(A, B, scale_limits=(0.8, 1.25)):
    """Best rotation, uniform scale and translation taking points ``A`` to ``B`` (Umeyama).

    Returns ``(R, s, t)`` with ``B ~ s * A @ R.T + t``.
    """
    A, B = np.asarray(A, dtype=np.float64), np.asarray(B, dtype=np.float64)
    ca, cb = A.mean(0), B.mean(0)
    a, b = A - ca, B - cb
    u, sing, vt = np.linalg.svd(b.T @ a / len(A))
    d = np.sign(np.linalg.det(u @ vt))
    D = np.diag([1.0, 1.0, d])
    R = u @ D @ vt
    var = (a * a).sum() / len(A)
    s = float((sing * np.diag(D)).sum() / var) if var > 1e-12 else 1.0
    s = max(scale_limits[0], min(scale_limits[1], s))
    return R, s, cb - s * (ca @ R.T)


# -- Poser side -----------------------------------------------------------------------
def prop_transform(actor):
    """4x4 matrix (Poser units) of a prop's own translation / rotation / scale at frame 0.

    Rotations turn about the prop's origin; the channel listed first is applied to the
    geometry first (checked on hand-held props: only this order puts the grip in the hand).
    """
    from mathutils import Matrix
    t = actor.transform
    o = Vector(actor.origin or (0.0, 0.0, 0.0))
    rot = Matrix.Identity(4)
    for axis in actor.rotation_order:
        rot = Matrix.Rotation(np.radians(t.get("r" + axis.lower(), 0.0)), 4, axis) @ rot
    s = t.get("s", 1.0)
    scale = Matrix.Diagonal((s * t.get("sx", 1.0), s * t.get("sy", 1.0), s * t.get("sz", 1.0), 1.0))
    move = Matrix.Translation((t.get("tx", 0.0), t.get("ty", 0.0), t.get("tz", 0.0)))
    return np.asarray(move @ Matrix.Translation(o) @ rot @ scale @ Matrix.Translation(-o), dtype=np.float64)


def _clean(name):
    """A file-system and DSON-id friendly name."""
    out = "".join(c if c.isalnum() or c in " _-.()!" else "_" for c in name).strip(" .")
    return out or "item"


def placement(source_rel, geometry_rel):
    """``(vendor, product, item)`` for a Poser library file.

    The product is the folder the file sits in; the vendor is the folder its geometry is
    filed under in ``Runtime/Geometries`` (``Poser`` when there is none).
    """
    parts = source_rel.strip("/").split("/")
    item = _clean(os.path.splitext(parts[-1])[0])
    product = _clean(parts[-2]) if len(parts) >= 2 else "Poser"
    vendor = "Poser"
    g = (geometry_rel or "").strip("/").split("/")
    if len(g) >= 5 and g[0].lower() == "runtime" and g[1].lower() == "geometries":
        vendor = _clean(g[2])
    return vendor, product, item


# -- DSON documents -------------------------------------------------------------------
def _asset_info(rel, kind):
    return {"id": g9fit._url(rel), "type": kind, "contributor": {"author": AUTHOR, "email": "", "website": ""},
            "revision": "1.0", "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def source_doc(figure_rel, uv_rel, root_id, geo_id, label, mesh, verts, polys, poly_group, poly_material,
               node_type="figure", presentation="Follower/Wardrobe"):
    """A DSON figure document for a mesh that never had one: what ``build_figure_doc`` starts from.

    It holds the geometry (polygon groups from the OBJ ``g`` lines, material groups from
    ``usemtl``) and a root node, no bones and no skin.
    """
    geo = {
        "id": geo_id, "name": geo_id, "type": "polygon_mesh",
        "vertices": {"count": len(verts), "values": [[round(float(c), 5) for c in v] for v in verts]},
        "polygon_groups": {"count": len(mesh.groups), "values": list(mesh.groups)},
        "polygon_material_groups": {"count": len(mesh.materials), "values": list(mesh.materials)},
        "polylist": {"count": len(polys),
                     "values": [[g, m] + list(p) for p, g, m in zip(polys, poly_group, poly_material)]},
        "default_uv_set": g9fit._url(uv_rel, "default"),
    }
    root = {"id": root_id, "name": root_id, "type": node_type, "label": label, "rotation_order": "YXZ",
            "inherits_scale": True,
            "presentation": {"type": presentation, "label": "", "description": "", "icon_large": "",
                             "preferred_base": "/Genesis 9" if node_type == "figure" else ""}}
    return {"file_version": "0.6.0.0", "asset_info": _asset_info(figure_rel, node_type if node_type == "figure" else "prop"),
            "geometry_library": [geo], "node_library": [root], "modifier_library": []}


def uv_doc(uv_rel, vertex_count, values, overrides):
    return {"file_version": "0.6.0.0", "asset_info": _asset_info(uv_rel, "uv_set"),
            "uv_set_library": [{"id": "default", "name": "default", "label": "Default UVs",
                                "vertex_count": vertex_count,
                                "uvs": {"count": len(values), "values": values},
                                "polygon_vertex_indices": overrides}]}


_GLASSY = frozenset(("refract", "reflect", "fresnel", "sphere_map", "glossy"))


def material_channels(mat, roots, near=None):
    """DSON surface channels for a Poser material: diffuse colour and map, opacity, bump.

    Returns ``(channel dict to merge into a scene material, notes)``.
    """
    notes = []

    def image(slot):
        ref = mat.maps.get(slot)
        if not ref:
            return None
        rel = poser_reader.resolve_ref(ref, roots, near=near)
        if rel is None:
            notes.append(f"{mat.name}: {slot} map not found: {ref}")
        return g9fit._url(rel) if rel else None

    color = list(mat.color or mat.kd or (1.0, 1.0, 1.0))
    diffuse = {"id": "diffuse", "type": "color", "name": "Diffuse Color", "current_value": color}
    img = image("diffuse")
    if img:
        diffuse["image_file"] = img
    elif mat.procedural:
        notes.append(f"{mat.name}: procedural Poser shader replaced by a flat colour")
    out = {"diffuse": {"channel": diffuse, "group": "/Diffuse"}}

    opacity = 1.0 - mat.transparency
    if opacity < 0.05 and _GLASSY & {n.lower() for n in mat.nodes}:
        opacity = 0.3                     # glass in Poser: fully transparent but reflecting
    img = image("transparency")
    if opacity < 0.999 or img:
        ch = {"id": "transparency", "type": "float", "name": "Opacity Strength", "current_value": round(opacity, 4)}
        if img:
            ch["image_file"] = img
        out["transparency"] = {"channel": ch, "group": "/Opacity"}
        # Iray-era readers look for this name among the extra channels.
        twin = dict(ch, id="Cutout Opacity", name="Cutout Opacity")
        out["extra"] = [{"type": "studio_material_channels", "version": "4.0.0.0", "channels": [{"channel": twin}]}]
    img = image("bump")
    if img:
        strength = mat.bump_strength if mat.bump_strength is not None else 1.0
        out["bump"] = {"channel": {"id": "bump", "type": "float", "name": "Bump Strength",
                                   "current_value": round(float(strength), 5), "image_file": img}, "group": "/Bump"}
    return out, notes


def scene_materials(mesh, materials, roots, geo_id, uv_rel, owner=None, near=None):
    """Scene material entries for every ``usemtl`` group of ``mesh``."""
    by_name = {}
    for m in materials:
        if m.owner == owner or m.name not in by_name:
            by_name[m.name] = m
    out, notes = [], []
    for name in mesh.materials:
        entry = {"id": f"{name}-1", "geometry": "#" + quote(geo_id, safe=""), "groups": [name]}
        mat = by_name.get(name)
        if mat is None:
            notes.append(f"material '{name}' is not described in the Poser file; left plain")
            mat = poser_reader.Material(name=name, kd=(0.8, 0.8, 0.8))
        channels, more = material_channels(mat, roots, near)
        notes.extend(more)
        entry.update(channels)
        if uv_rel:
            entry["uv_set"] = g9fit._url(uv_rel, "default")
        out.append(entry)
    return out, notes


def preset_doc(preset_rel, figure_rel, root_id, geo_id, label, materials, kind="wearable", skinned=True):
    node = {"id": root_id, "url": g9fit._url(figure_rel, root_id), "name": root_id, "label": label,
            "geometries": [{"id": geo_id, "url": g9fit._url(figure_rel, geo_id), "name": geo_id,
                            "label": "shape", "type": "polygon_mesh"}],
            "preview": {"type": "figure" if skinned else "prop"}}
    scene = {"nodes": [node], "materials": materials}
    if kind == "wearable":
        node["conform_target"] = "name://@selection:"
        node["parent"] = "name://@selection:"
    if skinned:
        scene["modifiers"] = [{"id": "SkinBinding", "url": g9fit._url(figure_rel, "SkinBinding"),
                               "parent": "#" + quote(geo_id, safe="")}]
    return {"file_version": "0.6.0.0", "asset_info": _asset_info(preset_rel, kind), "scene": scene}


def material_preset_doc(preset_rel, materials, roots, near=None):
    """A ``preset_material`` document from the materials of a Poser material pose."""
    entries, notes = [], []
    for mat in materials:
        entry = {"id": f"{mat.name}-1", "groups": [mat.name]}
        channels, more = material_channels(mat, roots, near)
        notes.extend(more)
        entry.update(channels)
        entries.append(entry)
    return {"file_version": "0.6.0.0", "asset_info": _asset_info(preset_rel, "preset_material"),
            "scene": {"materials": entries}}, notes


def _thumbnail(source_real, preset_real):
    """Copy the picture Poser shows for a library file to where DSON readers expect it."""
    folder, name = os.path.split(source_real)
    stem = os.path.splitext(name)[0].lower()
    try:
        names = os.listdir(folder)
    except OSError:
        return False
    for ext in (".png", ".jpg"):
        hit = next((x for x in names if x.lower() == stem + ext), None)
        if hit:
            g9fit._copy(os.path.join(folder, hit), os.path.splitext(preset_real)[0] + ext)
            return True
    return False


# -- conversion -----------------------------------------------------------------------
class Context:
    """Everything shared between the items of one run."""

    def __init__(self, lib, dson, out_root):
        self.lib, self.dson, self.out_root = lib, dson, out_root
        self.body = g9fit.G9Body(lib, dson)
        self.g1 = G1Body(lib, dson)
        self.g9_tree = _tree(self.body.verts, self.body.tris)
        self._parts = {}

    def part_motion(self, family, bone):
        """How a Genesis body part travels from the generation-4 shape to Genesis 9.

        Returns ``(points in the generation-4 clone shape, the same points on Genesis 9,
        Genesis 9 bone carrying most of them)`` or ``None`` if Genesis has no such bone.
        """
        key = (family, bone)
        if key not in self._parts:
            sel = self.g1.part(bone)
            if len(sel) < 12:
                self._parts[key] = None
            else:
                sel = sel[:: max(1, len(sel) // 600)]
                A = self.g1.clone(family)[0][sel]
                B, w9, _ = genesis_to_g9(self.body, self.g1, self.g1.verts[sel], self.g1.weights[sel].astype(np.float64), [])
                g9 = G9_PART.get(bone) or (f"{bone[0]}_{G9_LIMB[bone[1:]]}" if bone[:1] in "lr" and bone[1:] in G9_LIMB else None)
                if g9 not in self.body.bone_ids:
                    g9 = self.body.bone_ids[int(w9.sum(0).argmax())]
                self._parts[key] = (A, B, g9)
        return self._parts[key]


def _load_mesh(ctx, pf, source_rel):
    refs = poser_reader.geometry_paths(pf, ctx.lib.roots)
    if not pf.geometry:
        if any(a.inline_geometry for a in pf.actors):
            raise Skip("geometry is embedded in the Poser file (geomCustom), which is not supported")
        raise Skip("no geometry reference in the Poser file")
    if len(set(pf.geometry)) > 1:
        raise Skip("several geometry files in one Poser file are not supported")
    if refs[0] is None:
        raise Skip(f"geometry file not in the library: {pf.geometry[0]}")
    mesh = poser_obj.read_obj(ctx.lib.resolve(refs[0]))
    if not mesh.vertices or not mesh.faces:
        raise Skip(f"no polygons in {refs[0]}")
    return refs[0], mesh


def _write_item(ctx, pf, source_rel, mesh, arrays, doc_builder, paths, kind, owner, report):
    """Write figure, UV set, preset and thumbnail. ``doc_builder()`` returns the figure document."""
    figure_rel, uv_rel, preset_rel, root_id, geo_id, label = paths
    polys, poly_group, poly_material, poly_uvs = arrays
    values, overrides = poser_obj.uv_set(mesh, polys, poly_uvs)
    g9fit._write_json(g9fit.out_path(ctx.out_root, uv_rel), uv_doc(uv_rel, len(mesh.vertices), values, overrides))
    g9fit._write_json(g9fit.out_path(ctx.out_root, figure_rel), doc_builder())
    source_real = ctx.lib.resolve(source_rel)
    materials, notes = scene_materials(mesh, pf.materials, ctx.lib.roots, geo_id, uv_rel, owner=owner, near=source_real)
    flat = [x for x in notes if x.endswith("replaced by a flat colour")]
    report["warnings"].extend(x for x in notes if x not in flat)
    if flat:
        report["warnings"].append(f"{len(flat)} surface(s) use procedural Poser shaders; replaced by flat colours (a guess)")
    preset_real = g9fit.out_path(ctx.out_root, preset_rel)
    g9fit._write_json(preset_real, preset_doc(preset_rel, figure_rel, root_id, geo_id, label, materials,
                                              kind="wearable" if kind != "prop" else "prop", skinned=kind != "prop"))
    _thumbnail(source_real, preset_real)
    report.update(preset=preset_rel, figure=figure_rel, uv_set=uv_rel,
                  textured=sum(1 for m in materials if "image_file" in m["diffuse"]["channel"]),
                  materials=len(materials))


def _paths(source_rel, geo_rel, kind):
    vendor, product, item = placement(source_rel, geo_rel)
    if kind == "prop":
        base = f"/data/{vendor}/{product}/{item}"
        figure_rel = f"{base}/{item}.dsf"
        preset_rel = f"/Props/{product}/{item}.duf"
    else:
        base = f"/data/{vendor}/{product}/{item}/Genesis 9"
        figure_rel = f"{base}/{item}_G9.dsf"
        preset_rel = f"/People/Genesis 9/Clothing/{product}/{item}.duf"
    return figure_rel, f"{base}/UV Sets/Poser/Base/default.dsf", preset_rel, item, item + "_Shape", item


def target_paths(source_rel, pf, roots):
    """Preset path(s) a Poser file could be converted to (one per possible kind)."""
    refs = poser_reader.geometry_paths(pf, roots)
    geo = refs[0] if refs else None
    return [_paths(source_rel, geo, k)[2] for k in ("wearable", "prop")]


def convert_file(ctx: Context, source_rel, overwrite=False, pf=None):
    """Convert one ``.cr2`` or ``.pp2``. Returns a report dict; raises ``Skip`` when not applicable."""
    lib = ctx.lib
    real = lib.resolve(source_rel)
    if real is None:
        raise Skip("not in the library")
    pf = pf or poser_reader.parse(real)
    if not overwrite:
        for rel in target_paths(source_rel, pf, lib.roots):
            if os.path.exists(g9fit.out_path(ctx.out_root, rel)):
                raise Skip("already converted")
    geo_rel, mesh = _load_mesh(ctx, pf, source_rel)
    P = np.asarray(mesh.vertices, dtype=np.float64) * POSER_UNIT_CM
    arrays = poser_obj.polygons(mesh)
    polys = arrays[0]
    report = {"source": source_rel, "geometry": geo_rel, "vertices": len(P), "polygons": len(polys),
              "warnings": list(pf.warnings) + list(mesh.warnings)}
    if any(t is None for t in arrays[3]):
        report["warnings"].append("some polygons have no UVs")

    prop = next((a for a in pf.actors if a.kind == "prop" and a.geometry), None) if pf.kind == "pp2" else None
    if pf.kind == "pp2":
        if prop is None:
            raise Skip("no prop with geometry in the Poser file")
        M = prop_transform(prop)
        M[:3, 3] *= POSER_UNIT_CM
        P = P @ M[:3, :3].T + M[:3, 3]
        if prop.morphs:
            report["warnings"].append(f"{len(prop.morphs)} morph target(s) not carried over")
        return _convert_prop(ctx, pf, prop, source_rel, geo_rel, mesh, arrays, P, report)
    return _convert_conforming(ctx, pf, source_rel, geo_rel, mesh, arrays, P, report)


def _convert_conforming(ctx, pf, source_rel, geo_rel, mesh, arrays, P, report):
    body, g1 = ctx.body, ctx.g1
    polys = arrays[0]
    family, scores = detect_family(g1, P)
    best = scores[family]
    if best["median"] > NOT_A_FIT_CM:
        raise Skip(f"does not sit on a generation-4 figure (nearest: {family}, median {best['median']} cm away)")
    before = gap_stats(g1.clone(family)[1], P)
    P1, w1 = hop1(g1, family, P, polys)
    new, weights, stats = genesis_to_g9(body, g1, P1, w1, polys)
    after = gap_stats(ctx.g9_tree, new)
    paths = _paths(source_rel, geo_rel, "wearable")
    figure_rel, uv_rel, _preset, root_id, geo_id, label = paths
    report.update(kind="conforming", family=family,
                  family_scores={f: s["score"] for f, s in scores.items()},
                  gap_before_cm={"mean": before["mean"], "p95": before["p95"]},
                  gap_after_cm={"mean": after["mean"], "p95": after["p95"]},
                  inside_before=before["inside"], inside_after=after["inside"],
                  bones_used=stats["bones_used"], reposed=stats["reposed"],
                  rest_pose_method=stats["rest_pose_method"])
    if before["mean"] > LOOSE_FIT_CM:
        report["fit"] = "loose"
        report["warnings"].append(
            f"sits {before['mean']} cm off the body on average (loose or rigid piece): it is bound to the "
            "nearest skin, so hard parts can bend and hanging parts follow the limbs")
    morphs = {m.name for m in pf.morphs}
    if morphs:
        report["warnings"].append(f"{len(morphs)} morph target(s) not carried over")
    known = {b.id for b in g1.fig.bones} | set(g1.bone_ids) | {"BODY"}
    own = [a.name for a in pf.bones if a.name not in known]
    if own:
        report["warnings"].append("bones of its own dropped: " + ", ".join(own[:8]))

    def build():
        src = source_doc(figure_rel, uv_rel, root_id, geo_id, label, mesh, new, polys,
                         arrays[1], arrays[2])
        return g9fit.build_figure_doc(body, src, root_id, geo_id, new, weights, figure_rel)

    _write_item(ctx, pf, source_rel, mesh, arrays, build, paths, "wearable", None, report)
    return report


def _convert_prop(ctx, pf, prop, source_rel, geo_rel, mesh, arrays, P, report):
    body, g1 = ctx.body, ctx.g1
    polys = arrays[0]
    parent = prop.smart_parent
    kind, motion, family = "prop", None, None
    if parent and parent not in ("UNIVERSE", "BODY"):
        if parent in g1.bone_ids:
            # The figure the prop was made for: the one whose body part it sits closest to,
            # without being inside it.
            family, scores = detect_family(g1, P)
            motion = ctx.part_motion(family, parent)
            report["family_scores"] = {f: s["score"] for f, s in scores.items()}
        if motion is None:
            report["warnings"].append(f"parented to '{parent}', which Genesis has no match for; written as a free prop")
    if motion is not None:
        A, B, bone = motion
        R, s, t = similarity(A, B)
        before = gap_stats(g1.clone(family)[1], P)
        new = s * (P @ R.T) + t
        after = gap_stats(ctx.g9_tree, new)
        kind = "rigid"
        weights = np.zeros((len(P), len(body.bone_ids)), dtype=np.float32)
        weights[:, body.bone_ids.index(bone)] = 1.0
        report.update(kind="rigid", family=family, parent=parent, bone=bone, scale=round(s, 4),
                      gap_before_cm={"mean": before["mean"], "p95": before["p95"]},
                      gap_after_cm={"mean": after["mean"], "p95": after["p95"]},
                      inside_before=before["inside"], inside_after=after["inside"], bones_used=1)
        paths = _paths(source_rel, geo_rel, "wearable")
        figure_rel, uv_rel, _preset, root_id, geo_id, label = paths

        def build():
            src = source_doc(figure_rel, uv_rel, root_id, geo_id, label, mesh, new, polys, arrays[1], arrays[2],
                             presentation="Follower/Accessory")
            return g9fit.build_figure_doc(body, src, root_id, geo_id, new, weights, figure_rel)
    else:
        report.update(kind="prop")
        paths = _paths(source_rel, geo_rel, "prop")
        figure_rel, uv_rel, _preset, root_id, geo_id, label = paths

        def build():
            return source_doc(figure_rel, uv_rel, root_id, geo_id, label, mesh, P, polys, arrays[1], arrays[2],
                              node_type="node", presentation="Prop")
    _write_item(ctx, pf, source_rel, mesh, arrays, build, paths, kind, prop.name, report)
    return report


def convert_material_pose(ctx: Context, source_rel, items, overwrite=False, pf=None):
    """Turn a ``.pz2`` material pose into a material preset beside the item it belongs to.

    ``items``: ``[(source rel of a figure/prop file, its material names, its preset rel)]``.
    The pose goes with the item that has all of its surfaces; among several, the one whose
    library folder has the same name wins.
    """
    real = ctx.lib.resolve(source_rel)
    pf = pf or poser_reader.parse(real)
    mats, seen = [], set()
    for m in pf.materials:
        if m.name != "Preview" and m.name not in seen:
            seen.add(m.name)
            mats.append(m)
    if not mats:
        raise Skip("not a material pose")
    folder = source_rel.strip("/").split("/")[-2].lower() if source_rel.count("/") >= 2 else ""
    best, best_key = None, None
    for item_rel, names, preset_rel in items:
        hit = len(seen & set(names))
        if not hit:
            continue
        same = item_rel.strip("/").split("/")[-2].lower() == folder
        key = (hit == len(seen), hit, same)
        if best_key is None or key > best_key:
            best, best_key = (item_rel, preset_rel), key
    if best is None:
        raise Skip("no converted item has the surfaces this material pose names")
    name = _clean(os.path.splitext(os.path.basename(source_rel))[0])
    preset_rel = best[1].rsplit("/", 1)[0] + f"/Materials/{name}.duf"
    preset_real = g9fit.out_path(ctx.out_root, preset_rel)
    if os.path.exists(preset_real) and not overwrite:
        raise Skip("already converted")
    doc, notes = material_preset_doc(preset_rel, mats, ctx.lib.roots, near=real)
    g9fit._write_json(preset_real, doc)
    _thumbnail(real, preset_real)
    return {"source": source_rel, "preset": preset_rel, "for": best[0], "surfaces": len(mats),
            "warnings": sorted(set(notes))}


# -- driver ---------------------------------------------------------------------------
def run(lib, dson, out_root, items=(), overwrite=False, log=print):
    """Convert Poser files (all that are found when ``items`` is empty). Returns the report."""
    result = {"converted": [], "materials": [], "skipped": [], "failed": [], "files": {}}

    def collect(rel):
        new = g9fit.take_written(out_root)
        if new:
            result["files"].setdefault(rel, []).extend(new)
    figures, poses = poser_reader.find_poser_files(lib.roots)
    if items:                         # named files are converted whether or not they have a DSON twin
        items = ["/" + i.strip("/") for i in items]
        figures = [i for i in items if i.lower().endswith(poser_reader.FIGURE_EXT)]
        poses = [i for i in items if i.lower().endswith(poser_reader.POSE_EXT)]
    if not figures and not poses:
        return result
    try:
        ctx = Context(lib, dson, out_root)
    except FileNotFoundError as e:
        result["failed"].append({"source": "*", "error": f"base figure not in the library: {e}"})
        return result

    known = []          # (source, material names, preset) of every figure/prop that has a preset now

    def fail(rel, e):
        import traceback
        result["failed"].append({"source": rel, "error": f"{type(e).__name__}: {e}",
                                 "trace": traceback.format_exc(limit=4)})
        log("POSER FAIL", rel, "-", e)

    for rel in figures:
        t = time.time()
        pf = None
        try:
            real = lib.resolve(rel)
            if real is None:
                raise Skip("not in the library")
            pf = poser_reader.parse(real)
            rep = convert_file(ctx, rel, overwrite=overwrite, pf=pf)
            rep["seconds"] = round(time.time() - t, 1)
            result["converted"].append(rep)
            known.append((rel, [m.name for m in pf.materials], rep["preset"]))
            log("POSER ok  ", rel, rep["seconds"], "s")
        except Skip as e:
            result["skipped"].append({"source": rel, "reason": str(e)})
            log("POSER skip", rel, "-", e)
            if pf is not None and str(e) == "already converted":
                for target in target_paths(rel, pf, lib.roots):
                    if os.path.exists(g9fit.out_path(out_root, target)):
                        known.append((rel, [m.name for m in pf.materials], target))
        except Exception as e:  # keep the batch going; the report carries the failure
            fail(rel, e)
        collect(rel)
    for rel in poses:
        try:
            rep = convert_material_pose(ctx, rel, known, overwrite=overwrite)
            result["materials"].append(rep)
            log("POSER ok  ", rel)
        except Skip as e:
            result["skipped"].append({"source": rel, "reason": str(e)})
        except Exception as e:
            fail(rel, e)
        collect(rel)
    return result
