"""Read Poser library files: ``.cr2`` (figure), ``.pp2`` (prop), ``.pz2`` (pose / material pose).

Stdlib only, no ``bpy``. The compressed variants (``.crz`` / ``.ppz`` / ``.p2z``) are the same
text gzip-compressed and are detected by their magic bytes, whatever the extension.

The format is line oriented: a statement is a keyword followed by arguments, and a statement
followed by a line holding only ``{`` opens a block that ends at the matching ``}``. Nothing
else is reliable. Indentation varies from file to file, so only the brace depth is used;
text is Latin-1 (node names in localised Poser versions are not ASCII); actor names may hold
spaces and carry a figure number suffix (``GoalCenterOfMass 1:3``); a few statements continue
on the following line(s) (``addChild``/``weld`` name their parent there).

What is extracted is what a converter needs: the geometry reference(s), the actors with their
joint centres, the hierarchy, materials with their texture maps, and morph targets as
metadata (the deltas themselves are skipped).
"""
from __future__ import annotations

import gzip
import os
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

POSER_EXTENSIONS = (".cr2", ".crz", ".pp2", ".ppz", ".pz2", ".p2z", ".hr2", ".hrz")
#: Top-level blocks that describe one element of a figure or scene.
ACTOR_KINDS = frozenset((
    "actor", "prop", "controlProp", "hairProp", "baseProp", "magnetDeformerProp", "sphereZoneProp",
    "curveProp", "waveDeformerProp", "coneForceFieldProp", "uniformForceFieldProp", "light", "camera"))
_MAP_KEYS = {"textureMap": "diffuse", "bumpMap": "bump", "transparencyMap": "transparency",
             "reflectionMap": "reflection"}
_TRANSFORMS = {"translateX": "tx", "translateY": "ty", "translateZ": "tz",
               "rotateX": "rx", "rotateY": "ry", "rotateZ": "rz",
               "scale": "s", "propagatingScale": "s", "scaleX": "sx", "scaleY": "sy", "scaleZ": "sz"}


@dataclass
class Morph:
    """A ``targetGeom`` channel. Delta indices are local to the actor's own geometry group."""
    name: str
    actor: str
    deltas: int = 0          # vertices that actually move ("indexes")
    vertices: int = 0        # vertices of the actor's group ("numbDeltas")


@dataclass
class Actor:
    kind: str                # actor, prop, controlProp, ...
    name: str                # without the figure number suffix
    full_name: str           # as written, e.g. "hip:3"
    parent: Optional[str] = None
    origin: Optional[Tuple[float, float, float]] = None       # joint centre, Poser units
    end_point: Optional[Tuple[float, float, float]] = None
    orientation: Optional[Tuple[float, float, float]] = None
    geom_group: Optional[str] = None      # OBJ ``g`` group holding this actor's faces
    geometry: Optional[str] = None        # ``objFileGeom`` reference (props), as written
    smart_parent: Optional[str] = None
    conforming_target: Optional[str] = None
    inline_geometry: bool = False         # ``geomCustom``: the mesh is embedded in the file
    rotation_order: str = ""              # order the rotate channels are listed in, e.g. "YXZ"
    transform: Dict[str, float] = field(default_factory=dict)   # frame 0 of tx..tz, rx..rz, s, sx..sz
    morphs: List[Morph] = field(default_factory=list)
    joint_zones: int = 0                  # ``sphereMatsRaw`` falloff zones (old-style rigging)


@dataclass
class Material:
    name: str
    owner: Optional[str] = None           # actor it sits in (props); None for the figure
    kd: Optional[Tuple[float, float, float]] = None       # diffuse colour as written (KdColor)
    color: Optional[Tuple[float, float, float]] = None    # flat stand-in for the shader's diffuse look
    procedural: bool = False              # the look comes from shader nodes, ``color`` is a guess
    transparency: float = 0.0             # 0 opaque .. 1 invisible
    bump_strength: Optional[float] = None
    maps: Dict[str, str] = field(default_factory=dict)    # diffuse/bump/transparency/reflection -> reference
    nodes: List[str] = field(default_factory=list)        # shader node types, for diagnostics


