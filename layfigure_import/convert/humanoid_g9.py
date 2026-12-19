"""Turn a generated humanoid model (one character, clothes and all, as a single textured mesh) into
Genesis 9 content: its garments and its hair as wearables rigged to Genesis 9, its face and its build
as Genesis 9 morphs, its face painted on Genesis 9's head map, and a character preset of all that.

Runs inside Blender (``mathutils``, the mesh importers and decimation, Eevee for two head pictures,
Cycles for the face map); see ``run_humanoid.py``. The model comes with no skeleton and no parts, so
everything is found:

1. **Fit.** The Genesis 9 body is posed inside the model joint by joint, from the hips outward: each
   joint tries a spread of starting rotations and keeps the one that lands its part of the body best
   on the model (nearest surface that faces the same way), with a preference for the smaller turn.
2. **Bind.** A lighter copy of the model (seams welded, decimated, UVs kept) takes Genesis 9's skin
   weights. They are trusted only where the model clearly is that part of the body - close to it and
   facing the same way - and spread from there along the model's own surface. Generated meshes fuse
   whatever touches, so what a hand rests on is cut loose from the arm: surface beside a forearm or
   hand with much more behind it than an arm has, and whatever the un-pose then still stretches
   between an arm and the rest (found by binding, un-posing and looking).
3. **Un-pose.** Each vertex has the blend of the fitted bone transforms undone, which leaves the
   model in Genesis 9's rest pose.
4. **Split.** The colour of the face is read from the texture and grown over the surface while it
   holds: that is skin. Head = what follows the head bones plus the skin of the neck; hands = the
   skin from the hands up to the cuff; the rest is clothing. The clothing is told apart into top,
   bottom and shoes where a crevice or a change of colour separates them.
5. **Head.** Both heads are pictured from the front and the same facial points are found on each
   (``face_landmarks.py``, an optional dependency). The points straighten the model's head onto
   Genesis 9's and carry Genesis 9's face to the model's: the head morph. With it on, the head is
   sorted by its shape (``head_layers``): what lies on Genesis 9's head is skin, and is baked onto
   Genesis 9's head map; what stands off it is hair or headwear, or, at the neck, clothing.
6. **Build.** Genesis 9's base body is broader than most generated characters. Each piece is written
   in a shape that clears the base body, and a body morph brings Genesis 9 under the clothes as the
   model wears them; under that morph's id each piece has a morph of its own back to the model's fit.

Best with one character per model in a T-pose (arms away from the body). In an A-pose the hands hang
against the clothes and holes are left where they were cut apart; bulky armour hides the body the fit
looks for. The hands and the face of the model are not kept as geometry: Genesis 9 has its own.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
import time
from types import SimpleNamespace

import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

from .. import models
from . import character_g9, g9fit, poser_g9

HEIGHT_CM = 170.0                      # Genesis 9's height: the model is scaled to it
FIT_JOINTS = ["hip", "spine1", "spine3", "spine4", "neck1", "head"] + [
    f"{side}_{part}" for side in "lr" for part in ("shoulder", "upperarm", "forearm", "hand", "thigh", "shin", "foot")]
# The collar bone turns little: an arm is raised at the shoulder joint. Given more, the fit lets it take a
# share of a T-pose's lift (it fits as well), and the un-pose then swings everything that rides on it - the
# top of the shoulder, a jacket's pads - down by as much: square shoulders come out sloping from the neck.
TURN_LIMIT = {"upperarm": 150, "forearm": 150, "thigh": 130, "shin": 150, "hand": 70, "foot": 60, "shoulder": 10}
REACH_CM, TURN_PRICE = 14.0, 0.015     # how far a match may be; cm of gap one degree of turning has to buy
SEED_GAP_CM, FILL_ROUNDS = 5.0, 160
PICTURE, SPAN_M = 1024, 0.36           # head pictures: pixels, metres across


class Skip(Exception):
    """The model cannot be converted; the message says why."""


# -- small helpers ---------------------------------------------------------------------
def _normals(P, tris):
    n = np.zeros_like(P)
    fn = np.cross(P[tris[:, 1]] - P[tris[:, 0]], P[tris[:, 2]] - P[tris[:, 0]])
    for k in range(3):
        np.add.at(n, tris[:, k], fn)
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)


def _rot3(axis, degrees):
    return np.asarray(Matrix.Rotation(math.radians(degrees), 3, Vector(axis)))


def _angle(R):
    return math.degrees(math.acos(max(-1.0, min(1.0, (np.trace(R) - 1) / 2))))


def _under(parent, bone, top):
    while bone:
        if bone == top:
            return True
        bone = parent.get(bone)
    return False


def _blend(P, W, mats):
    """Linear blend skinning of ``P`` by weights ``W`` over 4x4 matrices ``mats`` (one per column)."""
    M = (W @ mats.reshape(len(mats), 16)).reshape(len(P), 4, 4)
    return np.einsum("nij,nj->ni", M[:, :3, :3], P) + M[:, :3, 3], M


def _thickness(tree, P, N, rows, reach=80.0):
    """How far it is through the solid behind each of the points ``rows`` (cm, ``reach`` if open)."""
    out = np.full(len(rows), reach)
    for k, i in enumerate(rows):
        hit = tree.ray_cast(Vector(P[i] - 0.05 * N[i]), Vector(-N[i]), reach)
        if hit[0] is not None:
            out[k] = hit[3]
    return out


def _stretch(V, rest, tris):
    """Per triangle, how many times longer its most stretched edge is in ``rest`` than in ``V`` (edges
    that end up under 1 cm do not count)."""
    ratio = np.zeros(len(tris))
    for i, j in ((0, 1), (1, 2), (2, 0)):
        was = np.linalg.norm(V[tris[:, i]] - V[tris[:, j]], axis=1)
        now = np.linalg.norm(rest[tris[:, i]] - rest[tris[:, j]], axis=1)
        ratio = np.maximum(ratio, np.where(now > 1.0, now / np.maximum(was, 0.05), 0))
    return ratio


# -- loading ---------------------------------------------------------------------------
def load_model(bpy, path):
    """A ``.glb`` / ``.gltf`` / ``.obj`` as one triangle mesh in DSON's axes (Y up, +Z front).

    Returns ``{"verts", "faces", "corner_uvs" (3 UVs per face), "image" (its colour map or None)}``.
    """
    import bmesh
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    ext = os.path.splitext(path)[1].lower()
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path)
    else:
        raise Skip(f"not a .glb, .gltf or .obj file: {os.path.basename(path)}")
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise Skip("no mesh in the file")
    V, F, UV, off, image = [], [], [], 0, None
    for o in meshes:
        bm = bmesh.new()
        bm.from_mesh(o.data)
        bmesh.ops.triangulate(bm, faces=bm.faces)
        tmp = bpy.data.meshes.new("triangles")
        bm.to_mesh(tmp)
        bm.free()
        co = np.zeros(len(tmp.vertices) * 3)
        tmp.vertices.foreach_get("co", co)
        M = np.array(o.matrix_world)
        co = co.reshape(-1, 3) @ M[:3, :3].T + M[:3, 3]
        fv = np.zeros(len(tmp.polygons) * 3, np.int64)
        tmp.polygons.foreach_get("vertices", fv)
        uv = np.zeros(len(tmp.loops) * 2)
        if tmp.uv_layers:
            tmp.uv_layers[0].data.foreach_get("uv", uv)
        V.append(co)
        F.append(fv.reshape(-1, 3) + off)
        UV.append(uv.reshape(-1, 3, 2))
        off += len(co)
        for m in o.data.materials:
            if image is None and m and m.node_tree:
                bsdf = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
                links = bsdf.inputs["Base Color"].links if bsdf else ()
                if links and links[0].from_node.type == "TEX_IMAGE":
                    image = links[0].from_node.image
        bpy.data.meshes.remove(tmp)
    V = np.concatenate(V)
    P = np.stack([V[:, 0], V[:, 2], -V[:, 1]], 1)            # Blender (Z up, -Y front) -> DSON
    size = P.max(0) - P.min(0)
    if size[2] > size[1] * 1.3:                              # lying on its back: the file had Z up
        P = np.stack([P[:, 0], P[:, 2], -P[:, 1]], 1)
    P, F, UV = welded(P, np.concatenate(F), np.concatenate(UV))
    return {"verts": P, "faces": F, "corner_uvs": UV, "image": image}


def welded(P, F, corner_uvs):
    """Vertices at the same place made one. A textured export repeats every vertex on a seam of its UV
    map, once per side: left apart, the two sides are thinned and skinned separately and the seam opens
    into a crack. The UVs stay per face corner, so the seam stays in the map."""
    step = max(float((P.max(0) - P.min(0)).max()), 1e-9) * 1e-6
    _keys, first, back = np.unique(np.round(P / step).astype(np.int64), axis=0, return_index=True,
                                   return_inverse=True)
    F = back.reshape(-1)[F]
    whole = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])
    return P[first], F[whole], corner_uvs[whole]


def standing(P):
    """The model scaled to Genesis 9's height, feet on the floor, centred over the origin. -> (points, scale)"""
    lo, hi = P.min(0), P.max(0)
    if hi[1] - lo[1] <= 0:
        raise Skip("the model has no height")
    s = HEIGHT_CM / (hi[1] - lo[1])
    return (P - [(lo[0] + hi[0]) / 2, lo[1], (lo[2] + hi[2]) / 2]) * s, s


