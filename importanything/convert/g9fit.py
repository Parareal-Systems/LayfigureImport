"""Refit and re-rig items made for older Genesis figures onto Genesis 9.

Runs inside Blender's Python (needs ``mathutils`` and ``numpy``); see ``run_g9fit.py``.

How it works
------------
Genesis 9 ships "clone" morphs that push the Genesis 9 mesh into the shape of Genesis,
Genesis 2/3/8 Female/Male. An item made for one of those figures therefore fits the
*cloned* Genesis 9 surface. For every item vertex we find the closest point on that
cloned surface, then carry the vertex along as the clone is dialled back to zero. Skin
weights are sampled from the Genesis 9 body at the same surface points, so the result
is rigged to the Genesis 9 skeleton. Topology, UVs and materials are left untouched.

The item's own morphs (style and adjustment dials) keep their vertices, so their deltas are
carried over too, turned the way the re-pose turns each vertex. So do its settings (mesh
smoothing, dForce, strand-hair generation), and the preset keeps the dials it sets.

The output is a new figure ``.dsf`` next to the source asset, its morphs in a ``Morphs``
folder beside it, and a mirrored preset folder under ``People/Genesis 9/...``.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import time
from urllib.parse import quote, unquote

import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

G9_FIGURE = "/data/Daz 3D/Genesis 9/Base/Genesis9.dsf"
CLONE_DIR = "/data/Daz 3D/Genesis 9/Base/Morphs/Daz 3D/Clones"
# presentation.preferred_base of the source item -> clone morph file
CLONES = {
    "/genesis 8/female": "CloneGenesis8Female.dsf",
    "/genesis 8/male": "CloneGenesis8Male.dsf",
    "/genesis 3/female": "CloneGenesis3Female.dsf",
    "/genesis 3/male": "CloneGenesis3Male.dsf",
    "/genesis 2/female": "CloneGenesis2Female.dsf",
    "/genesis 2/male": "CloneGenesis2Male.dsf",
    "/genesis": "CloneGenesis.dsf",
}
# People/<this folder>/... -> generation key, used when the item does not declare a base
FOLDER_HINTS = {
    "genesis 8 female": "/genesis 8/female", "genesis 8 male": "/genesis 8/male",
    "genesis 8.1 female": "/genesis 8/female", "genesis 8.1 male": "/genesis 8/male",
    "genesis 3 female": "/genesis 3/female", "genesis 3 male": "/genesis 3/male",
    "genesis 2 female": "/genesis 2/female", "genesis 2 male": "/genesis 2/male",
    "genesis": "/genesis",
}
MAX_INFLUENCES = 8
POOR_FIT_CM = 2.5


# Base figure files, used for the source skeleton when re-posing (falls back to the item's own bones).
BASE_FIGURES = {
    "/genesis 8/female": "/data/DAZ 3D/Genesis 8/Female/Genesis8Female.dsf",
    "/genesis 8/male": "/data/DAZ 3D/Genesis 8/Male/Genesis8Male.dsf",
    "/genesis 3/female": "/data/DAZ 3D/Genesis 3/Female/Genesis3Female.dsf",
    "/genesis 3/male": "/data/DAZ 3D/Genesis 3/Male/Genesis3Male.dsf",
    "/genesis 2/female": "/data/DAZ 3D/Genesis 2/Female/Genesis2Female.dsf",
    "/genesis 2/male": "/data/DAZ 3D/Genesis 2/Male/Genesis2Male.dsf",
    "/genesis": "/data/DAZ 3D/Genesis/Base/Genesis.dsf",
}
# Limb chains as (source bone name candidates without the l/r prefix, Genesis 9 name without "l_").
ARM_CHAIN = [(("Collar",), "shoulder"), (("ShldrBend", "Shldr"), "upperarm"),
             (("ForearmBend", "ForeArm"), "forearm"), (("Hand",), "hand"), (("Mid1",), "mid1")]
LEG_CHAIN = [(("ThighBend", "Thigh"), "thigh"), (("Shin",), "shin"), (("Foot",), "foot"), (("Toe",), "toes")]
FINGERS = ("Thumb", "Index", "Mid", "Ring", "Pinky")
MIN_REPOSE_DEG = 2.0


class Skip(Exception):
    """The item needs no conversion or cannot be converted; the message says why."""


class G9Body:
    """Genesis 9 base mesh, weights and skeleton, plus cached clone shapes."""

    def __init__(self, lib, dson):
        self.lib, self.dson = lib, dson
        fig = dson.figure.load_figure(lib, G9_FIGURE)
        self.fig = fig
        self.verts = np.asarray(fig.verts, dtype=np.float64)
        tris = []
        for p in fig.polys:
            for i in range(1, len(p) - 1):
                tris.append((p[0], p[i], p[i + 1]))
        self.tris = np.asarray(tris, dtype=np.int64)
        self.bone_ids = [b.id for b in fig.bones]
        index = {b: i for i, b in enumerate(self.bone_ids)}
        self.weights = np.zeros((len(self.verts), len(self.bone_ids)), dtype=np.float32)
        for bone, vals in fig.weights.items():
            if not vals:
                continue
            a = np.asarray(vals, dtype=np.float64).reshape(-1, 2)
            self.weights[a[:, 0].astype(np.int64), index[bone]] = a[:, 1]
        self.doc = lib.load(G9_FIGURE)
        self._clones = {}

    def clone(self, key):
        hit = self._clones.get(key)
        if hit is None:
            real = self.lib.resolve(f"{CLONE_DIR}/{CLONES[key]}")
            if not real:
                raise Skip(f"Genesis 9 clone shape missing from the library: {CLONES[key]}")
            shape = self.verts.copy()
            for m in self.dson.library.read_dson(real).get("modifier_library", ()):
                d = np.asarray(m["morph"]["deltas"]["values"], dtype=np.float64)
                shape[d[:, 0].astype(np.int64)] += d[:, 1:4]
                break
            tree = BVHTree.FromPolygons([Vector(v) for v in shape], [tuple(int(i) for i in t) for t in self.tris])
            hit = self._clones[key] = (shape, tree)
        return hit


def _barycentric(p, a, b, c):
    v0, v1, v2 = b - a, c - a, p - a
    d00 = (v0 * v0).sum(1)
    d01 = (v0 * v1).sum(1)
    d11 = (v1 * v1).sum(1)
    d20 = (v2 * v0).sum(1)
    d21 = (v2 * v1).sum(1)
    den = d00 * d11 - d01 * d01
    den[np.abs(den) < 1e-12] = 1e-12
    v = (d11 * d20 - d01 * d21) / den
    w = (d00 * d21 - d01 * d20) / den
    bc = np.stack([1.0 - v - w, v, w], axis=1)
    bc = np.clip(bc, 0.0, 1.0)
    return bc / bc.sum(1, keepdims=True)


def _edges(polys, count):
    e = set()
    for p in polys:
        n = len(p)
        for i in range(n):
            a, b = p[i], p[(i + 1) % n]
            if a != b:
                e.add((a, b) if a < b else (b, a))
    if not e:
        return np.zeros((0,), np.int64), np.zeros((0,), np.int64), np.ones(count)
    arr = np.asarray(sorted(e), dtype=np.int64)
    src = np.concatenate([arr[:, 0], arr[:, 1]])
    dst = np.concatenate([arr[:, 1], arr[:, 0]])
    deg = np.bincount(src, minlength=count).astype(np.float64)
    return src, dst, deg


def _smooth(values, src, dst, deg, iterations, amount=0.5):
    """Laplacian smoothing of a per-vertex field over the item's own mesh."""
    if not len(src):
        return values
    has = deg > 0
    for _ in range(iterations):
        acc = np.zeros_like(values)
        np.add.at(acc, src, values[dst])
        mean = values.copy()
        mean[has] = acc[has] / deg[has][:, None]
        values = values * (1.0 - amount) + mean * amount
    return values