@dataclass
class PoserFile:
    path: str
    kind: str                             # cr2, pp2, pz2, hr2
    compressed: bool = False
    version: Optional[str] = None
    figure_name: Optional[str] = None
    geometry: List[str] = field(default_factory=list)     # references as written, no duplicates
    actors: List[Actor] = field(default_factory=list)
    materials: List[Material] = field(default_factory=list)
    children: List[Tuple[str, str]] = field(default_factory=list)   # (child, parent) from the figure block
    welds: List[Tuple[str, str]] = field(default_factory=list)
    lines: int = 0
    max_depth: int = 0
    warnings: List[str] = field(default_factory=list)

    def actor(self, name: str) -> Optional[Actor]:
        name = strip_figure(name)
        return next((a for a in self.actors if a.name == name), None)

    @property
    def morphs(self) -> List[Morph]:
        return [m for a in self.actors for m in a.morphs]

    @property
    def bones(self) -> List[Actor]:
        """Body-part actors of a figure, in file order (parents first)."""
        return [a for a in self.actors if a.kind == "actor"]

    @property
    def is_conforming(self) -> bool:
        return any(a.conforming_target for a in self.actors)


def strip_figure(name: Optional[str]) -> Optional[str]:
    """``hip:3`` -> ``hip``. The suffix numbers the figure inside the scene the file came from."""
    if not name:
        return name
    head, sep, tail = name.rpartition(":")
    return head if sep and tail.isdigit() else name


def read_text(path) -> Tuple[List[str], bool]:
    """Lines of a Poser file and whether it was gzip-compressed."""
    with open(path, "rb") as f:
        data = f.read()
    compressed = data[:2] == b"\x1f\x8b"
    if compressed:
        data = gzip.decompress(data)
    return data.decode("latin-1").splitlines(), compressed