def decimated(bpy, T, F, corner_uvs, faces):
    """A lighter copy for binding (UVs kept). -> (vertices, triangles, corner UVs)"""
    if len(F) <= faces:
        return T.copy(), F.copy(), corner_uvs.copy()
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    me = bpy.data.meshes.new("light")
    me.from_pydata(T.tolist(), [], F.tolist())
    me.uv_layers.new(name="UV").data.foreach_set("uv", corner_uvs.astype(np.float32).ravel())
    ob = bpy.data.objects.new("light", me)
    bpy.context.scene.collection.objects.link(ob)
    bpy.context.view_layer.objects.active = ob
    ob.select_set(True)
    mod = ob.modifiers.new("decimate", "DECIMATE")
    mod.ratio = faces / len(F)
    bpy.ops.object.modifier_apply(modifier="decimate")
    me = ob.data
    V = np.zeros(len(me.vertices) * 3)
    me.vertices.foreach_get("co", V)
    tri = np.array([list(p.vertices) for p in me.polygons if len(p.vertices) == 3], dtype=np.int64)
    uv = np.zeros(len(me.loops) * 2)
    me.uv_layers[0].data.foreach_get("uv", uv)
    keep = np.array([len(p.vertices) == 3 for p in me.polygons])
    starts = np.array([p.loop_start for p in me.polygons])[keep]
    uv = uv.reshape(-1, 2)[starts[:, None] + np.arange(3)]
    out = V.reshape(-1, 3).copy(), tri, uv
    bpy.data.objects.remove(ob)
    return out


# -- 1. fit ----------------------------------------------------------------------------
def fit_pose(body, T, F):
    """World matrix per Genesis 9 bone that poses the rest body inside the model. -> (matrices, report)"""
    G = body.verts
    GN = _normals(G, body.tris)
    tree = BVHTree.FromPolygons([Vector(v) for v in T], F.tolist())
    bones = {b.id: b for b in body.fig.bones}
    owner = {}
    for b in body.fig.bones:                                 # parents first
        owner[b.id] = b.id if b.id in FIT_JOINTS else owner.get(b.parent)
    strong = body.weights.argmax(1)
    carried = np.array([owner.get(body.bone_ids[i]) for i in strong], dtype=object)
    rng = np.random.default_rng(0)
    sample = {}
    for j in FIT_JOINTS:
        v = np.nonzero(carried == j)[0]
        sample[j] = v if len(v) <= 300 else rng.choice(v, 300, replace=False)

    def match(pts, nrm):
        near = pts.copy()
        ok = np.zeros(len(pts), bool)
        dist = np.full(len(pts), REACH_CM)
        for i in range(len(pts)):
            hit = tree.find_nearest(Vector(pts[i]), REACH_CM)
            if hit[0] is None:
                continue
            near[i], dist[i] = hit[0], hit[3]
            ok[i] = hit[1].dot(Vector(nrm[i])) > 0.25
        dist[~ok] = REACH_CM
        return near, ok, dist

    def cost(dist):
        return float(np.sort(dist)[: int(len(dist) * 0.85)].mean())

    def icp(pts, nrm, pivot, R, limit, rounds=8, translate=False):
        t = np.zeros(3)
        for _ in range(rounds):
            cur = (pts - pivot) @ R.T + pivot + t
            near, ok, _d = match(cur, nrm @ R.T)
            if ok.sum() < 12:
                break
            a, b = cur[ok], near[ok]
            ca, cb = (a.mean(0), b.mean(0)) if translate else (pivot + t, pivot + t)
            U, _s, Vt = np.linalg.svd((a - ca).T @ (b - cb))
            D = np.diag([1, 1, np.sign(np.linalg.det(Vt.T @ U.T))])
            step = Vt.T @ D @ U.T
            if _angle(step @ R) > limit:
                break
            R = step @ R
            if translate:
                t = cb - (ca - pivot - t) @ step.T - pivot
        cur = (pts - pivot) @ R.T + pivot + t
        return R, t, cost(match(cur, nrm @ R.T)[2])

    axes = [(1, 0, 0), (0, 1, 0), (0, 0, 1)]
    world, report = {}, {}
    for j in FIT_JOINTS:
        b = bones[j]
        par = b.parent
        while par and par not in world:
            par = bones[par].parent
        M = world.get(par, np.eye(4))
        idx = sample[j]
        pts = G[idx] @ M[:3, :3].T + M[:3, 3]
        nrm = GN[idx] @ M[:3, :3].T
        pivot = np.asarray(b.center) @ M[:3, :3].T + M[:3, 3]
        part = j.split("_")[-1]
        limit, translate = TURN_LIMIT.get(part, 50), False
        if j == "hip":                                       # the whole trunk, whichever way it faces
            trunk = np.concatenate([sample[k] for k in ("hip", "spine1", "spine3", "spine4", "head")])
            pts, nrm = G[trunk], GN[trunk]
            starts, limit, translate = [_rot3((0, 1, 0), g) for g in range(-150, 181, 30)], 181, True
        else:
            wide = part in ("upperarm", "forearm", "thigh", "shin")
            most = min(40, limit)
            angles = (-120, -90, -60, -30, 30, 60, 90, 120) if wide else (-most, -most / 2, most / 2, most)
            starts = [np.eye(3)] + [_rot3(a, g) for a in axes for g in angles]
        best = None
        for R0 in starts:
            R, t, c = icp(pts, nrm, pivot, R0, limit, translate=translate)
            score = c + (0 if j == "hip" else TURN_PRICE * _angle(R))
            if best is None or score < best[3]:
                best = (R, t, c, score)
        R, t, c, _score = best
        A = np.eye(4)
        A[:3, :3] = R
        A[:3, 3] = pivot + t - pivot @ R.T
        world[j] = A @ M
        report[j] = {"gap_cm": round(c, 2), "turned_deg": round(_angle(R))}
    full = {}
    for b in body.fig.bones:
        full[b.id] = world[b.id] if b.id in world else full.get(b.parent, np.eye(4))
    return full, report


# -- 2. bind ---------------------------------------------------------------------------
def bind(body, world, V, tris, corner_uvs):
    """Genesis 9 skin weights for the model as delivered. Returns
    ``(weights over body.bone_ids, triangles, corner UVs, stats)``; the triangles are fewer than
    given where the bridges between an arm and what it hangs against were cut."""
    G = body.verts
    n = len(V)
    used = np.nonzero(body.weights.sum(0) > 0)[0]
    names = [body.bone_ids[i] for i in used]
    BW = body.weights[:, used]
    mats = np.stack([world[b] for b in names])
    posed, _m = _blend(G, BW / np.maximum(BW.sum(1, keepdims=True), 1e-9), mats)
    tree = body_tree = BVHTree.FromPolygons([Vector(v) for v in posed], body.tris.tolist())
    tri = np.zeros(n, np.int64)
    near = np.zeros((n, 3))
    gap = np.zeros(n)
    for i in range(n):
        hit = tree.find_nearest(Vector(V[i]))
        near[i], tri[i], gap[i] = hit[0], hit[2], hit[3]
    tv = body.tris[tri]
    bc = g9fit._barycentric(near, posed[tv[:, 0]], posed[tv[:, 1]], posed[tv[:, 2]]).astype(np.float32)

    def nearest_weights(rows):
        return (BW[tv[rows]] * bc[rows, :, None]).sum(1)

    W = np.zeros((n, len(used)), np.float32)
    for a in range(0, n, 20000):
        W[a:a + 20000] = nearest_weights(slice(a, a + 20000))
    VN = _normals(V, tris)
    PN = _normals(posed, body.tris)
    bn = (PN[tv] * bc[:, :, None]).sum(1)
    bn /= np.maximum(np.linalg.norm(bn, axis=1, keepdims=True), 1e-9)
    seed = (gap < SEED_GAP_CM) & ((VN * bn).sum(1) > 0.5)

    # surface beside a forearm or hand that is not trusted to be that arm: barred from it, bridges cut
    parent = {b.id: b.parent for b in body.fig.bones}
    dominant = W.argmax(1)
    barred = np.zeros((n, len(used)), bool)
    drop = np.zeros(len(tris), bool)
    own_tree = BVHTree.FromPolygons([Vector(v) for v in V], tris.tolist())
    body_dominant = BW.argmax(1)
    thin = 0
    for side in "lr":
        cols = np.array([_under(parent, b, side + "_forearm") for b in names])
        region = cols[dominant]
        # an arm is thin. Cloth the hand hangs against is as near, but has the trunk behind it: what is
        # much thicker than the arm there is not the arm, however near and whichever way it faces
        rows = np.nonzero(region)[0]
        of_body = np.nonzero(cols[body_dominant])[0]
        depth = np.full(len(G), 1e9)
        depth[of_body] = _thickness(body_tree, posed, PN, of_body)
        at = tv[rows, bc[rows].argmax(1)]
        beside = np.zeros(n, bool)
        beside[rows[_thickness(own_tree, V, VN, rows) > 2.0 * depth[at] + 3.0]] = True
        thin += int((beside & seed).sum())
        seed &= ~beside
        arm = region & seed
        barred[np.ix_(beside, cols)] = True
        drop |= arm[tris].any(1) & beside[tris].any(1)
    nearest, all_tris, all_uvs, smeared = W, tris, corner_uvs, 0
    for attempt in range(3):
        tris, corner_uvs = all_tris[~drop], all_uvs[~drop]
        W = nearest.copy()

        src, dst, deg = g9fit._edges(tris.tolist(), n)
        order = np.argsort(src, kind="stable")
        d_sorted = dst[order]
        starts = np.minimum(np.searchsorted(src[order], np.arange(n)), max(len(d_sorted) - 1, 0))
        has = deg > 0
        free = ~seed & has
        W[free] = 0
        known = seed.astype(np.float32)
        for it in range(FILL_ROUNDS):                            # harmonic fill from the trusted vertices
            acc = np.add.reduceat(W[d_sorted], starts, axis=0)
            cnt = np.add.reduceat(known[d_sorted], starts)
            acc[~has] = 0
            cnt[~has] = 0
            upd = free & (cnt > 0)
            W[upd] = acc[upd] / (cnt[upd, None] if it < 60 else deg[upd, None])
            W[barred] = 0
            if it < 60:
                known[upd] = 1.0
            else:
                known[:] = 1.0

        # pieces the fill never reached: one barred from an arm copies the nearest other surface (the coat it
        # was part of), any other takes the nearest part of the body
        was_barred = barred.any(1)
        unreached = W.sum(1) < 1e-6
        good = np.nonzero(~unreached & ~was_barred)[0]
        kd = KDTree(max(len(good), 1))
        for k, g_ in enumerate(good):
            kd.insert(Vector(V[g_]), k)
        kd.balance()

        def refill(rows):
            for a in np.nonzero(rows)[0]:
                near_body = nearest_weights(np.array([a]))[0]
                w = W[good[kd.find(Vector(V[a]))[1]]].copy() if was_barred[a] and len(good) else near_body.copy()
                w[barred[a]] = 0
                if w.sum() < 1e-6:                               # nothing else is near: the body's weights after all
                    w = near_body.copy()
                    w[barred[a]] = 0
                W[a] = w if w.sum() >= 1e-6 else near_body

        refill(unreached)
        W[barred] = 0
        W = g9fit._smooth(W.astype(np.float64), src, dst, deg, 4).astype(np.float32)
        W[barred] = 0
        cut = np.partition(W, -g9fit.MAX_INFLUENCES, axis=1)[:, -g9fit.MAX_INFLUENCES][:, None]
        W[W < cut] = 0
        W[W < 0.005] = 0
        refill(W.sum(1) < 1e-6)
        W /= np.maximum(W.sum(1, keepdims=True), 1e-9)
        full = np.zeros((n, len(body.bone_ids)), np.float32)
        full[:, used] = W
        if attempt == 2:
            break
        # what the un-pose stretches between an arm and what does not move with it was joined to the arm
        # by mistake (a cloak the hand rests on): bar it from the arm, cut it loose, and bind again
        ratio = _stretch(V, unpose(body, world, V, full), tris)
        again = False
        for side in "lr":
            cols = np.array([_under(parent, b, side + "_forearm") for b in names])
            arm = cols[dominant] & seed
            smear = (ratio > 2.0) & (W[:, cols].sum(1)[tris].max(1) > 0.05)
            beside = np.zeros(n, bool)
            beside[tris[smear]] = True
            beside &= ~arm
            if smear.sum() < 30 or not beside.any():
                continue
            barred[np.ix_(beside, cols)] = True
            drop |= arm[all_tris].any(1) & beside[all_tris].any(1)
            smeared += int(smear.sum())
            again = True
        if not again:
            break
    # what is still stretched between an arm and the rest after that is cut out: a hole, not a web
    ratio = _stretch(V, unpose(body, world, V, full), tris)
    arms = np.array([_under(parent, b, "l_forearm") or _under(parent, b, "r_forearm") for b in names])
    web = (ratio > 3.0) & (W[:, arms].sum(1)[tris].max(1) > 0.05)
    tris, corner_uvs = tris[~web], corner_uvs[~web]
    stats = {"trusted_percent": round(100.0 * float(seed.mean()), 1), "bridges_cut": int(drop.sum()),
             "too_thick_for_an_arm": thin, "stretched_from_an_arm": smeared, "webs_cut": int(web.sum()),
             "gap_cm": {"mean": round(float(gap.mean()), 2), "p95": round(float(np.percentile(gap, 95)), 2)},
             "bones_used": int((W.sum(0) > 0).sum())}
    return full, tris, corner_uvs, stats