def detect_generation(root_node, preset_rel):
    base = ((root_node.get("presentation") or {}).get("preferred_base") or "").strip().lower()
    if base.startswith("/genesis 9"):
        raise Skip("already a Genesis 9 item")
    if base in CLONES:
        return base
    parts = preset_rel.strip("/").split("/")
    if len(parts) > 1 and parts[0].lower() == "people":
        hint = FOLDER_HINTS.get(parts[1].lower())
        if hint:
            return hint
        if parts[1].lower().startswith("genesis 9"):
            raise Skip("already a Genesis 9 item")
    raise Skip(f"cannot tell which figure this was made for (preferred_base={base!r})")


def fit_vertices(body: G9Body, key, verts, polys, smooth_iterations=12, clone=None, clone_raw=None):
    """Return ``(new vertices, per-vertex bone weights, stats)`` for an item of generation ``key``.

    ``clone``: ``(shape, BVH tree)`` to fit through instead of ``body.clone(key)``, for a caller that
    has adjusted the clone (for example slid it along the limbs so the two rigs' joints line up).
    ``clone_raw``: the clone before that adjustment; then only its offset is smoothed and the
    adjustment is added as it is.
    """
    clone_shape, tree = clone if clone is not None else body.clone(key)
    P = np.asarray(verts, dtype=np.float64)
    n = len(P)
    tri_idx = np.zeros(n, dtype=np.int64)
    loc = np.zeros((n, 3))
    dist = np.zeros(n)
    inside = 0
    for i in range(n):
        hit = tree.find_nearest(Vector(P[i]))
        loc[i] = hit[0]
        tri_idx[i] = hit[2]
        dist[i] = hit[3]
        if (Vector(P[i]) - hit[0]).dot(hit[1]) < 0.0:
            inside += 1
    tv = body.tris[tri_idx]
    bc = _barycentric(loc, clone_shape[tv[:, 0]], clone_shape[tv[:, 1]], clone_shape[tv[:, 2]])

    delta = body.verts - clone_shape                       # clone -> Genesis 9, per body vertex
    offset = (delta[tv] * bc[:, :, None]).sum(1)
    src, dst, deg = _edges(polys, n)
    if clone_raw is not None:
        raw = body.verts - clone_raw
        offset = (_smooth((raw[tv] * bc[:, :, None]).sum(1), src, dst, deg, smooth_iterations)
                  + ((clone_raw - clone_shape)[tv] * bc[:, :, None]).sum(1))
    else:
        offset = _smooth(offset, src, dst, deg, smooth_iterations)
    new = P + offset

    w = (body.weights[tv] * bc[:, :, None].astype(np.float32)).sum(1)
    w = _smooth(w.astype(np.float64), src, dst, deg, max(2, smooth_iterations // 3))
    if w.shape[1] > MAX_INFLUENCES:
        cut = np.partition(w, -MAX_INFLUENCES, axis=1)[:, -MAX_INFLUENCES][:, None]
        w[w < cut] = 0.0
    w[w < 0.005] = 0.0
    total = w.sum(1, keepdims=True)
    total[total < 1e-9] = 1.0
    w /= total

    # Fit quality on the Genesis 9 base shape.
    g9tree = BVHTree.FromPolygons([Vector(v) for v in body.verts], [tuple(int(i) for i in t) for t in body.tris])
    after = np.zeros(n)
    inside_after = 0
    for i in range(n):
        hit = g9tree.find_nearest(Vector(new[i]))
        after[i] = hit[3]
        if (Vector(new[i]) - hit[0]).dot(hit[1]) < 0.0:
            inside_after += 1
    stats = {
        "vertices": n,
        "gap_before_cm": {"mean": round(float(dist.mean()), 3), "p95": round(float(np.percentile(dist, 95)), 3)},
        "gap_after_cm": {"mean": round(float(after.mean()), 3), "p95": round(float(np.percentile(after, 95)), 3)},
        "inside_body_before": inside, "inside_body_after": inside_after,
        "moved_cm": {"mean": round(float(np.linalg.norm(offset, axis=1).mean()), 3),
                     "max": round(float(np.linalg.norm(offset, axis=1).max()), 3)},
        "bones_used": int((w.sum(0) > 0).sum()),
    }
    return new, w, stats


# -- rest pose ------------------------------------------------------------------------
def _figure_reader():
    """Layfigure's ``dson.figure`` module, or a copy of it vendored beside this package."""
    try:
        from ...dson import figure
    except ImportError:
        from layfigure.dson import figure
    return figure


def source_weights(src_doc, geometry_id=None):
    """Skin weights of the source item as ``{bone: (indices, weights)}``.

    Reads general weight maps, or for Genesis 1/2 era TriAx rigs the scale map (which is
    normalised across bones like a general map), or failing that the strongest axis map.

    ``geometry_id``: take the skin of that geometry, in a file that holds several figures (an
    outfit saved as one file: without it every garment got the first one's skin). Bones such a
    file names "lShin-2" for its later figures are returned under their name ("lShin").
    """
    out = {}
    skins = [m for m in src_doc.get("modifier_library") or () if m.get("skin")][:1]
    rename = {}
    if geometry_id:
        dfigure = _figure_reader()
        root = dfigure.root_of(src_doc, geometry_id)
        skins = dfigure.own_skins(src_doc, geometry_id, root)[:1]
        if root:
            members, mine = {root}, []
            for n in src_doc.get("node_library") or ():      # parents come first in a node library
                parent = unquote((n.get("parent") or "").split("#", 1)[-1])
                if n.get("type") == "bone" and parent in members:
                    members.add(n.get("id"))
                    mine.append(n)
            rename = dfigure.suffixed_ids(mine)
    for mod in skins:
        skin = mod["skin"]
        for j in skin.get("joints", ()):
            vals = (j.get("node_weights") or {}).get("values") or (j.get("scale_weights") or {}).get("values")
            if not vals:
                merged = {}
                for axis in (j.get("local_weights") or {}).values():
                    for vi, w in axis.get("values", ()):
                        if w > merged.get(vi, 0.0):
                            merged[vi] = w
                vals = list(merged.items())
            if vals:
                a = np.asarray(vals, dtype=np.float64).reshape(-1, 2)
                # The joint's node reference is the bone id; its own id can be the display name.
                node = j.get("node") or ""
                bone = unquote(node.split("#", 1)[1]) if "#" in node else j.get("id")
                out[rename.get(bone, bone)] = (a[:, 0].astype(np.int64), a[:, 1])
    return out


def _chain_targets(by, g9):
    """``{source bone id: (point the bone aims at, Genesis 9 direction)}`` for limb joints."""
    targets = {}
    for side in "lr":
        chains = [ARM_CHAIN, LEG_CHAIN] + [[((f + str(i),), f.lower() + str(i)) for i in (1, 2, 3)] for f in FINGERS]
        for ci, chain in enumerate(chains):
            names = [(next((side + c for c in cands if side + c in by), None), f"{side}_{g}") for cands, g in chain]
            for i, (sn, gn) in enumerate(names):
                if sn is None or gn not in g9:
                    continue
                if ci == 0 and i == len(names) - 1:
                    continue                      # mid1 only gives the hand its direction here
                nxt = names[i + 1] if i + 1 < len(names) else None
                if nxt and nxt[0] and nxt[1] in g9:
                    src_next = by[nxt[0]].center
                    want = np.subtract(g9[nxt[1]].center, g9[gn].center)
                else:
                    src_next = by[sn].end
                    want = np.subtract(g9[gn].end, g9[gn].center)
                targets[by[sn].id] = (src_next, want)
    return targets


def _skin(P, weights, world, names):
    """Linear blend skinning of ``P`` by per-bone 4x4 world matrices."""
    out = np.zeros_like(P)
    total = np.zeros(len(P))
    for bone, (idx, w) in weights.items():
        m = world.get(bone)
        if m is None:
            m = world.get(names.get(bone))
        if m is None:
            continue
        ok = idx < len(P)
        idx, w = idx[ok], w[ok]
        a = np.asarray(m, dtype=np.float64)
        out[idx] += w[:, None] * (P[idx] @ a[:3, :3].T + a[:3, 3])
        total[idx] += w
    has = total > 1e-6
    out[has] /= total[has][:, None]
    out[~has] = P[~has]
    return out


def _solve_pose(body, key, skel, by, base=None, icp_rounds=5, sample=500):
    """World matrix per source bone that takes the source rest pose to Genesis 9's.

    Every limb joint is first turned so its bone points the way the matching Genesis 9
    bone does. When the source figure's own mesh is available (``base`` = vertices and
    weights), each joint is then refined so the part of that mesh it carries lands on the
    cloned Genesis 9 surface (rigid fit about the joint). Returns ``(world, largest angle)``.
    """
    from mathutils import Matrix, Quaternion
    g9 = {b.id: b for b in body.fig.bones}
    targets = _chain_targets(by, g9)
    tree = body.clone(key)[1]

    owned = {}
    if base is not None:
        verts, weights = base
        # Which limb joint carries each vertex: its strongest bone, walked up to a limb joint.
        best_w = np.zeros(len(verts))
        best_b = np.full(len(verts), -1, dtype=np.int64)
        ids = [b.id for b in skel]
        index = {i: n for n, i in enumerate(ids)}
        for bone, (idx, w) in weights.items():
            if bone not in index:
                continue
            ok = idx < len(verts)
            idx, w = idx[ok], w[ok]
            better = w > best_w[idx]
            best_w[idx[better]] = w[better]
            best_b[idx[better]] = index[bone]
        owner = {}
        for b in skel:
            owner[b.id] = b.id if b.id in targets else owner.get(b.parent)
        for n, ident in enumerate(ids):
            o = owner.get(ident)
            if o is not None:
                sel = np.nonzero(best_b == n)[0]
                if len(sel):
                    owned.setdefault(o, []).append(sel)
        owned = {k: np.concatenate(v) for k, v in owned.items()}

    world, largest = {}, 0.0
    identity = Matrix.Identity(4)
    for b in skel:
        m = world.get(b.parent, identity)
        t = targets.get(b.id)
        if t is not None:
            pivot = m @ Vector(b.center)
            cur = (m @ Vector(t[0])) - pivot
            want = Vector([float(x) for x in t[1]])
            rot = Matrix.Identity(3)
            if cur.length > 1e-6 and want.length > 1e-6:
                rot = cur.rotation_difference(want).to_matrix()
            sel = owned.get(b.id)
            if sel is not None and len(sel) >= 12:
                sel = sel[:: max(1, len(sel) // sample)]
                pm = np.asarray(m, dtype=np.float64)
                local = (base[0][sel] @ pm[:3, :3].T + pm[:3, 3]) - np.asarray(pivot)   # relative to the joint
                r = np.asarray(rot, dtype=np.float64)
                piv = np.asarray(pivot)
                for _ in range(icp_rounds):
                    moved = local @ r.T
                    near = np.array([tree.find_nearest(Vector(p + piv))[0] for p in moved]) - piv
                    h = moved.T @ near
                    u, _s, vt = np.linalg.svd(h)
                    d = np.sign(np.linalg.det(vt.T @ u.T))
                    step = vt.T @ np.diag([1.0, 1.0, d]) @ u.T
                    r = step @ r
                rot = Matrix(r.tolist())
            q = rot.to_quaternion()
            largest = max(largest, float(np.degrees(q.angle)))
            m = Matrix.Translation(pivot) @ rot.to_4x4() @ Matrix.Translation(-pivot) @ m
        world[b.id] = m
    return world, largest


def source_pose(body: G9Body, key):
    """Calibrated rest-pose change for one generation, from its base figure. Cached.

    Returns ``(world matrices, name aliases, largest angle, info)`` or ``None`` when the
    base figure is not in the library.
    """
    cache = body.__dict__.setdefault("_poses", {})
    if key in cache:
        return cache[key]
    rel = BASE_FIGURES.get(key)
    result = None
    if rel and body.lib.resolve(rel):
        fig = body.dson.figure.load_figure(body.lib, rel)
        doc = body.lib.load(rel)
        # Base figures keep legacy bone ids (lShldr, lWrist) under newer names (lShldrBend,
        # lForearmTwist); items are rigged to the names.
        names = {n.get("name"): n.get("id") for n in doc.get("node_library", ())
                 if n.get("name") and n.get("name") != n.get("id")}
        by = {b.id: b for b in fig.bones}
        for name, ident in names.items():
            if ident in by:
                by.setdefault(name, by[ident])
        verts = np.asarray(fig.verts, dtype=np.float64)
        weights = source_weights(doc)
        tree = body.clone(key)[1]
        options = {"none": ({}, 0.0),
                   "direction": _solve_pose(body, key, fig.bones, by),
                   "fitted": _solve_pose(body, key, fig.bones, by, base=(verts, weights))}
        gaps = {k: _mean_gap(tree, _skin(verts, weights, w, names) if w else verts) for k, (w, _a) in options.items()}
        best = min(gaps, key=gaps.get)
        world, angle = options[best]
        result = (world, names, angle, {"method": best, "base_gap_cm": {k: round(v, 3) for k, v in gaps.items()}})
    cache[key] = result
    return result


def repose(body: G9Body, key, item_bones, weights, verts):
    """Move an item from its source figure's rest pose into Genesis 9's rest pose.

    Genesis 1/2/3 rest in a T-pose and Genesis 8 stands differently; the Genesis 9 clone
    shapes are in Genesis 9's own pose. The item follows the calibrated joint rotations
    of its generation through its own skin weights. Returns ``(vertices, largest joint
    rotation in degrees, info)``.
    """
    P = np.asarray(verts, dtype=np.float64)
    pose = source_pose(body, key)
    if pose is not None:
        world, names, largest, info = pose
    else:
        by = {b.id: b for b in item_bones}
        world, largest = _solve_pose(body, key, item_bones, by)
        names, info = {}, {"method": "direction (base figure not in library)"}
    if not world or largest < MIN_REPOSE_DEG:
        return P, largest, info
    return _skin(P, weights, world, names), largest, info


def _mean_gap(tree, pts, limit=4000):
    step = max(1, len(pts) // limit)
    return float(np.mean([tree.find_nearest(Vector(p))[3] for p in pts[::step]]))


# -- writing DSON --------------------------------------------------------------------
def _url(path, frag=None):
    return quote(path, safe="/") + (("#" + quote(frag, safe="")) if frag else "")


def out_path(out_root, rel):
    """Real path for a library-relative one, reusing the spelling of folders that exist.

    DAZ paths are case-insensitive; writing ``data/DAZ 3D`` next to an existing
    ``data/Daz 3D`` would split one folder in two.
    """
    cur = out_root
    for part in [p for p in rel.replace("\\", "/").split("/") if p]:
        match = part
        if not os.path.exists(os.path.join(cur, part)):
            try:
                low = part.lower()
                match = next((n for n in os.listdir(cur) if n.lower() == low), part)
            except OSError:
                pass
        cur = os.path.join(cur, match)
    return cur


WRITTEN = []       # real paths of the files written so far; the runners read and clear it per item


def take_written(out_root):
    """The files written since the last call, as library-relative paths ("/People/..."). Clears the list."""
    out = sorted({"/" + os.path.relpath(f, out_root).replace(os.sep, "/") for f in WRITTEN if os.path.isfile(f)})
    del WRITTEN[:]
    return out


def _write_json(real, doc):
    os.makedirs(os.path.dirname(real), exist_ok=True)
    tmp = real + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, separators=(",", ":"))
    os.replace(tmp, real)
    WRITTEN.append(real)


def _copy(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
    WRITTEN.append(dst)


def build_figure_doc(body: G9Body, src_doc, root_id, geometry_id, new_verts, weights, new_rel):
    doc = copy.deepcopy(src_doc)
    doc["asset_info"] = dict(doc.get("asset_info") or {}, id=_url(new_rel), type="figure",
                             modified=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    geo = next(g for g in doc["geometry_library"] if g["id"] == geometry_id)
    geo["vertices"] = {"count": len(new_verts), "values": [[round(float(c), 5) for c in v] for v in new_verts]}
    doc["geometry_library"] = [geo]

    root = copy.deepcopy(next(n for n in src_doc["node_library"] if n["id"] == root_id))
    pres = root.setdefault("presentation", {})
    pres["preferred_base"] = "/Genesis 9"
    root.pop("formulas", None)

    used = set(np.nonzero(weights.sum(0) > 0)[0].tolist())
    parent_of = {b.id: b.parent for b in body.fig.bones}
    keep = set()
    for i in used:
        b = body.bone_ids[i]
        while b and b not in keep:
            keep.add(b)
            b = parent_of.get(b)
    g9_nodes = {n["id"]: n for n in body.doc["node_library"]}
    nodes = [root]
    for b in body.fig.bones:          # parents first
        if b.id not in keep:
            continue
        n = copy.deepcopy(g9_nodes[b.id])
        n.pop("formulas", None)
        n["parent"] = "#" + quote(b.parent if b.parent else root_id, safe="")
        nodes.append(n)
    doc["node_library"] = nodes

    joints = []
    for i in sorted(used):
        col = weights[:, i]
        idx = np.nonzero(col > 0)[0]
        joints.append({"id": body.bone_ids[i], "node": "#" + quote(body.bone_ids[i], safe=""),
                       "node_weights": {"count": int(len(idx)),
                                        "values": [[int(v), round(float(col[v]), 5)] for v in idx]}})
    skin = {"id": "SkinBinding", "name": "SkinBinding", "parent": "#" + quote(geometry_id, safe=""),
            "skin": {"node": "#" + quote(root_id, safe=""), "geometry": "#" + quote(geometry_id, safe=""),
                     "vertex_count": len(new_verts), "joints": joints}}
    doc["modifier_library"] = [skin] + settings_modifiers(src_doc, root_id, geometry_id, new_rel)
    return doc


def settings_modifiers(src_doc, root_id, geometry_id, new_rel):
    """The item's modifiers that are only settings: mesh smoothing, dForce simulation, strand-hair generation and
    line tessellation. They hang on the item's node or geometry, which keep their ids and vertex order, so they
    carry over as they are (references to the old file pointed at the new one). Not the old skin binding nor
    morphs (``convert_morphs`` turns those), nor formulas (they would move the older skeleton's bones)."""
    old = (src_doc.get("asset_info") or {}).get("id") or ""
    own = {root_id, geometry_id}
    out = []
    for m in src_doc.get("modifier_library") or ():
        if "skin" in m or "morph" in m or "channel" in m:
            continue
        parent = m.get("parent")
        if parent and unquote(str(parent).rsplit("#", 1)[-1]) not in own:
            continue                     # another figure's, in a file that holds several
        m = copy.deepcopy(m)
        m.pop("formulas", None)
        if old:
            m = json.loads(json.dumps(m).replace(json.dumps(old)[1:-1], json.dumps(_url(new_rel))[1:-1]))
        out.append(m)
    return out


# -- the item's own morphs ---------------------------------------------------------------
# Correctives of the older figure: pJCM/JCM driven by its joint angles, MCM by its character shapes (a fix for one
# dial on one Genesis 8 character). Neither drive exists on Genesis 9.
CORRECTIVE = ("pjcm", "jcm", "mcm")


def base_morph_ids(body: G9Body, key):
    """Lower-case ids and names of the older base figure's own morphs (cached; empty without that figure in
    the library). An item morph of the same name only follows that body shape, which Genesis 9 does not have."""
    cache = body.__dict__.setdefault("_base_morphs", {})
    if key not in cache:
        ids = set()
        rel = BASE_FIGURES.get(key)
        if rel and body.lib.resolve(rel):
            lib_mod = body.dson.library
            cache_dir = lib_mod.cache_root() if hasattr(lib_mod, "cache_root") else None
            index = body.dson.morphs.build_index(body.lib, rel.rsplit("/", 1)[0] + "/Morphs", cache_dir)
            for e in index["entries"]:
                ids.update((e["id"].lower(), e["name"].lower()))
        cache[key] = ids
    return cache[key]


def new_counts():
    return {"carried": 0, "body": 0, "corrective": 0, "mismatch": 0, "hd": 0, "bone_formulas": 0}


def morph_kind(m, body_ids, n_verts):
    """"carried", or why an item morph is left behind: "body" (named like a morph of the older base figure, so it
    follows that body's shapes), "corrective" (pose or shape correctives of the older figure: pJCM, JCM, MCM),
    "mismatch" (does not fit the item's vertex count)."""
    ident = m["id"].lower()
    if ident in body_ids or str(m.get("name", "")).lower() in body_ids:
        return "body"
    if ident.startswith(CORRECTIVE):
        return "corrective"
    deltas = (m.get("morph") or {}).get("deltas") or {}
    # vertex_count -1: not given (DAZ writes it so on followers it generates); the indices still have to fit
    if deltas.get("count") and (m["morph"].get("vertex_count") not in (None, -1, n_verts)
                                or any(v[0] >= n_verts for v in deltas.get("values") or ())):
        return "mismatch"
    return "carried"


def carry_morph(m, src_path, new_rel, root_id, n_verts, turn, counts):
    """One item morph made over for the new figure: its parent, its deltas passed through ``turn(indices, deltas)``,
    and only the formulas that set a morph's value (those that move a bone of the older skeleton are dropped and
    counted). Returns the new modifier; ``counts["carried"]`` goes up by one."""
    old_url, new_url = _url(src_path), _url(new_rel)
    m = copy.deepcopy(m)
    m["parent"] = f"{new_url}#{quote(root_id, safe='')}"
    deltas = (m.get("morph") or {}).get("deltas") or {}
    values = deltas.get("values") or ()
    if values:
        a = np.asarray(values, dtype=np.float64)
        idx = a[:, 0].astype(np.int64)
        d = turn(idx, a[:, 1:4])
        m["morph"]["vertex_count"] = n_verts
        deltas["values"] = [[int(i), *[round(float(c), 5) for c in v]] for i, v in zip(idx, d)]
        deltas["count"] = len(deltas["values"])
    formulas = []
    for f in m.get("formulas") or ():
        if str(f.get("output", "")).partition("?")[2].split("/")[0] != "value":
            counts["bone_formulas"] += 1         # a joint of the older skeleton
            continue
        f["output"] = f["output"].replace(old_url, new_url)
        for op in f.get("operations") or ():
            if isinstance(op.get("url"), str):
                op["url"] = op["url"].replace(old_url, new_url)
        formulas.append(f)
    if "formulas" in m:
        m["formulas"] = formulas
    counts["carried"] += 1
    return m


def preset_morphs(body, key, preset_rel, preset_doc, inst, geo_id, new_rel, n_verts, turn):
    """Morphs saved inside the preset itself (a dial made with Morph Loader and saved with the outfit) that belong
    to this item: ``({morph id: new modifier}, counts)``, made over the same way as the item's morph files."""
    counts = new_counts()
    own = {inst.node_id, geo_id, inst.id, inst.geometry_inst}
    body_ids = None
    made = {}
    for m in preset_doc.get("modifier_library") or ():
        if "morph" not in m or "id" not in m:
            continue
        path, _, frag = str(m.get("parent") or "").partition("#")
        path = unquote(path)
        if unquote(frag) not in own or (path and path.lower() not in (inst.path.lower(), preset_rel.lower())):
            continue
        if body_ids is None:
            body_ids = base_morph_ids(body, key)
        k = morph_kind(m, body_ids, n_verts)
        if k != "carried":
            counts[k] += 1
            continue
        made[m["id"]] = carry_morph(m, inst.path, new_rel, inst.node_id, n_verts, turn, counts)
    return made, counts


def convert_morphs(lib, dson, body, key, src_path, root_id, new_rel, out_root, n_verts, turn, own_ids=None,
                   wanted=()):
    """Carry an item's own morphs over to its Genesis 9 figure.

    The morph files under ``<item folder>/Morphs`` are written under
    ``<new figure folder>/Morphs`` with the same sub-path, their deltas passed through ``turn(indices, deltas)``
    (how the re-pose turns each vertex; the fit itself only shifts vertices, which leaves deltas as they are).
    Carried: dials the user sees, hidden morphs the preset turns on (``wanted``: a fix the outfit is saved with),
    and the hidden morphs those drive. Not carried: morphs named like a morph of the older base figure (they
    follow that body's shapes), correctives of the older figure, and formulas that move bones.

    ``own_ids``: for an item in a file that holds several figures, the ids its morphs name as their parent
    (its node, geometry, name); the other figures' morphs in the same folder are then left alone.

    Returns ``({source morph rel: {morph id: new rel}}, {"carried": n, "body": n, "corrective": n,
    "mismatch": n, "hd": n, "bone_formulas": n})``.
    """
    src_dir = src_path.rsplit("/", 1)[0]
    morph_dir, new_dir = src_dir + "/Morphs", new_rel.rsplit("/", 1)[0] + "/Morphs"
    counts = new_counts()
    found = []                                   # (rel, real, doc, [morph modifiers of this figure])
    for rel, real in sorted(lib.walk(morph_dir, (".dsf",))):
        try:
            doc = dson.library.read_dson(real)
        except (OSError, ValueError, EOFError):
            continue
        mods = []
        for m in doc.get("modifier_library") or ():
            if not isinstance(m.get("channel"), dict) or "id" not in m:
                continue
            parent = m.get("parent") or ""
            if own_ids and "#" in parent and unquote(parent.split("#", 1)[1]) not in own_ids:
                continue                         # another figure's morph, in a file that holds several
            mods.append(m)
        if mods:
            found.append((rel, real, doc, mods))
    if not found:
        return {}, counts
    body_ids = base_morph_ids(body, key)

    def kind(m):
        return morph_kind(m, body_ids, n_verts)

    def drives(m):
        """ids of the morphs whose value this one's formulas set."""
        out = set()
        for f in m.get("formulas") or ():
            target, _, prop = str(f.get("output", "")).partition("?")
            if prop.split("/")[0] == "value" and "#" in target:
                out.add(unquote(target.rsplit("#", 1)[1]))
        return out

    every = {m["id"]: m for _rel, _real, _doc, mods in found for m in mods}
    keep = {i for i, m in every.items() if (m["channel"].get("visible", True) or i in wanted)
            and kind(m) == "carried"}
    todo = list(keep)
    while todo:                                  # the hidden morphs a kept dial drives
        for target in drives(every[todo.pop()]):
            if target in every and target not in keep and kind(every[target]) == "carried":
                keep.add(target)
                todo.append(target)
    for i, m in every.items():
        if i not in keep and (m["channel"].get("visible", True) or kind(m) != "carried"):
            counts[kind(m)] += 1

    made = {}
    for rel, real, doc, mods in found:
        mods = [m for m in mods if m["id"] in keep]
        if not mods:
            continue
        out_rel = new_dir + rel[len(morph_dir):]
        new_doc = {k: v for k, v in doc.items() if k != "modifier_library"}
        new_doc["asset_info"] = dict(doc.get("asset_info") or {}, id=_url(out_rel),
                                     modified=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        new_mods = []
        for m in mods:
            new_mods.append(carry_morph(m, src_path, new_rel, root_id, n_verts, turn, counts))
            made.setdefault(rel.lower(), {})[m["id"]] = out_rel
        if os.path.isfile(os.path.splitext(real)[0] + ".dhdm"):
            counts["hd"] += 1
        new_doc["modifier_library"] = new_mods
        _write_json(out_path(out_root, out_rel), new_doc)
    return made, counts


def morph_notes(label, counts):
    """Report lines for the morphs of one item: what was left behind, and why."""
    left = []
    if counts["body"]:
        left.append(f"{counts['body']} that follow the older figure's own shapes")
    if counts["corrective"]:
        left.append(f"{counts['corrective']} corrective(s) for the older figure's poses or shapes")
    if counts["mismatch"]:
        left.append(f"{counts['mismatch']} that do not match the item's vertex count")
    out = []
    if left:
        out.append(f"{label}: {counts['carried']} of the item's own morphs carried over; not carried: "
                   + ", ".join(left))
    if counts["hd"]:
        out.append(f"{label}: HD detail (.dhdm) of {counts['hd']} morph file(s) was not carried over")
    if counts["bone_formulas"]:
        out.append(f"{label}: {counts['bone_formulas']} morph formula(s) that move the older skeleton's "
                   f"joints were dropped")
    return out


def build_preset_doc(src_duf, inst_map, new_preset_rel, morph_map=None, src_rel="", own_morphs=None):
    """``inst_map``: scene node id -> (new dsf rel, root id, geometry id, source dsf rel, ids of the settings
    modifiers the new figure keeps). ``morph_map``: what ``convert_morphs`` returned for each of those nodes, so
    the dials the preset sets stay set (``src_rel``: the preset's own path, for references into itself).
    ``own_morphs``: the morphs saved inside the preset that were carried over, made over (``preset_morphs``).

    A modifier names its figure by the scene node or by that node's geometry instance. Kept: the skin binding
    (pointed at the new figure's), the item's carried dials, the new figure's settings modifiers (mesh smoothing,
    dForce, strand hair) and the preset's own settings modifiers (smoothing, dForce surface settings)."""
    doc = copy.deepcopy(src_duf)
    doc["asset_info"] = dict(doc.get("asset_info") or {}, id=_url(new_preset_rel),
                             modified=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    scene = doc.setdefault("scene", {})
    own_morphs = own_morphs or {}
    nodes, owner = [], {}
    for n in scene.get("nodes") or ():
        m = inst_map.get(n.get("id"))
        if not m:
            continue                   # old-skeleton bone nodes and anything not converted
        rel, root_id, geo_id = m[:3]
        owner[n["id"]] = n["id"]
        n["url"] = _url(rel, root_id)
        for g in n.get("geometries") or ():
            g["url"] = _url(rel, geo_id)
            if g.get("id"):
                owner.setdefault(g["id"], n["id"])
        if not n.get("conform_target"):
            n["conform_target"] = "name://@selection:"
            n["parent"] = "name://@selection:"
        nodes.append(n)
    scene["nodes"] = nodes
    library = {m.get("id"): m for m in doc.get("modifier_library") or ()}
    used = set()                       # ids of the preset's own modifiers still in use
    mods = []
    for m in scene.get("modifiers") or ():
        node = owner.get(unquote((m.get("parent") or "").lstrip("#")))
        if not node:
            continue
        rel, _root, _geo, src_fig, kept = inst_map[node]
        path, _, frag = (m.get("url") or "").partition("#")
        path, frag = unquote(path), unquote(frag)
        if not path or path.lower() == src_rel.lower():
            own = library.get(frag)    # one of the preset's own modifiers
            if own is None:
                continue
            if "skin" in own:
                m["url"] = _url(rel, "SkinBinding")
            elif "morph" in own or "channel" in own:
                if frag not in own_morphs:
                    continue           # a dial that follows the older figure, or a corrective of it
                used.add(frag)
            else:
                used.add(frag)         # settings
            mods.append(m)
            continue
        if "SkinBinding" in frag:
            m["url"] = _url(rel, "SkinBinding")
            mods.append(m)
            continue
        if path.lower() == src_fig.lower():
            if frag in kept:           # a settings modifier of the item's figure file
                m["url"] = _url(rel, frag)
                mods.append(m)
            continue
        # a dial of the item: kept when its morph was carried over (the others no longer apply)
        new = ((morph_map or {}).get(node) or {}).get(path.lower(), {}).get(frag)
        if new:
            m["url"] = _url(new, frag)
            mods.append(m)
    scene["modifiers"] = mods
    if "modifier_library" in doc:
        new_of = {v[3].lower(): v[0] for v in inst_map.values()}
        lib_out = []
        for m in doc["modifier_library"]:
            if m.get("id") not in used:
                continue
            m = own_morphs.get(m["id"], m)
            path, _, frag = str(m.get("parent") or "").partition("#")
            if path and unquote(path).lower() in new_of:
                m["parent"] = _url(new_of[unquote(path).lower()], unquote(frag))
            lib_out.append(m)
        doc["modifier_library"] = lib_out
    return doc


# -- driver --------------------------------------------------------------------------
def g9_preset_path(preset_rel):
    """``/People/Genesis 8 Female/Clothing/X/Y.duf`` -> ``/People/Genesis 9/Clothing/X/Y.duf``."""
    parts = preset_rel.strip("/").split("/")
    if len(parts) > 2 and parts[0].lower() == "people":
        return "/" + "/".join(["People", "Genesis 9"] + parts[2:])
    return "/" + "/".join(["People", "Genesis 9", "Converted"] + parts)


def convert_preset(lib, dson, body, preset_rel, out_root, overwrite=False):
    """Convert one wearable preset. Returns a report dict; raises ``Skip`` when not applicable."""
    scene = dson.scene.parse_scene(lib, preset_rel)
    def is_follower(f):
        if not f.path:
            return False
        # Genesis 1 era presets do not record what they conform to; the figure file still
        # says it is a follower (presentation type "Follower/Wardrobe/...").
        try:
            nodes = lib.load(f.path).get("node_library", ())
        except (FileNotFoundError, ValueError):
            return False
        node = next((n for n in nodes if n.get("id") == f.node_id), {})
        return str((node.get("presentation") or {}).get("type", "")).startswith("Follower")

    wearables = [f for f in scene.figures if f.path and (f.conform_target or is_follower(f))]
    if not wearables:
        raise Skip("not a fitted item (nothing conforms to a figure)")
    new_preset_rel = g9_preset_path(preset_rel)
    new_preset_real = out_path(out_root, new_preset_rel)
    if os.path.exists(new_preset_real) and not overwrite:
        raise Skip("already converted")

    report = {"source": preset_rel, "preset": new_preset_rel, "items": [], "warnings": []}
    inst_map, morph_map, own_morphs = {}, {}, {}
    preset_doc = lib.load(preset_rel)
    for inst in wearables:
        src_doc = lib.load(inst.path)
        root = next((n for n in src_doc.get("node_library", ()) if n.get("id") == inst.node_id), None)
        if root is None:
            report["warnings"].append(f"{inst.label}: figure node not found in {inst.path}")
            continue
        key = detect_generation(root, preset_rel)
        fig = dson.figure.load_figure(lib, inst.path, inst.node_id, inst.geometry_id)
        if not fig.verts:
            report["warnings"].append(f"{inst.label}: no geometry")
            continue
        geo_id = inst.geometry_id or src_doc["geometry_library"][0]["id"]
        # Bring the item into Genesis 9's rest pose first, and keep that only if it really
        # lands closer to the cloned body than the untouched item does.
        src_verts = np.asarray(fig.verts, dtype=np.float64)
        rest = src_verts
        skin = source_weights(src_doc, inst.geometry_id)
        posed, angle, pose_info = repose(body, key, fig.bones, skin, src_verts)
        tree = body.clone(key)[1]
        gap_raw = _mean_gap(tree, src_verts)
        reposed = False
        if angle >= MIN_REPOSE_DEG and _mean_gap(tree, posed) < gap_raw:
            src_verts, reposed = posed, True
        new_verts, weights, stats = fit_vertices(body, key, src_verts, fig.polys)
        stats["reposed"] = reposed
        stats["rest_pose_rotation_deg"] = round(angle, 1)
        stats["rest_pose_method"] = pose_info.get("method")
        stats["gap_unposed_cm"] = round(gap_raw, 3)
        d, name = inst.path.rsplit("/", 1)
        new_rel = f"{d}/Genesis 9/{name[:-4]}_G9.dsf"
        doc = build_figure_doc(body, src_doc, inst.node_id, geo_id, new_verts, weights, new_rel)
        _write_json(out_path(out_root, new_rel), doc)
        inst_map[inst.id] = (new_rel, inst.node_id, geo_id, inst.path,
                             {m["id"] for m in doc["modifier_library"][1:] if "id" in m})
        own_bones = sum(1 for n in src_doc["node_library"] if n.get("type") == "bone")
        if stats["gap_before_cm"]["mean"] > POOR_FIT_CM:
            # The source does not sit on the cloned body, usually because the older figure's
            # rest pose differs (T-pose arms on Genesis 1/2/3), so the result is unreliable.
            stats["fit"] = "poor"
            report["warnings"].append(
                f"{inst.label}: poor fit, source is {stats['gap_before_cm']['mean']} cm from the body on average")
        def turn(idx, deltas, reposed=reposed, rest=rest, skin=skin, posed=posed, bones=fig.bones, key=key):
            """Deltas of the item at rest -> deltas of the re-posed item: the difference the re-pose makes of
            them (it is linear in the vertex positions)."""
            if not reposed:
                return deltas
            moved = rest.copy()
            moved[idx] += deltas
            return (repose(body, key, bones, skin, moved)[0] - posed)[idx]

        several = sum(1 for n in src_doc.get("node_library") or () if n.get("type") == "figure") > 1
        own_ids = {inst.node_id, geo_id, root.get("name"), inst.id} if several else None
        wanted = {k for k, v in (scene.morph_values.get(inst.id) or {}).items() if v}
        made, counts = convert_morphs(lib, dson, body, key, inst.path, inst.node_id, new_rel, out_root,
                                      len(new_verts), turn, own_ids, wanted)
        morph_map[inst.id] = made
        saved, saved_counts = preset_morphs(body, key, preset_rel, preset_doc, inst, geo_id, new_rel,
                                            len(new_verts), turn)
        own_morphs.update(saved)
        for k, v in saved_counts.items():
            counts[k] += v
        stats["morphs"] = counts["carried"]
        report["warnings"].extend(morph_notes(inst.label, counts))
        report["items"].append(dict(stats, label=inst.label, source_base=key, figure=new_rel,
                                    source_bones=own_bones))
    if not inst_map:
        raise Skip("nothing convertible in this preset")
    _write_json(new_preset_real, build_preset_doc(preset_doc, inst_map, new_preset_rel, morph_map,
                                                  preset_rel, own_morphs))

    # Thumbnails travel with the preset.
    src_real = lib.resolve(preset_rel)
    for ext in (".png", ".tip.png", ".duf.png"):
        thumb = (src_real[:-4] + ext) if ext != ".duf.png" else src_real + ".png"
        if os.path.isfile(thumb):
            dst = new_preset_real[:-4] + ext if ext != ".duf.png" else new_preset_real + ".png"
            _copy(thumb, dst)
    return report


def mirror_companions(lib, dson, src_dir_rel, out_root):
    """Copy the material presets and thumbnails that sit beside converted wearables."""
    copied = 0
    src_dir = lib.resolve(src_dir_rel)
    if not src_dir:
        return 0
    dst_dir = out_path(out_root, g9_preset_path(src_dir_rel + "/x"))[:-2]
    for d, _dirs, files in os.walk(src_dir):
        for n in files:
            real = os.path.join(d, n)
            target = os.path.join(dst_dir, os.path.relpath(real, src_dir))
            if os.path.exists(target):
                continue
            low = n.lower()
            if low.endswith(".duf"):
                if not dson.scene.asset_type(real).startswith("preset_"):
                    continue           # wearables are converted, not copied
            elif not low.endswith((".png", ".jpg")):
                continue
            stem = real[:-4] if low.endswith(".png") else None
            if stem and not os.path.isfile(stem + ".duf") and not os.path.isfile(real[:-8] + ".duf") \
                    and os.path.isfile(os.path.join(os.path.dirname(target), os.path.basename(stem) + ".duf")):
                continue
            _copy(real, target)
            copied += 1
    return copied
