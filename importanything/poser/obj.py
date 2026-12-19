"""Read Wavefront ``.obj`` geometry as Poser uses it (``.obz`` = gzip). Stdlib only."""
from __future__ import annotations

import gzip
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class ObjMesh:
    vertices: List[tuple] = field(default_factory=list)       # (x, y, z), file units
    uvs: List[tuple] = field(default_factory=list)            # (u, v)
    faces: List[List[int]] = field(default_factory=list)      # vertex indices, 0-based
    face_uvs: List[Optional[List[int]]] = field(default_factory=list)   # uv indices per corner, or None
    face_group: List[int] = field(default_factory=list)       # index into ``groups``
    face_material: List[int] = field(default_factory=list)    # index into ``materials``
    groups: List[str] = field(default_factory=list)           # ``g`` names in order of first use
    materials: List[str] = field(default_factory=list)        # ``usemtl`` names in order of first use
    warnings: List[str] = field(default_factory=list)

    def group_vertices(self, name: str) -> List[int]:
        """Vertices used by one group, ascending: the order Poser numbers an actor's morph deltas in."""
        if name not in self.groups:
            return []
        gi = self.groups.index(name)
        seen = set()
        for f, g in zip(self.faces, self.face_group):
            if g == gi:
                seen.update(f)
        return sorted(seen)


def read_obj(path) -> ObjMesh:
    with open(path, "rb") as f:
        data = f.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return parse_obj(data.decode("latin-1").splitlines())


def parse_obj(lines) -> ObjMesh:
    m = ObjMesh()
    group_index, material_index = {}, {}
    group = material = None            # resolved lazily so unused names are not listed
    bad = 0

    def index_of(table, names, name):
        i = table.get(name)
        if i is None:
            i = table[name] = len(names)
            names.append(name)
        return i

    for line in lines:
        if not line:
            continue
        c = line[0]
        if c == "v":
            t = line.split()
            if t[0] == "v":
                try:
                    m.vertices.append((float(t[1]), float(t[2]), float(t[3])))
                except (IndexError, ValueError):
                    m.vertices.append((0.0, 0.0, 0.0))
                    bad += 1
            elif t[0] == "vt":
                try:
                    m.uvs.append((float(t[1]), float(t[2]) if len(t) > 2 else 0.0))
                except (IndexError, ValueError):
                    m.uvs.append((0.0, 0.0))
                    bad += 1
        elif c == "f":
            t = line.split()
            if t[0] != "f" or len(t) < 4:
                continue
            vi, ti, has_uv = [], [], True
            nv, nt = len(m.vertices), len(m.uvs)
            try:
                for corner in t[1:]:
                    parts = corner.split("/")
                    a = int(parts[0])
                    a = a - 1 if a > 0 else nv + a
                    if not 0 <= a < nv:
                        raise ValueError
                    vi.append(a)
                    if len(parts) > 1 and parts[1]:
                        b = int(parts[1])
                        b = b - 1 if b > 0 else nt + b
                        if not 0 <= b < nt:
                            raise ValueError
                        ti.append(b)
                    else:
                        has_uv = False
            except ValueError:
                bad += 1
                continue
            m.faces.append(vi)
            m.face_uvs.append(ti if has_uv else None)
            m.face_group.append(index_of(group_index, m.groups, group or "default"))
            m.face_material.append(index_of(material_index, m.materials, material or "default"))
        elif c == "g":
            t = line.split()
            if t[0] == "g":
                group = t[1] if len(t) > 1 else None
        elif c == "u":
            t = line.split(None, 1)
            if t[0] == "usemtl":
                material = t[1].strip() if len(t) > 1 else None
    if bad:
        m.warnings.append(f"{bad} malformed OBJ line(s) ignored")
    return m


def polygons(mesh: ObjMesh):
    """Polygons (triangles and quads only) with their group, material and UV indices."""
    polys, groups, mats, uvs = [], [], [], []
    for f, t, g, m in zip(mesh.faces, mesh.face_uvs, mesh.face_group, mesh.face_material):
        if len(f) <= 4:
            parts = [(f, t)]
        else:                             # DSON polygons have three or four corners
            parts = [([f[0], f[i], f[i + 1]], [t[0], t[i], t[i + 1]] if t else None) for i in range(1, len(f) - 1)]
        for pf, pt in parts:
            polys.append(pf)
            uvs.append(pt)
            groups.append(g)
            mats.append(m)
    return polys, groups, mats, uvs


def uv_set(mesh: ObjMesh, polys, poly_uvs, flip_v=False):
    """DSON UV set data: one UV per vertex plus ``[polygon, vertex, uv]`` overrides at seams."""
    nv = len(mesh.vertices)
    default = [-1] * nv                   # OBJ vt index used as the vertex's own UV
    extra = {}                            # (vertex, vt) -> index in the appended part
    values = [[0.0, 0.0] for _ in range(nv)]
    overrides = []

    def uv(i):
        u, v = mesh.uvs[i]
        return [round(u, 6), round(1.0 - v if flip_v else v, 6)]

    for pi, (poly, tex) in enumerate(zip(polys, poly_uvs)):
        if not tex:
            continue
        for v, t in zip(poly, tex):
            if default[v] < 0:
                default[v] = t
                values[v] = uv(t)
            elif default[v] != t and mesh.uvs[default[v]] != mesh.uvs[t]:
                at = extra.get((v, t))
                if at is None:
                    at = extra[(v, t)] = len(values)
                    values.append(uv(t))
                overrides.append([pi, v, at])
    return values, overrides