def unpose(body, world, V, W):
    """The model in Genesis 9's rest pose: the blend of the fitted bone transforms undone per vertex."""
    mats = np.stack([world[b] for b in body.bone_ids])
    M = (W @ mats.reshape(len(mats), 16)).reshape(len(V), 4, 4)
    inv = np.linalg.inv(M)
    return np.einsum("nij,nj->ni", inv[:, :3, :3], V) + inv[:, :3, 3]


# -- 4. split --------------------------------------------------------------------------
def vertex_colors(image, tris, corner_uvs, n):
    """The texture's colour at every vertex (None without a texture)."""
    if image is None or image.size[0] < 2:
        return None
    w, h = image.size[0], image.size[1]
    px = np.empty(w * h * image.channels, np.float32)
    image.pixels.foreach_get(px)
    px = px.reshape(h, w, image.channels)[:, :, :3]
    uv = np.zeros((n, 2))
    uv[tris.ravel()[::-1]] = corner_uvs.reshape(-1, 2)[::-1]
    return px[np.clip((uv[:, 1] % 1.0 * h).astype(int), 0, h - 1), np.clip((uv[:, 0] % 1.0 * w).astype(int), 0, w - 1)]


def split_parts(body, R, W, tris, colors):
    """Which part every vertex belongs to: 0 clothing, 1 head, 2 hands; and the face among the head.

    ``R``: the model in rest pose. Returns ``(part per vertex, part per face, face mask, hair mask, skin test
    per vertex (None without a texture), notes)``. The hair mask is only used when there is no head morph:
    with one, ``head_layers`` sorts the head out by its shape.
    """
    n = len(R)
    parent = {b.id: b.parent for b in body.fig.bones}
    ids = body.bone_ids

    def weight(tops):
        return W[:, [i for i, b in enumerate(ids) if any(_under(parent, b, t) for t in tops)]].sum(1)

    w_head = weight(["head"])
    w_neck = weight(["neck1"]) - w_head
    notes = []
    skin_head = np.zeros(n, bool)
    skinlike = None
    hands = np.zeros(n, bool)
    src, dst, _deg = g9fit._edges(tris.tolist(), n)

    def flood(seed, allowed):
        lab = seed & allowed
        while True:
            new = lab.copy()
            new[dst[lab[src] & allowed[dst]]] = True
            if new.sum() == lab.sum():
                return lab
            lab = new

    def grow(mask, rings):
        for _ in range(rings):
            more = mask.copy()
            more[dst[mask[src]]] = True
            mask = more
        return mask

    if colors is None:
        notes.append("no texture: skin cannot be told from cloth, so the hands stay with the clothing and "
                     "everything on the head counts as hair")
    else:
        N = _normals(R, tris)
        hc = np.asarray(next(b for b in body.fig.bones if b.id == "head").center)
        face = ((w_head > 0.8) & (N[:, 2] > 0.6) & (R[:, 1] > hc[1] + 2) & (R[:, 1] < hc[1] + 11)
                & (np.abs(R[:, 0]) < 5))
        if face.sum() < 20:
            notes.append("no face found at the front of the head: head and hands were not told apart from clothing")
        else:
            c0 = np.median(colors[face], axis=0)

            def chroma(c):
                return c[..., :2] / np.maximum(c.sum(-1, keepdims=True), 1e-4)

            lum = colors.sum(1) / max(float(c0.sum()), 1e-4)
            skinlike = ((np.linalg.norm(chroma(colors) - chroma(c0), axis=1) < 0.045) & (lum > 0.35) & (lum < 2.2)
                        & (colors[:, 0] > colors[:, 2]))
            around = (skinlike & ((w_head + w_neck) > 0.3)) | (skinlike & (R[:, 1] > hc[1] - 12) & (np.abs(R[:, 0]) < 12))
            skin_head = flood(face & skinlike, around)
            # the hands by their own tone, held more tightly: leather at the wrist is nearly skin
            palm = (weight(["l_hand", "r_hand"]) > 0.8) & skinlike
            if palm.sum() >= 20:
                c1 = np.median(colors[palm], axis=0)
                shade = colors.sum(1) / max(float(c1.sum()), 1e-4)
                handlike = ((np.linalg.norm(chroma(colors) - chroma(c1), axis=1) < 0.03) & (shade > 0.6)
                            & (shade < 1.6))
                hands = flood(palm & handlike, handlike & (weight(["l_forearm", "r_forearm"]) > 0.5))
    head = (w_head > 0.5) | skin_head
    # hair: what is on the head and not skin, in pieces of some size (eyes, brows and lips are small islands
    # in the skin). The line between the two is then drawn by colour: lit hair and shaded skin fool the test
    hair = np.zeros(n, bool)
    if skin_head.any():
        other = head & ~skin_head
        label = _components(src, dst, other)
        sizes = np.bincount(label[other], minlength=1)
        big = np.nonzero(sizes >= max(150, 0.03 * other.sum()))[0]
        beside = grow(~head, 1)
        for k in big:                                        # joined to the clothing all along: a hood, not hair
            piece = label == k
            if (piece & beside).sum() > 40:
                head[piece] = False
            else:
                hair |= piece
        if hair.sum() < 0.12 * head.sum():                   # scraps on a bare head
            hair[:] = False
        if hair.any():
            c_skin, c_hair = np.median(colors[skin_head], axis=0), np.median(colors[hair], axis=0)
            like_hair = np.linalg.norm(colors - c_hair, axis=1) < np.linalg.norm(colors - c_skin, axis=1)
            for _ in range(12):
                edge_hair = hair & ~like_hair & grow(head & ~hair, 1)
                edge_skin = head & ~hair & like_hair & grow(hair, 1)
                if not edge_hair.any() and not edge_skin.any():
                    break
                hair[edge_hair], hair[edge_skin] = False, True
    else:
        hair = head.copy()
    part = np.where(head, 1, np.where(hands, 2, 0))
    face_part = np.array([np.bincount(part[t], minlength=3).argmax() for t in tris])
    # scraps of the hands that are not skin (nails, the dark between fingers) are not clothing
    if hands.any():
        w_hand = weight(["l_hand", "r_hand"])
        cloth = face_part == 0
        fl = _face_components(tris[cloth], n)
        sizes = np.bincount(fl)
        scrap = (sizes[fl] < 400) & (w_hand[tris[cloth]].mean(1) > 0.5)
        face_part[np.nonzero(cloth)[0][scrap]] = 2
    # what the head morph may shape the face onto: the skin, with its small islands (eyes, brows, lips)
    # closed - not goggles or a hood's edge on the forehead
    face_mask = head & (skin_head | ~grow(~grow(skin_head, 3), 3)) if skin_head.any() else head & ~hair
    return part, face_part, face_mask, hair, (skinlike if skin_head.any() else None), notes