def _kind(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return {".crz": "cr2", ".ppz": "pp2", ".p2z": "pz2", ".hrz": "hr2"}.get(ext, ext.lstrip(".") or "cr2")


def _rest(line: str, skip: int = 1) -> str:
    """Everything after the first ``skip`` words, quotes removed."""
    parts = line.split(None, skip)
    return parts[skip].strip().strip('"').strip() if len(parts) > skip else ""


def _floats(tokens: Iterable[str], count: int) -> Optional[Tuple[float, ...]]:
    try:
        out = tuple(float(t) for t in list(tokens)[:count])
    except ValueError:
        return None
    return out if len(out) == count else None


def _is_map(value: str) -> bool:
    return bool(value) and value.lstrip(":") not in ("NO_MAP", "")


_SPECULAR_NODES = frozenset(("blinn", "glossy", "aniso", "specular", "phong", "ks_microfacet", "reflect",
                             "refract", "sphere_map", "fresnel"))


def _flat_color(material, surface, node_inputs, node_types):
    """One colour standing in for a material's diffuse look, and whether it had to be guessed.

    Poser multiplies ``Diffuse_Color`` by whatever is plugged into it and adds
    ``AlternateDiffuse``. Procedural nodes cannot be evaluated here, so each is replaced by
    the average of its colour inputs. Good enough to tell a cherry dress from a blue one.
    """
    def node_color(name):
        kind = node_types.get(name, "").lower()
        if kind in _SPECULAR_NODES:
            return None
        cols = [v["rgb"] for k, v in node_inputs.get(name, {}).items() if "color" in k.lower() and "rgb" in v]
        if not cols:
            return (1.0, 1.0, 1.0)
        return tuple(sum(c[i] for c in cols) / len(cols) for i in range(3))

    base = material.kd or (surface.get("Diffuse_Color") or {}).get("rgb")
    if base is None:
        return None, False
    guessed = False
    out = list(base[:3])
    link = (surface.get("Diffuse_Color") or {}).get("node")
    if link and node_types.get(link, "").lower() != "image_map":
        c = node_color(link) or (1.0, 1.0, 1.0)
        out = [out[i] * c[i] for i in range(3)]
        guessed = True
    alt = surface.get("AlternateDiffuse") or {}
    if alt.get("node") and "rgb" in alt:
        c = node_color(alt["node"])
        if c is not None:
            out = [out[i] + alt["rgb"][i] * c[i] for i in range(3)]
            guessed = True
    return tuple(round(max(0.0, min(1.0, x)), 6) for x in out), guessed


def parse(path) -> PoserFile:
    """Parse one Poser file. Never raises on odd content; problems go to ``warnings``."""
    path = str(path)
    lines, compressed = read_text(path)
    return parse_lines(lines, path=path, compressed=compressed)


def parse_lines(lines: List[str], path: str = "", compressed: bool = False) -> PoserFile:
    out = PoserFile(path=path, kind=_kind(path), compressed=compressed, lines=len(lines))
    actors: Dict[str, Actor] = {}
    stack: List[List[str]] = []        # header tokens of the open blocks
    pending: Optional[List[str]] = None
    actor: Optional[Actor] = None
    actor_depth = -1
    channel = None                     # (type, name, depth, Morph or None)
    material: Optional[Material] = None
    material_depth = -1
    node_inputs: Dict[str, Dict[str, dict]] = {}     # shader node name -> input name -> {value, node, file}
    node_types: Dict[str, str] = {}
    cur_node = cur_input = None
    figure_depth = -1
    i, n = 0, len(lines)

    def close_material():
        nonlocal material
        if material is None:
            return
        surface = next((k for k, t in node_types.items() if t.lower() == "poser"), None)
        inputs = node_inputs.get(surface, {}) if surface else {}

        def linked_image(name):
            link = (inputs.get(name) or {}).get("node")
            src = node_inputs.get(link, {}).get("Image_Source") if link else None
            ref = (src or {}).get("file")
            return ref if ref and node_types.get(link, "").lower() == "image_map" else None

        for key, slot in (("Diffuse_Color", "diffuse"), ("Bump", "bump"), ("Transparency_Max", "transparency")):
            ref = linked_image(key)
            if ref and slot not in material.maps:
                material.maps[slot] = ref
        tmax = (inputs.get("Transparency_Max") or {}).get("value")
        if tmax is not None:
            material.transparency = max(0.0, min(1.0, tmax))
        bump = (inputs.get("Bump") or {}).get("value")
        if bump is not None and material.bump_strength is None:
            material.bump_strength = bump
        material.nodes = sorted(set(node_types.values()))
        material.color, material.procedural = _flat_color(material, inputs, node_inputs, node_types)
        material = None

    while i < n:
        raw = lines[i]
        i += 1
        s = raw.strip()
        if not s:
            continue
        if s[0] == "d" and s[1:2] == " ":          # morph delta: by far the most common line
            continue
        if s == "{":
            stack.append(pending or ["?"])
            pending = None
            if len(stack) > out.max_depth:
                out.max_depth = len(stack)
            continue
        if s == "}":
            if not stack:
                out.warnings.append(f"unbalanced '}}' at line {i}")
                continue
            stack.pop()
            depth = len(stack)
            if channel is not None and depth <= channel[2]:
                channel = None
            if material is not None and depth <= material_depth:
                close_material()
            if actor is not None and depth <= actor_depth:
                actor = None
            if depth <= figure_depth:
                figure_depth = -1
            pending = None
            continue
        t = s.split()
        k = t[0]
        pending = t
        depth = len(stack)

        if material is not None:
            if k in _MAP_KEYS:
                ref = _rest(s)
                if _is_map(ref):
                    material.maps[_MAP_KEYS[k]] = ref
            elif k == "KdColor":
                v = _floats(t[1:], 3)
                if v:
                    material.kd = v
            elif k == "tMax":
                v = _floats(t[1:], 1)
                if v:
                    material.transparency = max(0.0, min(1.0, v[0]))
            elif k == "bumpStrength":
                v = _floats(t[1:], 1)
                if v:
                    material.bump_strength = v[0]
            elif k == "node" and len(t) >= 3 and stack and stack[-1][0] == "shaderTree":
                cur_node = _rest(s, 2)
                node_types[cur_node] = t[1].strip('"')
                node_inputs[cur_node] = {}
                cur_input = None
            elif k == "nodeInput":
                cur_input = _rest(s)
                if cur_node is not None:
                    node_inputs[cur_node][cur_input] = {}
            elif cur_node is not None and cur_input is not None and stack and stack[-1][0] == "nodeInput":
                slot = node_inputs[cur_node][cur_input]
                if k == "value":
                    v = _floats(t[1:], 1)
                    if v:
                        slot["value"] = v[0]
                    v = _floats(t[1:], 3)
                    if v:
                        slot["rgb"] = v
                elif k == "node":
                    link = _rest(s)
                    if link != "NO_NODE":
                        slot["node"] = link
                elif k == "file":
                    ref = _rest(s)
                    if _is_map(ref):
                        slot["file"] = ref
            continue

        if k == "material" and len(t) > 1:
            material = Material(name=_rest(s), owner=actor.name if actor is not None else None)
            material_depth = depth
            node_inputs, node_types, cur_node, cur_input = {}, {}, None, None
            out.materials.append(material)
            continue

        if channel is not None:
            morph = channel[3]
            if morph is not None:
                if k == "numbDeltas" and len(t) > 1 and t[1].isdigit():
                    morph.vertices = int(t[1])
                elif k == "indexes" and len(t) > 1 and t[1].isdigit():
                    morph.deltas = int(t[1])
            elif k == "sphereMatsRaw" and actor is not None:
                actor.joint_zones += 1
            elif k == "k" and channel[0] in _TRANSFORMS and actor is not None and len(t) >= 3 and depth == channel[2] + 2:
                key = _TRANSFORMS[channel[0]]
                if key not in actor.transform:      # frame 0 only
                    v = _floats(t[2:], 1)
                    if v:
                        actor.transform[key] = v[0]
            continue

        if actor is not None:
            if depth == actor_depth + 1:
                if k == "parent":
                    actor.parent = strip_figure(_rest(s))
                elif k == "smartparent":
                    actor.smart_parent = strip_figure(_rest(s))
                elif k == "conformingTarget":
                    actor.conforming_target = strip_figure(_rest(s))
                elif k in ("origin", "endPoint", "orientation"):
                    v = _floats(t[1:], 3)
                    if v:
                        setattr(actor, {"origin": "origin", "endPoint": "end_point", "orientation": "orientation"}[k], v)
                elif k == "geomHandlerGeom" and len(t) >= 3:
                    actor.geom_group = _rest(s, 2)
                elif k == "objFileGeom" and len(t) >= 4:
                    actor.geometry = _rest(s, 3)
                    if actor.geometry not in out.geometry:
                        out.geometry.append(actor.geometry)
                elif k == "geomCustom":
                    actor.inline_geometry = True
            elif depth == actor_depth + 2 and stack[-1][0] == "channels" and k != "groups":
                name = _rest(s)
                morph = None
                if k == "targetGeom":
                    morph = Morph(name=name, actor=actor.name)
                    actor.morphs.append(morph)
                elif k in ("rotateX", "rotateY", "rotateZ"):
                    actor.rotation_order += k[-1]
                channel = (k, name, depth, morph)
            continue

        if figure_depth >= 0:
            if depth == figure_depth + 1:
                if k in ("addChild", "weld"):
                    child = strip_figure(_rest(s))
                    parent = strip_figure(lines[i].strip()) if i < n else None
                    i += 1
                    pending = None
                    (out.children if k == "addChild" else out.welds).append((child, parent))
                elif k == "name" and out.figure_name is None:
                    out.figure_name = _rest(s)
            continue

        if k == "figureResFile":
            ref = _rest(s)
            if ref and ref not in out.geometry:
                out.geometry.append(ref)
        elif k in ACTOR_KINDS and len(t) > 1:
            full = _rest(s)
            actor = actors.get(full)
            if actor is None:            # figures declare every actor twice: a stub, then the body
                actor = actors[full] = Actor(kind=k, name=strip_figure(full), full_name=full)
                out.actors.append(actor)
            actor_depth = depth
        elif k == "figure":
            figure_depth = depth
        elif k == "number" and stack and stack[-1][0] == "version" and len(t) > 1:
            out.version = t[1]

    if stack:
        out.warnings.append(f"{len(stack)} block(s) not closed at end of file")
    close_material()
    for child, parent in out.children:      # the figure block is authoritative for the hierarchy
        a = out.actor(child) if child else None
        if a is not None and a.parent is None:
            a.parent = parent
    return out


# -- references ---------------------------------------------------------------------------
def ref_to_relpath(ref: str) -> str:
    """``:Runtime:Geometries:x:y.obj`` (or a slash/backslash path) -> ``Runtime/Geometries/x/y.obj``."""
    ref = ref.strip().strip('"').strip()
    if ":" in ref and "/" not in ref and "\\" not in ref:
        ref = ref.replace(":", "/")
    ref = ref.replace("\\", "/")
    if len(ref) > 2 and ref[1] == ":" and ref[2] == "/":      # absolute Windows path: keep from Runtime on
        low = ref.lower()
        at = low.find("/runtime/")
        ref = ref[at + 1:] if at >= 0 else ref[3:]
    return "/".join(p for p in ref.split("/") if p and p != ".")


def resolve_ref(ref: str, roots: Iterable[str], near: Optional[str] = None) -> Optional[str]:
    """Library-relative path (leading slash, on-disk spelling) for a Poser reference, or ``None``.

    Poser paths are case-insensitive. A bare file name is looked for beside ``near``.
    """
    rel = ref_to_relpath(ref)
    if not rel:
        return None
    parts = rel.split("/")
    for root in roots:
        cur, found = str(root), []
        for part in parts:
            try:
                names = os.listdir(cur)
            except OSError:
                found = None
                break
            match = part if part in names else next((x for x in names if x.lower() == part.lower()), None)
            if match is None:
                found = None
                break
            found.append(match)
            cur = os.path.join(cur, match)
        if found and os.path.isfile(cur):
            return "/" + "/".join(found)
    if near and len(parts) == 1:
        folder = os.path.dirname(near)
        for root in roots:
            root = str(root)
            if os.path.abspath(folder).startswith(os.path.abspath(root) + os.sep):
                try:
                    match = next((x for x in os.listdir(folder) if x.lower() == parts[0].lower()), None)
                except OSError:
                    match = None
                if match:
                    return "/" + os.path.relpath(os.path.join(folder, match), root).replace(os.sep, "/")
    return None


def geometry_paths(pf: PoserFile, roots: Iterable[str]) -> List[Optional[str]]:
    """Library-relative path of every geometry reference in ``pf`` (``None`` where missing)."""
    roots = list(roots)
    return [resolve_ref(g, roots, near=pf.path) for g in pf.geometry]


# -- discovery ----------------------------------------------------------------------------
FIGURE_EXT = (".cr2", ".crz", ".pp2", ".ppz")
POSE_EXT = (".pz2", ".p2z")


def find_poser_files(roots):
    """Library-relative Poser files under ``Runtime/Libraries`` that have no DSON twin.

    DAZ ships "Poser companion files" (a ``.cr2`` next to a ``.duf`` of the same name) for
    content that is really DSON; those are left alone. Returns ``(figures and props, poses)``.
    """
    figures, poses, seen = [], [], set()
    for root in roots:
        root = str(root)
        try:
            runtime = next((n for n in os.listdir(root) if n.lower() == "runtime"), None)
        except OSError:
            continue
        if not runtime:
            continue
        rt = os.path.join(root, runtime)
        libs = next((n for n in os.listdir(rt) if n.lower() == "libraries"), None)
        if not libs:
            continue
        for d, dirs, files in os.walk(os.path.join(rt, libs)):
            dirs.sort()
            low = {n.lower() for n in files}
            for n in sorted(files):
                stem, ext = os.path.splitext(n)
                ext = ext.lower()
                if ext not in FIGURE_EXT + POSE_EXT or stem.lower() + ".duf" in low:
                    continue
                rel = "/" + os.path.relpath(os.path.join(d, n), root).replace(os.sep, "/")
                if rel.lower() in seen:
                    continue
                seen.add(rel.lower())
                (figures if ext in FIGURE_EXT else poses).append(rel)
    return figures, poses
