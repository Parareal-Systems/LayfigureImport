"""Loose 3D models (Wavefront ``.obj`` + ``.mtl`` + texture images) as DSON props. Stdlib only.

A model exported by a modelling tool or a generator (Meshy, Blender, a scanner app) is not DAZ or
Poser content: an ``.obj`` with its material file and images in one folder, no library structure.
Left as it is, a DSON reader cannot load it. ``convert_model`` writes what makes it a prop:

* ``data/<vendor>/<product>/<item>/<item>.dsf`` - the geometry (polygon groups from the ``g``
  lines, surfaces from ``usemtl``) and its node
* ``data/<vendor>/<product>/<item>/UV Sets/<vendor>/Base/default.dsf`` - the UVs
* ``Props/<vendor>/<product>/<item>.duf`` - a prop preset with one material per surface
* the textures, to go under ``Runtime/Textures/<vendor>/<product>/``

The two geometry files are gzip-compressed JSON (generated models run to millions of polygons).

Size and place: an ``.obj`` has no unit. ``scale`` is centimetres per file unit (default 100: the
file is in metres, which is what Blender and most generators write). The up axis is taken to be Y,
as DSON has it. With ``ground`` the model is lifted so its lowest point is on the floor and centred
over the origin, where a prop belongs; generators centre their models on the origin instead.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

from .constants import IMAGE_EXTS, ext_of
from .extract import sanitize_component
from .poser import obj as obj_reader

AUTHOR = "Layfigure Import"
DEFAULT_SCALE = 100.0
# PBR maps a generator writes beside the colour map without naming them in the .mtl:
# <texture stem>_<suffix>.<ext> -> the surface channel it belongs on
SIBLING_MAPS = (("normal", "normal"), ("roughness", "roughness"), ("metallic", "metallic"),
                ("metalness", "metallic"), ("emissive", "emission"), ("emission", "emission"))
_MESHY = re.compile(r"^meshy[_ ]ai[_ ]+", re.I)
_MESHY_TAIL = re.compile(r"[_ ]\d{6,}([_ ](texture|obj|fbx|glb|model))*$", re.I)
_EXPORT_TAIL = re.compile(r"([_ ](texture|obj))+$", re.I)


class ModelError(Exception):
    """The model cannot be converted; the message says why."""


def _url(path: str, frag: Optional[str] = None) -> str:
    return quote(path, safe="/") + (("#" + quote(frag, safe="")) if frag else "")


def _clean(name: str) -> str:
    out = "".join(c if c.isalnum() or c in " _-.()!" else "_" for c in name).strip(" .")
    return sanitize_component(out or "model")


def naming(stem: str) -> Tuple[str, str]:
    """``(vendor, label)`` for a model file name: "Meshy_AI_Stone_Idol_0906203232_texture" is
    ("Meshy", "Stone Idol"); any other name is ("Models", the name with spaces for underscores)."""
    vendor = "Models"
    name = stem
    if _MESHY.match(name):
        vendor = "Meshy"
        name = _MESHY_TAIL.sub("", _MESHY.sub("", name))
    else:
        name = _EXPORT_TAIL.sub("", name)
    label = " ".join(name.replace("_", " ").split())
    return vendor, label or stem


# --------------------------------------------------------------------------
# .mtl
# --------------------------------------------------------------------------

_MAP_KEYS = {"map_kd": "diffuse", "map_d": "opacity", "map_bump": "bump", "bump": "bump",
             "norm": "normal", "map_kn": "normal", "map_pr": "roughness", "map_pm": "metallic",
             "map_ke": "emission"}
_MAP_OPTIONS = {"-bm": 1, "-blendu": 1, "-blendv": 1, "-boost": 1, "-cc": 1, "-clamp": 1, "-imfchan": 1,
                "-mm": 2, "-o": 3, "-s": 3, "-t": 3, "-texres": 1, "-type": 1}


def _map_ref(rest: str) -> Tuple[str, Optional[float]]:
    """The file name of a map statement (it may hold spaces) and its ``-bm`` bump multiplier."""
    tokens = rest.split()
    bump = None
    i = 0
    while i < len(tokens) and tokens[i].lower() in _MAP_OPTIONS:
        n = _MAP_OPTIONS[tokens[i].lower()]
        if tokens[i].lower() == "-bm" and i + 1 < len(tokens):
            try:
                bump = float(tokens[i + 1])
            except ValueError:
                pass
        i += 1 + n
    return " ".join(tokens[i:]), bump


def read_mtl(path) -> Dict[str, dict]:
    """``{material name: {"kd": (r, g, b), "opacity": f, "maps": {slot: file reference}, ...}}``."""
    out: Dict[str, dict] = {}
    cur = None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, rest = line.partition(" ")
        key, rest = key.lower(), rest.strip()
        if key == "newmtl":
            cur = out.setdefault(rest, {"maps": {}})
            continue
        if cur is None:
            continue
        try:
            if key == "kd":
                cur["kd"] = tuple(float(x) for x in rest.split()[:3])
            elif key == "ke":
                cur["ke"] = tuple(float(x) for x in rest.split()[:3])
            elif key == "d":
                cur["opacity"] = float(rest.split()[0])
            elif key == "tr":
                cur["opacity"] = 1.0 - float(rest.split()[0])
            elif key == "pr":
                cur["roughness"] = float(rest.split()[0])
            elif key == "pm":
                cur["metallic"] = float(rest.split()[0])
            elif key in _MAP_KEYS:
                ref, bump = _map_ref(rest)
                if ref:
                    cur["maps"].setdefault(_MAP_KEYS[key], ref)
                    if bump is not None:
                        cur["bump_strength"] = bump
        except (ValueError, IndexError):
            continue
    return out


def _find_file(folder: str, ref: str) -> Optional[str]:
    """A file a material names, looked for beside the model: as written, then by name alone
    (exports keep absolute paths of the machine they were made on), ignoring case."""
    ref = ref.replace("\\", "/")
    cands = [ref, os.path.basename(ref)]
    for cand in cands:
        full = os.path.normpath(os.path.join(folder, cand))
        if os.path.isabs(cand) or not (full + os.sep).startswith(os.path.normpath(folder) + os.sep):
            continue                                   # only files of the bundle
        if os.path.isfile(full):
            return full
    low = os.path.basename(ref).lower()
    for dirpath, _dirs, files in os.walk(folder):
        for f in files:
            if f.lower() == low:
                return os.path.join(dirpath, f)
    return None


def _sibling_maps(texture: str) -> Dict[str, str]:
    """PBR maps lying beside a colour map: ``{slot: path}``."""
    folder, name = os.path.split(texture)
    stem, _ext = os.path.splitext(name)
    stem = re.sub(r"[_-](base[_-]?color|albedo|diffuse|color|texture)$", "", stem, flags=re.I) or stem
    out: Dict[str, str] = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for f in names:
        base, ext = os.path.splitext(f)
        if ext.lower() not in IMAGE_EXTS or not base.lower().startswith(stem.lower()):
            continue
        tail = base[len(stem):].lower().lstrip("_-")
        for suffix, slot in SIBLING_MAPS:
            if tail == suffix:
                out.setdefault(slot, os.path.join(folder, f))
    return out


# --------------------------------------------------------------------------
# DSON documents
# --------------------------------------------------------------------------

def _asset_info(rel: str, kind: str) -> dict:
    return {"id": _url(rel), "type": kind, "contributor": {"author": AUTHOR, "email": "", "website": ""},
            "revision": "1.0", "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def _write_json(path: str, doc: dict, compress: bool = False) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if compress:
        with gzip.open(path, "wt", encoding="utf-8", compresslevel=3) as fh:
            json.dump(doc, fh, separators=(",", ":"))
    else:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, separators=(",", ":"))


def _surface(name: str, mat: dict, images: Dict[str, str], geo_id: str, uv_rel: Optional[str]) -> dict:
    """A scene material entry. ``images``: slot -> library path of the map."""
    def url(slot):
        return _url(images[slot]) if slot in images else None

    color = [1.0, 1.0, 1.0] if "diffuse" in images else list(mat.get("kd") or (0.8, 0.8, 0.8))
    diffuse = {"id": "diffuse", "type": "color", "name": "Diffuse Color", "current_value": color}
    if url("diffuse"):
        diffuse["image_file"] = url("diffuse")
    entry = {"id": name + "-1", "geometry": "#" + quote(geo_id, safe=""), "groups": [name],
             "diffuse": {"channel": diffuse, "group": "/Diffuse"}}
    extra: List[dict] = []
    opacity = float(mat.get("opacity", 1.0))
    if opacity < 0.999 or url("opacity"):
        ch = {"id": "transparency", "type": "float", "name": "Opacity Strength",
              "current_value": round(opacity, 4)}
        if url("opacity"):
            ch["image_file"] = url("opacity")
        entry["transparency"] = {"channel": ch, "group": "/Opacity"}
        extra.append({"channel": dict(ch, id="Cutout Opacity", name="Cutout Opacity")})
    if url("bump"):
        entry["bump"] = {"channel": {"id": "bump", "type": "float", "name": "Bump Strength",
                                     "current_value": round(float(mat.get("bump_strength", 1.0)), 5),
                                     "image_file": url("bump")}, "group": "/Bump"}
    if url("normal"):
        extra.append({"channel": {"id": "Normal Map", "type": "float", "name": "Normal Map",
                                  "current_value": 1.0, "image_file": url("normal")}})
    for slot, ident in (("roughness", "Glossy Roughness"), ("metallic", "Metallic Weight")):
        if url(slot) or slot in mat:
            ch = {"id": ident, "type": "float", "name": ident,
                  "current_value": 1.0 if url(slot) else round(float(mat[slot]), 4)}
            if url(slot):
                ch["image_file"] = url(slot)
            extra.append({"channel": ch})
    ke = mat.get("ke")
    if url("emission") or (ke and max(ke) > 0):
        ch = {"id": "Emission Color", "type": "color", "name": "Emission Color",
              "current_value": [1.0, 1.0, 1.0] if url("emission") else list(ke)}
        if url("emission"):
            ch["image_file"] = url("emission")
        extra.append({"channel": ch})
    if extra:
        entry["extra"] = [{"type": "studio_material_channels", "version": "4.0.0.0", "channels": extra}]
    if uv_rel:
        entry["uv_set"] = _url(uv_rel, "default")
    return entry


def convert_model(obj_path, out_dir, *, scale: float = DEFAULT_SCALE, ground: bool = True,
                  name: Optional[str] = None) -> dict:
    """Convert one ``.obj`` (with the ``.mtl`` it names and their images) to a DSON prop.

    The DSON files are written under ``out_dir`` at their library-relative paths. Returns::

        {"label": ..., "vendor": ..., "preset": "Props/...duf",
         "files": [(source path, library-relative path)],   # generated files and the textures
         "consumed": [source paths this replaces: the .obj, its .mtl, the textures],
         "vertices": n, "polygons": n, "size_cm": [x, y, z], "scale": cm per file unit,
         "moved_cm": [x, y, z] (how far ``ground`` moved it), "notes": [...]}

    Raises ``ModelError`` for a file without polygons.
    """
    obj_path = str(obj_path)
    folder = os.path.dirname(obj_path)
    stem = os.path.splitext(os.path.basename(obj_path))[0]
    vendor, label = naming(name or stem)
    item = _clean(label)
    try:
        mesh = obj_reader.read_obj(obj_path)
    except (OSError, EOFError, MemoryError) as exc:
        raise ModelError("cannot read %s: %s" % (os.path.basename(obj_path), exc))
    if not mesh.vertices or not mesh.faces:
        raise ModelError("no polygons in %s" % os.path.basename(obj_path))
    notes = list(mesh.warnings)

    # ---- vertices: centimetres, on the floor over the origin -------------
    lo = [min(v[k] for v in mesh.vertices) * scale for k in range(3)]
    hi = [max(v[k] for v in mesh.vertices) * scale for k in range(3)]
    move = [-(lo[0] + hi[0]) / 2.0, -lo[1], -(lo[2] + hi[2]) / 2.0] if ground else [0.0, 0.0, 0.0]
    verts = [[round(v[0] * scale + move[0], 4), round(v[1] * scale + move[1], 4),
              round(v[2] * scale + move[2], 4)] for v in mesh.vertices]
    size = [round(h - l, 2) for h, l in zip(hi, lo)]

    data_dir = "data/%s/%s/%s" % (vendor, item, item)
    figure_rel = "/%s/%s.dsf" % (data_dir, item)
    uv_rel = "/%s/UV Sets/%s/Base/default.dsf" % (data_dir, vendor)
    preset_rel = "/Props/%s/%s/%s.duf" % (vendor, item, item)
    texture_dir = "Runtime/Textures/%s/%s" % (vendor, item)
    root_id = geo_id = item
    files: List[Tuple[str, str]] = []

    def out(rel: str) -> str:
        real = os.path.join(str(out_dir), *rel.strip("/").split("/"))
        files.append((real, rel.strip("/")))
        return real

    # ---- UV set -----------------------------------------------------------
    has_uv = any(mesh.face_uvs)
    if has_uv:
        values, overrides = obj_reader.uv_set(mesh, mesh.faces, mesh.face_uvs)
        _write_json(out(uv_rel), {
            "file_version": "0.6.0.0", "asset_info": _asset_info(uv_rel, "uv_set"),
            "uv_set_library": [{"id": "default", "name": "default", "label": "Default UVs",
                                "vertex_count": len(verts),
                                "uvs": {"count": len(values), "values": values},
                                "polygon_vertex_indices": overrides}]}, compress=True)
        del values, overrides
    else:
        notes.append("the model has no UVs: its surfaces get their plain colour, maps are not used")

    # ---- geometry ----------------------------------------------------------
    geo = {
        "id": geo_id, "name": geo_id, "type": "polygon_mesh",
        "vertices": {"count": len(verts), "values": verts},
        "polygon_groups": {"count": len(mesh.groups), "values": list(mesh.groups)},
        "polygon_material_groups": {"count": len(mesh.materials), "values": list(mesh.materials)},
        "polylist": {"count": len(mesh.faces),
                     "values": [[g, m] + p for p, g, m in zip(mesh.faces, mesh.face_group, mesh.face_material)]},
    }
    if has_uv:
        geo["default_uv_set"] = _url(uv_rel, "default")
    node = {"id": root_id, "name": root_id, "type": "node", "label": label, "rotation_order": "YXZ",
            "inherits_scale": True,
            "presentation": {"type": "Prop", "label": "", "description": "", "icon_large": "",
                             "preferred_base": ""}}
    _write_json(out(figure_rel), {
        "file_version": "0.6.0.0", "asset_info": _asset_info(figure_rel, "prop"),
        "geometry_library": [geo], "node_library": [node], "modifier_library": []}, compress=True)
    n_polys, n_verts = len(mesh.faces), len(verts)
    surfaces = list(mesh.materials)
    del geo, verts, mesh

    # ---- materials and their textures ---------------------------------------
    consumed = [obj_path]
    described: Dict[str, dict] = {}
    for f in sorted(os.listdir(folder)):
        if ext_of(f) == ".mtl":
            described.update(read_mtl(os.path.join(folder, f)))
            consumed.append(os.path.join(folder, f))
    placed: Dict[str, str] = {}                        # source image -> library path

    def place(src: str) -> str:
        if src not in placed:
            placed[src] = "%s/%s" % (texture_dir, sanitize_component(os.path.basename(src)))
            files.append((src, placed[src]))
            consumed.append(src)
        return "/" + placed[src]

    materials = []
    for surface in surfaces:
        mat = described.get(surface)
        if mat is None:
            notes.append("surface '%s' is not described in a .mtl file; left plain" % surface)
            mat = {"maps": {}}
        images: Dict[str, str] = {}
        for slot, ref in mat["maps"].items():
            src = _find_file(folder, ref)
            if src is None:
                notes.append("%s: %s map not found: %s" % (surface, slot, ref))
            elif has_uv:
                images[slot] = place(src)
        if has_uv and "diffuse" in mat["maps"] and _find_file(folder, mat["maps"]["diffuse"]):
            for slot, src in _sibling_maps(_find_file(folder, mat["maps"]["diffuse"])).items():
                if slot not in images:
                    images[slot] = place(src)
        materials.append(_surface(surface, mat, images, geo_id, uv_rel if has_uv else None))

    # ---- preset --------------------------------------------------------------
    scene_node = {"id": root_id, "url": _url(figure_rel, root_id), "name": root_id, "label": label,
                  "geometries": [{"id": geo_id, "url": _url(figure_rel, geo_id), "name": geo_id,
                                  "label": "shape", "type": "polygon_mesh"}],
                  "preview": {"type": "prop"}}
    _write_json(out(preset_rel), {"file_version": "0.6.0.0", "asset_info": _asset_info(preset_rel, "prop"),
                                  "scene": {"nodes": [scene_node], "materials": materials}})
    return {"label": label, "vendor": vendor, "preset": preset_rel.strip("/"), "files": files,
            "consumed": consumed, "vertices": n_verts, "polygons": n_polys, "size_cm": size, "scale": scale,
            "moved_cm": [round(m, 2) for m in move], "textures": len(placed), "notes": notes}