GARMENTS = ("Top", "Bottom", "Shoes")


def garments(body, V, W, tris, colors, crease=60.0, reach=4.0, colour=0.1, check=True):
    """Which garment each clothing triangle belongs to: 0 top, 1 bottom, 2 shoes. -> (kinds, notes)

    The surface is one piece, so garments are told apart by what separates them on it: a crevice (a hem
    standing over what is under it, a shoe meeting a trouser leg) or a jump in colour. Three places are
    sure - the chest and arms are top, the thighs bottom, the feet shoes - and every other triangle goes
    to the one it reaches most easily, where crossing such a line is hard. Two garments are only kept
    apart if the border found between them runs along such lines for most of its length: a coat down to
    the shins has no line where the trousers would start, and stays whole.
    ``V``: the model as delivered (its folds are true there).
    """
    import heapq
    nf = len(tris)
    edge = np.sort(np.stack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]], 1).reshape(-1, 2), axis=1)
    key = edge[:, 0] * len(V) + edge[:, 1]
    order = np.argsort(key, kind="stable")
    k, f = key[order], np.repeat(np.arange(nf), 3)[order]
    same = k[1:] == k[:-1]
    fa, fb = f[:-1][same], f[1:][same]
    fn = np.cross(V[tris[:, 1]] - V[tris[:, 0]], V[tris[:, 2]] - V[tris[:, 0]])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    fc = V[tris].mean(1)
    # a crevice: something else of the surface stands close over the triangle, to one side of its normal.
    # (Between single triangles nothing folds sharply on a generated mesh: a hem is a rounded step.)
    tree = BVHTree.FromPolygons([Vector(v) for v in V], tris.tolist())
    side = np.cross(fn, [0.0, 1.0, 0.0])
    side /= np.maximum(np.linalg.norm(side, axis=1, keepdims=True), 1e-9)
    up = np.cross(side, fn)
    tilt = math.radians(crease)
    crevice = np.zeros(nf, bool)
    for turn in range(6):
        t = math.radians(60 * turn)
        ray = fn * math.cos(tilt) + (side * math.cos(t) + up * math.sin(t)) * math.sin(tilt)
        for i in np.nonzero(~crevice)[0]:
            if tree.ray_cast(Vector(fc[i] + 0.05 * fn[i]), Vector(ray[i]), reach)[0] is not None:
                crevice[i] = True
    line = crevice[fa] | crevice[fb]
    if colors is not None:
        col = colors[tris].mean(1)
        line |= np.linalg.norm(col[fa] - col[fb], axis=1) > colour
    step = np.linalg.norm(fc[fa] - fc[fb], axis=1) * np.where(line, 1e5, 1.0)

    parent = {b.id: b.parent for b in body.fig.bones}

    def share(tops):
        cols = [i for i, b in enumerate(body.bone_ids) if any(_under(parent, b, t) for t in tops)]
        return W[:, cols].sum(1)[tris].mean(1)

    foot, shin, thigh = share(["l_foot", "r_foot"]), share(["l_shin", "r_shin"]), share(["l_thigh", "r_thigh"])
    chest = share(["spine2"])
    sure = np.full(nf, -1)
    sure[chest > 0.9] = 0
    sure[thigh - shin > 0.9] = 1
    sure[foot > 0.9] = 2
    if not ((sure == 0).any() and ((sure == 1).any() or (sure == 2).any())):
        return np.zeros(nf, np.int64), []

    start = np.zeros(nf + 1, np.int64)                       # neighbours of each triangle, in rows
    np.add.at(start, np.concatenate([fa, fb]) + 1, 1)
    start = np.cumsum(start)
    by = np.argsort(np.concatenate([fa, fb]), kind="stable")
    to, far = np.concatenate([fb, fa])[by].tolist(), np.concatenate([step, step])[by].tolist()
    start = start.tolist()
    uphill = np.where(foot < 0.2, 20.0, 1.0).tolist()        # a shoe does not climb a leg through a gap in the line
    kind = sure.copy()
    dist = np.where(sure >= 0, 0.0, np.inf).tolist()
    heap = [(0.0, int(i), int(sure[i])) for i in np.nonzero(sure >= 0)[0]]
    heapq.heapify(heap)
    while heap:
        d, i, q = heapq.heappop(heap)
        if d > dist[i]:
            continue
        kind[i] = q
        for e in range(start[i], start[i + 1]):
            j = to[e]
            nd = d + far[e] * (uphill[j] if q == 2 else 1.0)
            if nd < dist[j]:
                dist[j] = nd
                heapq.heappush(heap, (nd, j, q))
    lost = kind < 0                                          # scraps joined to nothing: by the bones they follow
    kind[lost] = np.where(foot[lost] > 0.5, 2, np.where(thigh[lost] > 0.6, 1, 0))

    notes = []
    for a_, b_ in ((1, 2), (0, 1), (0, 2)):                  # a border that follows no line is no border
        cross = ((kind[fa] == a_) & (kind[fb] == b_)) | ((kind[fa] == b_) & (kind[fb] == a_))
        if check and cross.sum() >= 20 and line[cross].mean() < 0.6:
            notes.append(f"no clear line between {GARMENTS[a_].lower()} and {GARMENTS[b_].lower()} "
                         f"({100 * line[cross].mean():.0f} % of the border on a fold or colour edge): kept as one piece")
            kind[kind == b_] = a_
    for q in (1, 2):
        if 0 < (kind == q).sum() < 300:
            kind[kind == q] = 0
    return kind, notes


def _tidy(tris, labels, n, rounds=4):
    """Triangle labels with ragged borders evened out: a triangle that two of its three neighbours label
    otherwise takes their label (a jagged line between a collar and the neck, cut along the triangles)."""
    nf = len(tris)
    edge = np.sort(np.stack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]], 1).reshape(-1, 2), axis=1)
    key = edge[:, 0] * n + edge[:, 1]
    order = np.argsort(key, kind="stable")
    k, f = key[order], np.repeat(np.arange(nf), 3)[order]
    same = np.nonzero(k[1:] == k[:-1])[0]
    fa, fb = f[same], f[same + 1]
    nb = -np.ones((nf, 3), np.int64)
    fill = np.zeros(nf, np.int64)
    for x, y in ((fa, fb), (fb, fa)):
        for i, j in zip(x.tolist(), y.tolist()):
            if fill[i] < 3:
                nb[i, fill[i]] = j
                fill[i] += 1
    labels = labels.copy()
    for _ in range(rounds):
        lab = np.where(nb >= 0, labels[np.maximum(nb, 0)], -1)
        new = labels.copy()
        for a_, b_ in ((0, 1), (0, 2), (1, 2)):
            agree = (lab[:, a_] == lab[:, b_]) & (lab[:, a_] >= 0) & (lab[:, a_] != labels)
            new[agree] = lab[agree, a_]
        if (new == labels).all():
            break
        labels = new
    return labels


def _components(src, dst, mask):
    """A label per vertex: connected pieces of ``mask`` over the edges (0 outside it)."""
    label = np.where(mask, np.arange(1, len(mask) + 1), 0)
    keep = mask[src] & mask[dst]
    s_, d_ = src[keep], dst[keep]
    while True:
        new = label.copy()
        np.maximum.at(new, s_, label[d_])
        if (new == label).all():
            return label
        label = new


def _face_components(tris, n):
    """A label per triangle: pieces joined through shared vertices."""
    src, dst, _deg = g9fit._edges(tris.tolist(), n)
    used = np.zeros(n, bool)
    used[tris.ravel()] = True
    label = _components(src, dst, used)
    return np.unique(label[tris[:, 0]], return_inverse=True)[1]


# -- 5. head morph ---------------------------------------------------------------------
def landmark_tools():
    """(python with MediaPipe, model file) for ``face_landmarks.py``, or (None, why not)."""
    here = os.path.dirname(os.path.abspath(__file__))
    repo = os.path.dirname(os.path.dirname(here))
    python = os.environ.get("LAYFIGURE_IMPORT_LANDMARK_PYTHON") or os.path.join(repo, ".venv", "bin", "python")
    model = os.environ.get("LAYFIGURE_IMPORT_FACE_MODEL") or os.path.expanduser(
        "~/.cache/layfigure_import/face_landmarker.task")
    if not os.path.isfile(python):
        return None, f"no Python with MediaPipe at {python} (see requirements.txt)"
    if not os.path.isfile(model):
        return None, f"the face landmark model is not at {model} (see requirements.txt)"
    return python, model


def _head_picture(bpy, path, P, faces, centre, image=None, corner_uvs=None):
    """A front view of a head, lit, for the landmark detector."""
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    sc = bpy.context.scene
    me = bpy.data.meshes.new("head")
    me.from_pydata((P[:, [0, 2, 1]] * [0.01, -0.01, 0.01]).tolist(), [], faces)
    mat = bpy.data.materials.new("head")
    mat.use_nodes = True
    bsdf = next(k for k in mat.node_tree.nodes if k.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Roughness"].default_value = 0.7
    if image is not None and corner_uvs is not None:
        me.uv_layers.new(name="UV").data.foreach_set("uv", corner_uvs.astype(np.float32).ravel())
        tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
        tex.image = image
        mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    else:
        bsdf.inputs["Base Color"].default_value = (0.78, 0.57, 0.47, 1)
    me.materials.append(mat)
    for p in me.polygons:
        p.use_smooth = True
    sc.collection.objects.link(bpy.data.objects.new("head", me))
    cam = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    sc.collection.objects.link(cam)
    sc.camera = cam
    cam.data.type = "ORTHO"
    cam.data.ortho_scale = SPAN_M
    cam.location = (centre[0] * 0.01, -5, centre[1] * 0.01)
    cam.rotation_euler = (math.radians(90), 0, 0)
    for energy, rx, rz in ((2.5, 60, 25), (1.5, 70, -35)):
        sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
        sun.data.energy = energy
        sun.rotation_euler = (math.radians(rx), 0, math.radians(rz))
        sc.collection.objects.link(sun)
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x = sc.render.resolution_y = PICTURE
    sc.render.resolution_percentage = 100
    if sc.world is None:
        sc.world = bpy.data.worlds.new("world")
    sc.world.color = (0.35, 0.35, 0.38)
    sc.render.filepath = path
    bpy.ops.render.render(write_still=True)


def head_morph(bpy, body, world, T, F, corner_uvs, image, Vp, head, face_mask):
    """Genesis 9 vertex deltas that give its head the model's face. -> (deltas, straightening, head, report)

    ``head``: the model's head at full resolution, straightened (``verts, faces, corner_uvs``; ``light``:
    the vertex of the lighter copy each vertex stands for, -1 for none; ``points``: the facial points on it).

    The straightening is the 4x4 turn and shift that brings the model's head, as the un-pose left it, onto
    Genesis 9's (the fit turns the head by its whole surface, hair included, and is off by some degrees):
    what stays on the head - the hair - needs it too.

    ``T, F, corner_uvs``: the model at full resolution, as delivered and scaled; ``Vp``: the lighter
    copy as delivered; ``head`` / ``face_mask``: its head and face vertices.
    Raises ``Skip`` when the face cannot be found on either head.
    """
    python, model = landmark_tools()
    if python is None:
        raise Skip(model)
    if face_mask.sum() < 50:
        raise Skip("no face was found on the model's head")
    G = body.verts
    parent = {b.id: b.parent for b in body.fig.bones}
    ids = body.bone_ids

    def weight(top):
        return body.weights[:, [i for i, b in enumerate(ids) if _under(parent, b, top)]].sum(1)

    # the head at full resolution (the lighter copy has too little of a face), in rest pose by the head bone alone
    hv = np.nonzero(head)[0]
    kd = KDTree(len(hv))
    for k, v in enumerate(hv):
        kd.insert(Vector(Vp[v]), k)
    kd.balance()
    near = (T[:, 1] > Vp[hv, 1].min() - 1) & (np.abs(T[:, 0] - Vp[hv, 0].mean()) < 25)
    is_head = np.zeros(len(T), bool)
    is_face = np.zeros(len(T), bool)
    light = -np.ones(len(T), np.int64)                       # the lighter copy's vertex each one stands for
    for v in np.nonzero(near)[0]:
        _co, k, dist = kd.find(Vector(T[v]))
        if dist < 0.8:
            is_head[v], is_face[v], light[v] = True, face_mask[hv[k]], hv[k]
    inv = np.linalg.inv(world["head"])
    H = T @ inv[:3, :3].T + inv[:3, 3]
    hmask = is_head[F].all(1)
    hf = F[hmask]
    tri_face = is_face[hf].all(1)
    if tri_face.sum() < 100:
        raise Skip("too little of a face on the model's head")
    tree = BVHTree.FromPolygons([Vector(v) for v in H], hf.tolist())

    m_head = weight("head")
    g_src, g_dst, g_deg = g9fit._edges([list(p) for p in body.fig.polys], len(G))
    mask = np.clip(m_head + 0.6 * (weight("neck2") - m_head) + 0.25 * (weight("neck1") - weight("neck2")), 0, 1)
    mask = g9fit._smooth(mask[:, None], g_src, g_dst, g_deg, 12)[:, 0]      # fades out down the neck
    sel = np.nonzero(mask > 0.02)[0]

    # the same facial points on both heads
    gh = np.nonzero(m_head > 0.9)[0]
    top = G[:, 1] > G[gh, 1].min() - 15
    g_faces = [list(p) for p in body.fig.polys if all(top[v] for v in p)]
    g_tree = BVHTree.FromPolygons([Vector(v) for v in G], body.tris.tolist())
    tf = np.unique(hf[tri_face])
    c_g = (0.0, float(G[gh, 1].mean()) - 1.0)
    c_t = (float(np.median(H[tf, 0])), float(np.median(H[tf, 1])))
    with tempfile.TemporaryDirectory(prefix="heads-") as tmp:
        pic_g, pic_t, out = os.path.join(tmp, "genesis9.png"), os.path.join(tmp, "model.png"), os.path.join(tmp, "l.json")
        _head_picture(bpy, pic_g, G, g_faces, c_g)
        _head_picture(bpy, pic_t, H, hf.tolist(), c_t, image, corner_uvs[hmask] if image is not None else None)
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "face_landmarks.py")
        run = subprocess.run([python, script, model, out, pic_g, pic_t], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True)
        if run.returncode != 0 or not os.path.isfile(out):
            raise Skip("the face landmark detector failed: " + (run.stderr.strip().splitlines() or ["?"])[-1][:200])
        with open(out, encoding="utf-8") as fh:
            found = json.load(fh)
    if not found.get(pic_g) or not found.get(pic_t):
        raise Skip("no face found in the picture of " + ("the model's head" if found.get(pic_g) else "Genesis 9's head"))

    def lift(points, centre, tr, front):
        out_ = []
        for u, v in points:
            x = centre[0] + (u - 0.5) * SPAN_M * 100
            y = centre[1] + (0.5 - v) * SPAN_M * 100
            hit = tr.ray_cast(Vector((x, y, 80.0)), Vector((0, 0, -1)), 160.0)
            out_.append(None if hit[0] is None or hit[0].z < front - 9.0 else np.asarray(hit[0]))
        return out_

    Lg = lift(found[pic_g], c_g, g_tree, float(G[gh, 2].max()))
    Lt = lift(found[pic_t], c_t, tree, float(H[tf, 2].max()))
    pairs = [k for k in range(min(len(Lg), len(Lt))) if Lg[k] is not None and Lt[k] is not None]
    if len(pairs) < 60:
        raise Skip(f"only {len(pairs)} facial points landed on both heads")
    A_ = np.array([Lg[k] for k in pairs])
    B_ = np.array([Lt[k] for k in pairs])
    keep = np.ones(len(pairs), bool)
    for _ in range(3):                                       # without the points that landed on hair or an ear
        a, q = A_[keep], B_[keep]
        ca, cq = a.mean(0), q.mean(0)
        U, _s, Vt = np.linalg.svd((q - cq).T @ (a - ca))
        D = np.diag([1, 1, np.sign(np.linalg.det(Vt.T @ U.T))])
        Rm = Vt.T @ D @ U.T
        tm = ca - cq @ Rm.T
        res = np.linalg.norm(B_ @ Rm.T + tm - A_, axis=1)
        keep = res < max(2.5 * float(np.median(res[keep])), 1.0)
    H = H @ Rm.T + tm                                        # the model's head, straightened onto Genesis 9's
    tree = BVHTree.FromPolygons([Vector(v) for v in H], hf.tolist())
    ctrl, disp = A_[keep], (B_ @ Rm.T + tm)[keep] - A_[keep]
    # the face: what lies among the facial points. Only that shapes Genesis 9's face (not a hood's edge or
    # goggles above the brow, nor the back of the head)
    spots = KDTree(len(ctrl))
    for k_, p_ in enumerate(ctrl + disp):
        spots.insert(Vector(p_), k_)
    spots.balance()
    among = np.zeros(len(H), bool)
    for v in np.unique(hf):
        among[v] = spots.find(Vector(H[v]))[2] < 2.0
    target = tri_face & among[hf].all(1)

    # the points carry the face: their displacements blended by nearness, fading to their mean away from the face
    dist = np.linalg.norm(G[sel][:, None] - ctrl[None], axis=2)
    w = np.exp(-(dist / 1.3) ** 2) + 1e-12
    local = (w @ disp) / w.sum(1, keepdims=True)
    fade = np.exp(-(dist.min(1) / 5.0) ** 2)[:, None]
    P = G.copy()
    P[sel] = G[sel] + (local * fade + disp.mean(0) * (1 - fade)) * mask[sel, None]
    base = P.copy()

    def match(P_, limit):
        GN = _normals(P_, body.tris)
        d = np.zeros((len(G), 3))
        ok = np.zeros(len(G), bool)
        for i in sel:
            hit = tree.find_nearest(Vector(P_[i]), limit)
            if hit[0] is not None and target[hit[2]] and hit[1].dot(Vector(GN[i])) > 0.4:
                d[i] = np.asarray(hit[0]) - P_[i]
                ok[i] = True
        return d, ok

    def spread(u, known, passes):
        val = g9fit._smooth(u * known[:, None], g_src, g_dst, g_deg, passes)
        wgt = g9fit._smooth(known.astype(np.float64)[:, None], g_src, g_dst, g_deg, passes)
        return val / np.maximum(wgt, 0.35)

    # the finer shape: a pull onto the face, smoothed over Genesis 9's own mesh, never far from where the points put it
    for passes, limit in [(16, 1.2), (12, 1.2), (10, 1.0), (8, 1.0), (6, 0.8), (5, 0.8), (4, 0.6), (4, 0.6)]:
        d, ok = match(P, limit)
        P = P + spread(d, ok, passes) * mask[:, None] * 0.7
        off = P - base
        P = base + off * np.minimum(1.0, 1.0 / np.maximum(np.linalg.norm(off, axis=1, keepdims=True), 1e-9))
    d, ok = match(P, 2.0)
    delta = P - G
    size = np.linalg.norm(delta, axis=1)
    straighten = np.eye(4)
    straighten[:3, :3], straighten[:3, 3] = Rm, tm
    head_mesh = SimpleNamespace(verts=H, faces=hf, corner_uvs=corner_uvs[hmask], light=light, points=ctrl + disp)
    return delta, straighten, head_mesh, {"landmarks": int(keep.sum()), "head_turned_deg": round(_angle(Rm), 1),
                   "landmark_gap_cm": round(float(res[keep].mean()), 2),
                   "moved_cm": {"mean": round(float(size[sel].mean()), 2), "max": round(float(size.max()), 2)},
                   "face_gap_cm": round(float(np.linalg.norm(d[ok], axis=1).mean()), 3) if ok.any() else None}


FACE_OFF_CM, SKIN_OFF_CM, NECK_OFF_CM, FACE_CM = 0.8, 1.2, 3.0, 1.0   # head_layers: see there


def _grow(src, dst, mask, rings):
    for _ in range(rings):
        more = mask.copy()
        more[dst[mask[src]]] = True
        mask = more
    return mask


def head_layers(R, tris, part, skinlike, colors, tree, w_head, points):
    """The head sorted out by its shape, once Genesis 9 has the model's head (``tree``: Genesis 9 with
    the head morph on; ``R``: the model in rest pose, its head straightened onto Genesis 9's; ``w_head``:
    each vertex's weight on the head and what hangs from it; ``points``: the facial points on the model).

    Skin - dropped, and what gets painted - is what lies on Genesis 9's head: within ``FACE_CM`` of the
    facial points, anything less than ``FACE_OFF_CM`` off it or inside it (brows, a beard, the eyes, the
    lips); elsewhere what is skin-coloured and less than ``SKIN_OFF_CM`` off it or inside it (a bare scalp
    the morph does not shape, the ears) or, on the neck, ``NECK_OFF_CM`` (nothing shapes Genesis 9's neck
    to the model's, which is often thicker) - unless its colour is nearer the hair's than the skin's
    (brown hair, lit, passes a test for skin colour), or it is a small island away from the face.
    The rest stands off the head - or would, but Genesis 9's skull is wider there: it is lifted clear of
    the head when the piece is written, not dropped. What of it the head carries is hair or headwear
    (hair, goggles, a hat, the top of a hood, and the top of a high collar where it touches the hair);
    below that, at the neck, what joins the clothing is part of it (a collar, a hood's opening). Pieces of under 150 vertices that join nothing are scraps, dropped.
    Colour alone tells none of this: leather is skin-coloured, hoods and collars carry painted shadows,
    hair touches the collar. Returns the part per vertex: 0 clothing, 1 skin, 2 hands, 3 hair.
    """
    n = len(R)
    zone = part == 1
    s = np.full(n, 99.0)
    for i in np.nonzero(zone)[0]:
        hit = tree.find_nearest(Vector(R[i]), 8.0)
        if hit[0] is not None:
            s[i] = float((R[i] - np.asarray(hit[0])) @ np.asarray(hit[1]))
    face = np.zeros(n, bool)
    if len(points):
        kd = KDTree(len(points))
        for k, p_ in enumerate(points):
            kd.insert(Vector(p_), k)
        kd.balance()
        for i in np.nonzero(zone)[0]:
            face[i] = kd.find(Vector(R[i]))[2] < FACE_CM
    skin_coloured = skinlike if skinlike is not None else np.zeros(n, bool)
    by_colour = zone & ~face & skin_coloured & (s < np.where(w_head >= 0.5, SKIN_OFF_CM, NECK_OFF_CM))
    if colors is not None and by_colour.any():
        standing = zone & ~face & (s >= SKIN_OFF_CM) & (w_head >= 0.5)       # surely hair or headwear
        if standing.sum() >= 50:
            c_hair = np.median(colors[standing], axis=0)
            c_skin = np.median(colors[zone & face & skin_coloured], axis=0) if (zone & face & skin_coloured).any() \
                else np.median(colors[by_colour], axis=0)
            by_colour &= np.linalg.norm(colors - c_skin, axis=1) < np.linalg.norm(colors - c_hair, axis=1)
    on = (zone & face & (s < FACE_OFF_CM)) | by_colour
    src, dst, _deg = g9fit._edges(tris.tolist(), n)
    label = _components(src, dst, on)                        # light strands at a hairline pass for skin:
    for k in np.unique(label[on]):                           # islands of it away from the face are hair
        piece = label == k
        if piece.sum() < 200 and not (piece & face).any():
            on[piece] = False
    off = zone & ~on
    out = part.copy()
    out[on] = 1
    beside_cloth = _grow(src, dst, part == 0, 1)
    upper = off & (w_head >= 0.5)
    for group, joined in ((upper, 3), (off & ~upper, 0)):
        label = _components(src, dst, group)
        for k in np.unique(label[group]):
            piece = label == k
            touches = (piece & beside_cloth).sum() > 20
            if joined == 0 and touches:
                out[piece] = 0                               # a collar, a hood's opening
            elif piece.sum() >= 150:
                out[piece] = 3
            else:
                out[piece] = 0 if touches else 1             # scraps
    return out


def _clear_of(P, edges, tree, side, clearance, reach, rows=None, off_edges=False):
    """Move the points ``P`` until they are ``clearance`` cm on one side of a surface (``tree``): outside
    it for ``side`` +1, under it for -1. Only points within ``reach`` of it, along the surface's normal;
    the move is smoothed over the points' own mesh (``edges``) and nobody moves less than it must.
    ``off_edges``: leave points alone whose nearest place on the surface is its rim (they are beside
    the surface, not under it). Returns ``(points, which moved)``."""
    src, dst, deg = edges
    P = P.copy()
    moved = np.zeros(len(P), bool)
    rows = range(len(P)) if rows is None else rows
    for smooth in (3, 1, 0):
        lift = np.zeros_like(P)
        for i in rows:
            hit = tree.find_nearest(Vector(P[i]), reach)
            if hit[0] is None:
                continue
            n = np.asarray(hit[1])
            d = P[i] - np.asarray(hit[0])
            s = float(d @ n)
            if off_edges and np.linalg.norm(d - s * n) > 0.35:
                continue
            if side * s < clearance:
                lift[i] = (clearance - side * s) * side * n
                moved[i] = True
        if smooth:
            soft = g9fit._smooth(lift, src, dst, deg, smooth)
            need = np.linalg.norm(lift, axis=1, keepdims=True)
            got = np.linalg.norm(soft, axis=1, keepdims=True)
            lift = np.where(got >= need, soft, lift)
        P += lift
    return P, moved


def paint_face(bpy, body, shape, skin, image, colour, real, resolution=2048):
    """The model's skin painted onto Genesis 9's head map: ``skin`` (the part of the model's head that lies
    on Genesis 9's, ``verts, faces, corner_uvs``) baked onto the map of Genesis 9's Head surface (``shape``:
    Genesis 9 with the head morph on, where the two coincide). The rest of the map is the skin tone: the middle colour of what was painted
    (``colour`` if nothing was). Writes ``real`` (PNG). -> (share of the map that was painted, skin tone)"""
    fig = body.fig
    uvs = np.asarray(body.dson.figure.load_uvs(body.lib, fig), dtype=np.float64)
    starts = np.cumsum([0] + [len(p) for p in fig.polys])
    tile = np.array([int(np.floor(uvs[starts[i]:starts[i + 1], 0].mean())) for i in range(len(fig.polys))])
    names = list(fig.material_names)
    of_head = np.asarray(fig.poly_material) == names.index("Head")
    at = int(np.bincount(tile[of_head]).argmax())
    faces = np.nonzero(tile == at)[0]
    corner = np.concatenate([uvs[starts[i]:starts[i + 1]] for i in faces]) - [at, 0]
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    dst = character_g9._mesh_object(bpy, "target", shape, [fig.polys[i] for i in faces], corner, "UVMap")
    src = character_g9._mesh_object(bpy, "source", skin.verts, skin.faces.tolist(),
                                    skin.corner_uvs.reshape(-1, 2), "UV")
    mat = bpy.data.materials.new("source")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out, emit, tex = (nt.nodes.new(k) for k in ("ShaderNodeOutputMaterial", "ShaderNodeEmission", "ShaderNodeTexImage"))
    tex.image = image
    nt.links.new(tex.outputs["Color"], emit.inputs["Color"])
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    src.data.materials.append(mat)
    img = bpy.data.images.new("face", resolution, resolution, alpha=True)
    tmat = bpy.data.materials.new("target")
    tmat.use_nodes = True
    node = tmat.node_tree.nodes.new("ShaderNodeTexImage")
    node.image = img
    tmat.node_tree.nodes.active = node
    dst.data.materials.append(tmat)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = 1
    sc.render.bake.use_selected_to_active = True
    sc.render.bake.cage_extrusion = 0.6          # cm: the two faces coincide to a few millimetres
    sc.render.bake.max_ray_distance = 1.5
    sc.render.bake.margin = 0
    src.select_set(True)
    dst.select_set(True)
    bpy.context.view_layer.objects.active = dst
    bpy.ops.object.bake(type="EMIT", use_selected_to_active=True)
    px = np.empty(resolution * resolution * 4, np.float32)
    img.pixels.foreach_get(px)
    px = px.reshape(resolution, resolution, 4)
    painted = px[:, :, 3] > 0.5
    tone = (np.median(px[painted][:, :3], axis=0) if painted.sum() > 100 else np.asarray(colour, np.float32)[:3])

    def blurred(m):
        for _ in range(3):
            c = np.cumsum(np.pad(m, 12, mode="edge"), axis=0)
            m = (c[24:] - c[:-24]) / 24.0
            c = np.cumsum(m, axis=1)
            m = (c[:, 24:] - c[:, :-24]) / 24.0
        return m

    hit = (px[:, :, 3] > 0.5).astype(np.float32)
    # at the rim of the skin the model's map already shows what lies beside it (a collar, the hairline)
    hit[(blurred(hit) < 0.97) & (np.abs(px[:, :, :3] - tone).max(2) > 0.22)] = 0
    a = (np.clip((blurred(hit) - 0.5) * 2.0, 0, 1) * hit)[:, :, None]     # fades to the skin tone at the rim
    px[:, :, :3] = px[:, :, :3] * a + tone * (1 - a)
    px[:, :, 3] = 1.0
    img.pixels.foreach_set(px.ravel())
    os.makedirs(os.path.dirname(real), exist_ok=True)
    img.filepath_raw, img.file_format = real, "PNG"
    img.save()
    g9fit.WRITTEN.append(real)
    for o in (src, dst):
        me = o.data
        bpy.data.objects.remove(o)
        bpy.data.meshes.remove(me)
    bpy.data.images.remove(img)
    return float(hit.mean()), tone.astype(float)


def write_character(body, out_root, preset_rel, label, morphs, colour, face_rel):
    """A Genesis 9 character preset: the base figure with the converted morphs dialled in, its skin in the
    model's skin tone, the painted face on its head, and Genesis 9's own eyes, mouth, lashes and tear.
    ``morphs``: ``[(library path, id)]``. -> (surfaces coloured, anatomy added)"""
    import copy
    lib = body.lib
    base = copy.deepcopy(lib.load(character_g9.G9_PRESET))
    base["asset_info"] = dict(base.get("asset_info") or {}, id=g9fit._url(preset_rel),
                              modified=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    scene = base.setdefault("scene", {})
    for rel, morph_id in morphs:
        scene.setdefault("modifiers", []).append({
            "id": morph_id, "url": f"{g9fit._url(rel)}#{morph_id}", "parent": "#Genesis9",
            "channel": {"id": "value", "type": "float", "name": "Value", "value": 0, "current_value": 1}})
    done = []
    for m in scene.get("materials") or ():
        group = (m.get("groups") or [""])[0]
        if group not in ("Head", "Body", "Arms", "Legs"):
            continue
        ch = m.setdefault("diffuse", {}).setdefault("channel", {"id": "diffuse", "type": "float_color"})
        ch.pop("image", None)
        ch.pop("image_file", None)
        if group == "Head" and face_rel:
            ch["current_value"], ch["image_file"] = [1.0, 1.0, 1.0], g9fit._url(face_rel)
        else:
            ch["current_value"] = [round(float(c), 5) for c in colour[:3]]
        done.append(group)
    anatomy = character_g9.merge_anatomy(lib, base)
    g9fit._write_json(g9fit.out_path(out_root, preset_rel), base)
    return done, anatomy


def push_out(body, P, tris, clearance=0.4, reach=8.0, shape=None):
    """Lift a piece off the Genesis 9 body where the body would show through it.

    The model's own build can be slighter than Genesis 9's. Every vertex less than ``clearance`` cm outside
    the body (or inside it, up to ``reach``) is moved out along the body's normal. ``shape``: the body's
    vertices if not its base shape. Returns ``(points, number of vertices moved, largest move in cm)``.
    """
    G = body.verts if shape is None else shape
    tree = BVHTree.FromPolygons([Vector(v) for v in G], body.tris.tolist())
    out, moved = _clear_of(P, g9fit._edges(tris.tolist(), len(P)), tree, 1, clearance, reach)
    return out, int(moved.sum()), float(np.linalg.norm(out - P, axis=1).max()) if len(P) else 0.0


def body_under(body, P, tris, clearance=0.4, reach=8.0):
    """Genesis 9 vertex deltas that bring its body under a piece of clothing as the model wears it: the
    model's own build, where it is slighter than Genesis 9's. Head and hands stay as they are.
    ``P, tris``: the clothing in rest pose, as the model has it. -> deltas"""
    G = body.verts
    parent = {b.id: b.parent for b in body.fig.bones}
    fixed = body.weights[:, [i for i, b in enumerate(body.bone_ids)
                             if any(_under(parent, b, t) for t in ("head", "l_hand", "r_hand"))]].sum(1)
    rows = np.nonzero(fixed < 0.5)[0]
    used = np.unique(tris)
    back = -np.ones(len(P), np.int64)
    back[used] = np.arange(len(used))
    tree = BVHTree.FromPolygons([Vector(v) for v in P[used]], back[tris].tolist())
    edges = g9fit._edges([list(p) for p in body.fig.polys], len(G))
    out, _moved = _clear_of(G, edges, tree, -1, clearance, reach, rows=rows, off_edges=True)
    delta = (out - G) * np.clip(1.0 - fixed, 0, 1)[:, None]
    return delta


# -- writing ---------------------------------------------------------------------------
def _uv_values(tris, corner_uvs, n):
    """DSON UV set data: one UV per vertex plus ``[polygon, vertex, uv]`` overrides at seams."""
    values = [[0.0, 0.0] for _ in range(n)]
    seen = [False] * n
    extra, overrides = {}, []
    uv = np.round(corner_uvs, 6).tolist()
    for pi, t in enumerate(tris.tolist()):
        for k, v in enumerate(t):
            c = uv[pi][k]
            if not seen[v]:
                seen[v], values[v] = True, c
            elif values[v] != c:
                key = (v, c[0], c[1])
                at = extra.get(key)
                if at is None:
                    at = extra[key] = len(values)
                    values.append(c)
                overrides.append([pi, v, at])
    return values, overrides


def humanoid_under(body, bone, top):
    return _under({b.id: b.parent for b in body.fig.bones}, bone, top)


def write_item_morph(out_root, figure_rel, root_id, morph_id, label, deltas):
    """A morph of a wearable under the id of a Genesis 9 morph: with that one dialled on the figure, the
    piece takes this shape instead of following the figure's surface. -> library path"""
    rel = f"{figure_rel.rsplit('/', 1)[0]}/Morphs/LayfigureImport/{morph_id}.dsf"
    keep = np.nonzero(np.abs(deltas).max(axis=1) > 1e-4)[0]
    doc = {
        "file_version": "0.6.0.0",
        "asset_info": {"id": g9fit._url(rel), "type": "modifier", "contributor": {"author": "Layfigure Import"},
                       "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        "modifier_library": [{
            "id": morph_id, "name": morph_id, "parent": g9fit._url(figure_rel, root_id),
            "presentation": {"type": "Modifier/Shape", "label": label},
            "channel": {"id": "value", "type": "float", "name": morph_id, "label": label, "value": 0,
                        "min": 0, "max": 1, "clamped": True, "visible": False},
            "region": "Actor", "group": "/Converted",
            "morph": {"vertex_count": len(deltas),
                      "deltas": {"count": int(len(keep)),
                                 "values": [[int(i), *[round(float(c), 5) for c in deltas[i]]] for i in keep]}}}]}
    g9fit._write_json(g9fit.out_path(out_root, rel), doc)
    return rel


def write_wearable(body, out_root, R, W, tris, corner_uvs, faces, vendor, name, piece, folder, texture_rel,
                   follow=None):
    """One piece (the faces ``faces`` of the model) as a Genesis 9 wearable. Its own shape is lifted off
    Genesis 9's base body where that would show through. ``follow``: ``(morph id, label, Genesis 9's
    vertices with that morph on)``: the piece gets a morph under the same id that sits on that shape as
    the model wears it. -> report, or None if empty."""
    t = tris[faces]
    if len(t) < 10:
        return None
    ids = np.unique(t)
    remap = -np.ones(len(R), np.int64)
    remap[ids] = np.arange(len(ids))
    t, worn, Wp, uvs = remap[t], R[ids], W[ids], corner_uvs[faces]
    P, lifted, lift_max = push_out(body, worn, t)
    item = poser_g9._clean(f"{name} {piece}")
    data = f"/data/{vendor}/{poser_g9._clean(name)}/{item}"
    figure_rel, uv_rel = f"{data}/{item}_G9.dsf", f"{data}/UV Sets/{vendor}/Base/default.dsf"
    preset_rel = f"/People/Genesis 9/{folder}/{vendor}/{poser_g9._clean(name)}/{item}.duf"
    surface = piece
    mesh = SimpleNamespace(groups=["default"], materials=[surface])
    polys = t.tolist()
    zeros = [0] * len(polys)
    values, overrides = _uv_values(t, uvs, len(P))
    g9fit._write_json(g9fit.out_path(out_root, uv_rel), poser_g9.uv_doc(uv_rel, len(P), values, overrides))
    src = poser_g9.source_doc(figure_rel, uv_rel, item, item, f"{name} {piece}", mesh, P, polys, zeros, zeros,
                              presentation="Follower/Hair" if folder == "Hair" else "Follower/Wardrobe")
    doc = g9fit.build_figure_doc(body, src, item, item, P, Wp, figure_rel)
    g9fit._write_json(g9fit.out_path(out_root, figure_rel), doc)
    images = {"diffuse": texture_rel} if texture_rel else {}
    material = models._surface(surface, {"maps": {}, "kd": (0.6, 0.6, 0.6)}, images, item, uv_rel)
    g9fit._write_json(g9fit.out_path(out_root, preset_rel),
                      poser_g9.preset_doc(preset_rel, figure_rel, item, item, f"{name} {piece}", [material]))
    rep = {"piece": piece, "preset": preset_rel, "figure": figure_rel, "vertices": int(len(P)), "polygons": int(len(t)),
           "bones_used": int((Wp.sum(0) > 0).sum()), "lifted_off_body": {"vertices": lifted, "max_cm": round(lift_max, 2)}}
    if follow:
        morph_id, label, shape = follow
        fitted, _n, _far = push_out(body, worn, t, shape=shape)
        rep["morph"] = write_item_morph(out_root, figure_rel, item, morph_id, label, fitted - P)
        rep["follows"] = morph_id
    return rep


def convert_model(bpy, lib, dson, body, path, out_root, name=None, faces=200000, overwrite=False, head=True):
    """Convert one model file. Returns a report dict; raises ``Skip`` when it cannot be done."""
    t0 = time.time()
    stem = os.path.splitext(os.path.basename(path))[0]
    vendor, label = models.naming(name or stem)
    name = poser_g9._clean(label)
    if os.path.isdir(g9fit.out_path(out_root, f"/data/{vendor}/{name}")) and not overwrite:
        raise Skip("already converted")
    rig = rigged(bpy, body, path, faces)
    return finish(bpy, body, rig, out_root, vendor, label, name, head, t0)


def rigged(bpy, body, path, faces=200000):
    """Steps 1 to 3 for one model file: loaded, fitted, bound and un-posed."""
    model = load_model(bpy, path)
    T, scale = standing(model["verts"])
    F, cuv = model["faces"], model["corner_uvs"]
    world, fit_report = fit_pose(body, T, F)
    V, tris, luv = decimated(bpy, T, F, cuv, faces)
    W, tris, luv, bind_stats = bind(body, world, V, tris, luv)
    return SimpleNamespace(path=path, image=model["image"], T=T, F=F, cuv=cuv, scale=scale, world=world,
                           fit=fit_report, V=V, tris=tris, luv=luv, W=W, R=unpose(body, world, V, W),
                           bind=bind_stats)


def finish(bpy, body, rig, out_root, vendor, label, name, head=True, t0=None):
    """Steps 4 and 5 and the writing, from what ``rigged`` found. -> report"""
    t0 = t0 or time.time()
    path, image, T, F, cuv, scale, world = rig.path, rig.image, rig.T, rig.F, rig.cuv, rig.scale, rig.world
    fit_report, V, tris, luv, W, R, bind_stats = rig.fit, rig.V, rig.tris, rig.luv, rig.W, rig.R, rig.bind
    colors = vertex_colors(image, tris, luv, len(V))
    part, face_part, face_mask, hair_mask, skinlike, notes = split_parts(body, R, W, tris, colors)

    texture_rel = None
    if image is not None:
        texture_rel = f"/Runtime/Textures/{vendor}/{name}/{name}.png"
        real = g9fit.out_path(out_root, texture_rel)
        os.makedirs(os.path.dirname(real), exist_ok=True)
        try:
            image.file_format = "PNG"
            image.save(filepath=real)
            g9fit.WRITTEN.append(real)
        except RuntimeError as e:
            notes.append(f"the texture could not be saved ({e}): the pieces are plain")
            texture_rel = None
    else:
        notes.append("the model has no colour map: the pieces are plain")

    slug = character_g9._slug(f"{vendor} {name}")
    morph, head_shape, head_id = None, None, "Converted_Head_" + slug
    morphs, tone, face_rel = [], None, None
    layers = None
    if head:
        try:
            delta, straighten, head_mesh, morph = head_morph(bpy, body, world, T, F, cuv, image, V, part == 1,
                                                             face_mask)
            rel, n_deltas, n_formulas = character_g9.write_morph(
                out_root, head_id, f"{label} Head", delta, character_g9.joint_offsets(body, delta),
                "/Head/Converted", auto_follow=True)
            morph.update(morph=rel, id=head_id, deltas=n_deltas, joint_formulas=n_formulas)
            head_shape = body.verts + delta
            morphs.append((rel, head_id))
            # the fit's error in the head's turn is undone wherever the head carries the model, as far as it
            # does: the hair, and the top of a collar, go where the morph was made
            w_head = W[:, [i for i, b in enumerate(body.bone_ids) if humanoid_under(body, b, "head")]].sum(1)
            R = R + ((R @ straighten[:3, :3].T + straighten[:3, 3]) - R) * w_head[:, None]
            head_tree = BVHTree.FromPolygons([Vector(v) for v in head_shape], body.tris.tolist())
            layers = head_layers(R, tris, part, skinlike, colors, head_tree, w_head, head_mesh.points)
            zone = (part[tris] == 1).any(1)
            face_part = face_part.copy()
            face_part[zone] = [np.bincount(layers[t], minlength=4).argmax() for t in tris[zone]]
            face_part = _tidy(tris, face_part, len(V))
            layers = np.where(part == 1, 0, layers)          # skin: what touches a skin triangle once tidied
            layers[tris[face_part == 1].ravel()] = 1
            if image is not None and colors is not None and face_mask.any():
                # painted: what of the model's head lies on Genesis 9's
                tone = np.median(colors[face_mask], axis=0)
                hm = head_mesh
                lit = hm.light[hm.faces]
                paint = (lit >= 0).all(1)
                paint[paint] = (layers[lit[paint]] == 1).all(1)
                skin = SimpleNamespace(verts=hm.verts, faces=hm.faces[paint], corner_uvs=hm.corner_uvs[paint])
                face_rel = f"/Runtime/Textures/{vendor}/{name}/{name} Face.png"
                painted, tone = paint_face(bpy, body, head_shape, skin, image, tone,
                                           g9fit.out_path(out_root, face_rel))
                morph["face_map"] = {"texture": face_rel, "painted_percent": round(100 * painted, 1)}
        except Skip as e:
            notes.append(f"no head morph: {e}")
    if layers is None:                                       # no morph to measure against: by colour
        layers = np.where((part == 1) & hair_mask, 3, part)
        zone = (part[tris] == 1).any(1)
        face_part = face_part.copy()
        face_part[zone] = [np.bincount(layers[t], minlength=4).argmax() for t in tris[zone]]
        face_part = _tidy(tris, face_part, len(V))

    # the model's build under its clothes, as a Genesis 9 morph the clothing follows with its own
    outfit = face_part == 0
    build, body_id, body_shape = None, "Converted_Body_" + slug, None
    if outfit.sum() >= 10:
        delta = body_under(body, R, tris[outfit])
        size = np.linalg.norm(delta, axis=1)
        if (size > 0.05).sum() >= 20:
            rel, n_deltas, _n = character_g9.write_morph(out_root, body_id, f"{label} Body", delta, {},
                                                         "/Full Body/Converted", auto_follow=True)
            body_shape = body.verts + delta
            morphs.append((rel, body_id))
            build = {"morph": rel, "id": body_id, "deltas": n_deltas,
                     "moved_cm": {"mean": round(float(size[size > 0.05].mean()), 2), "max": round(float(size.max()), 2)}}

    pieces = []
    hair = face_part == 3
    todo = []
    if outfit.any():
        rows = np.nonzero(outfit)[0]
        kinds, said = garments(body, V, W, tris[rows], colors)
        notes.extend(said)
        found = [q for q in range(len(GARMENTS)) if (kinds == q).any()]
        for q in found:
            sel = np.zeros(len(tris), bool)
            sel[rows[kinds == q]] = True
            todo.append((GARMENTS[q] if len(found) > 1 else "Outfit", sel, "Clothing",
                         body_shape is not None and (body_id, f"{label} Body", body_shape)))
    todo.append(("Hair", hair, "Hair", head_shape is not None and (head_id, f"{label} Head", head_shape)))
    for piece, sel, folder, follow in todo:
        rep = write_wearable(body, out_root, R, W, tris, luv, sel, vendor, name, piece, folder, texture_rel,
                             follow=follow or None)
        if rep:
            pieces.append(rep)
    if not pieces:
        raise Skip("nothing of the model was left to write")
    character = None
    if morphs:
        if tone is None and colors is not None and (part == 2).any():
            tone = np.median(colors[part == 2], axis=0)
        preset_rel = f"/People/Genesis 9/Characters/{vendor}/{name}.duf"
        surfaces, anatomy = write_character(body, out_root, preset_rel, label, morphs,
                                            tone if tone is not None else (0.75, 0.6, 0.52), face_rel)
        character = {"preset": preset_rel, "morphs": [m for _r, m in morphs], "surfaces": surfaces, "anatomy": anatomy}
    limbs = [v["gap_cm"] for k, v in fit_report.items()]
    return {"source": path, "label": label, "vendor": vendor, "character": character, "pieces": pieces, "head_morph": morph, "body_morph": build,
            "texture": texture_rel, "scale": round(float(scale), 4),
            "source_polygons": int(len(F)), "bound_polygons": int(len(tris)),
            "fit_gap_cm": {"mean": round(float(np.mean(limbs)), 2), "worst": round(float(np.max(limbs)), 2),
                           "worst_joint": max(fit_report, key=lambda k: fit_report[k]["gap_cm"])},
            "fit": fit_report, "bind": bind_stats,
            "left_out": {"hand_polygons": int((face_part == 2).sum()),
                         "face_polygons": int((face_part == 1).sum())},
            "warnings": notes, "seconds": round(time.time() - t0, 1)}
