"""Find content roots in an unpacked bundle and map every file to its
library-relative target path."""
from __future__ import annotations

import os
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from . import dson
from .constants import (DIM_META_FILES, KNOWN_TOP, POSER_RUNTIME_CHILDREN, ext_of,
                        is_content, is_doc, is_dson, is_junk_dir, is_junk_file)
from .extract import sanitize_component


@dataclass
class Layout:
    """Result of analysing one unpacked tree."""
    #: (absolute source path, target path components relative to the library)
    files: List[Tuple[str, Tuple[str, ...]]] = field(default_factory=list)
    #: staging-relative paths of the content roots that were found
    roots: List[str] = field(default_factory=list)
    supplement_names: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    content_files: int = 0


def read_supplement_name(path) -> Optional[str]:
    """Product name from a DAZ Install Manager ``Supplement.dsx``."""
    try:
        root = ET.fromstring(dson.read_bytes(path).decode("utf-8-sig", errors="replace"))
    except (ET.ParseError, OSError, ValueError):
        return None
    for el in root.iter("ProductName"):
        value = (el.get("VALUE") or "").strip()
        if value:
            return value
    return None


def _listdir(path: str, exclude: Set[str]) -> Tuple[List[str], List[str]]:
    dirs, files = [], []
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return dirs, files
    for name in names:
        full = os.path.join(path, name)
        if full in exclude or os.path.islink(full):
            continue
        if os.path.isdir(full):
            if not is_junk_dir(name):
                dirs.append(name)
        elif os.path.isfile(full):
            if not is_junk_file(name):
                files.append(name)
    return dirs, files


def _walk_files(path: str, exclude: Set[str]):
    """Yield (absolute path, relative components) for all files below path."""
    stack = [(path, ())]
    while stack:
        cur, rel = stack.pop()
        dirs, files = _listdir(cur, exclude)
        for f in files:
            yield os.path.join(cur, f), rel + (f,)
        for d in reversed(dirs):
            stack.append((os.path.join(cur, d), rel + (d,)))


def classify_dir(dirs: List[str]) -> Optional[str]:
    """'root' if the child folders look like a DAZ content library, 'poser'
    for a headless Poser runtime (Libraries/Textures/Geometries), else None."""
    lows = {d.lower() for d in dirs}
    if lows & KNOWN_TOP.keys():
        return "root"
    if lows & POSER_RUNTIME_CHILDREN.keys():
        return "poser"
    return None


def _contains_root(path: str, exclude: Set[str]) -> bool:
    dirs, _ = _listdir(path, exclude)
    if classify_dir(dirs):
        return True
    return any(_contains_root(os.path.join(path, d), exclude) for d in dirs)


def _common_dir(paths: List[str]) -> str:
    parents = [os.path.dirname(p) for p in paths]
    return os.path.commonpath(parents) if parents else ""


def _canon_runtime(rel: Tuple[str, ...]) -> Tuple[str, ...]:
    """Canonical spelling for the first level below Runtime/."""
    if rel and rel[0].lower() in POSER_RUNTIME_CHILDREN:
        return (POSER_RUNTIME_CHILDREN[rel[0].lower()],) + rel[1:]
    return rel


def analyze(top, product_dir: str, exclude: Optional[Set[str]] = None) -> Layout:
    """Analyse the unpacked tree at ``top``.

    ``product_dir`` is the folder name used under ``Documentation/`` and
    ``Unsorted/``.  ``exclude`` holds absolute paths to ignore (nested
    archives that are unpacked separately).
    """
    top = str(top)
    exclude = exclude or set()
    out = Layout()
    product_dir = sanitize_component(product_dir.replace("/", "_"))
    loose: List[str] = []
    skipped: List[str] = []

    def emit(src: str, target: Tuple[str, ...]) -> None:
        out.files.append((src, target))
        if is_content(src):
            out.content_files += 1

    def note_meta(dirpath: str, files: List[str]) -> List[str]:
        """Consume DIM metadata files; return the remaining file names."""
        rest = []
        for f in files:
            if f.lower() in DIM_META_FILES:
                if f.lower() == "supplement.dsx":
                    name = read_supplement_name(os.path.join(dirpath, f))
                    if name:
                        out.supplement_names.append(name)
            else:
                rest.append(f)
        return rest

    def handle_root(path: str, kind: str, dirs: List[str], files: List[str]) -> None:
        out.roots.append(os.path.relpath(path, top).replace(os.sep, "/"))
        for d in dirs:
            sub = os.path.join(path, d)
            low = d.lower()
            if low in KNOWN_TOP:
                base: Tuple[str, ...] = (KNOWN_TOP[low],)
                for src, rel in _walk_files(sub, exclude):
                    emit(src, base + (_canon_runtime(rel) if low == "runtime" else rel))
            elif low in POSER_RUNTIME_CHILDREN:
                base = ("Runtime", POSER_RUNTIME_CHILDREN[low])
                if kind == "root":
                    out.warnings.append(
                        "folder %r found beside content folders without a Runtime/ parent; "
                        "placed under Runtime/%s" % (d, POSER_RUNTIME_CHILDREN[low]))
                for src, rel in _walk_files(sub, exclude):
                    emit(src, base + rel)
            elif _contains_root(sub, exclude):
                walk(sub)
            else:
                members = list(_walk_files(sub, exclude))
                if any(is_content(src) for src, _ in members):
                    # vendor-specific top-level folder: keep as is
                    for src, rel in members:
                        emit(src, (d,) + rel)
                else:
                    for src, rel in members:
                        if is_doc(src):
                            emit(src, ("Documentation", product_dir, d) + rel)
                        else:
                            skipped.append(src)
        files = note_meta(path, files)
        has_loose_content = any(is_content(f) for f in files)
        for f in files:
            src = os.path.join(path, f)
            if is_content(f) or (has_loose_content and is_doc(f)):
                emit(src, ("Unsorted", product_dir, f))
            elif is_doc(f):
                emit(src, ("Documentation", product_dir, f))
            else:
                skipped.append(src)

    def walk(path: str) -> None:
        dirs, files = _listdir(path, exclude)
        kind = classify_dir(dirs)
        if kind:
            handle_root(path, kind, dirs, files)
            return
        for f in note_meta(path, files):
            loose.append(os.path.join(path, f))
        for d in dirs:
            walk(os.path.join(path, d))

    walk(top)

    # ---- loose files (not under any content root) -------------------------
    loose_content = [p for p in loose if is_content(p)]
    content_dirs = sorted({os.path.dirname(p) for p in loose_content})
    unsorted: List[str] = []
    docs: List[str] = []
    for p in loose:
        parent = os.path.dirname(p)
        if any(parent == cd or parent.startswith(cd + os.sep) for cd in content_dirs):
            unsorted.append(p)
        elif is_doc(p):
            docs.append(p)
        else:
            skipped.append(p)

    if unsorted:
        anchor = _common_dir(loose_content)
        prefix = _infer_prefix(loose_content, anchor)
        if prefix:
            out.warnings.append(
                "no content folder structure in bundle; placed %d loose file(s) under %r "
                "as recorded in the files' asset_info.id" % (len(unsorted), "/".join(prefix)))
        else:
            prefix = ("Unsorted", product_dir)
            out.warnings.append(
                "no content folder structure for %d loose file(s); placed under %s"
                % (len(unsorted), "/".join(prefix)))
        for p in unsorted:
            rel = tuple(os.path.relpath(p, anchor).split(os.sep))
            emit(p, prefix + rel)
    if docs:
        anchor = _common_dir(docs)
        for p in docs:
            rel = tuple(os.path.relpath(p, anchor).split(os.sep))
            emit(p, ("Documentation", product_dir) + rel)
    if skipped:
        names = sorted(os.path.relpath(p, top).replace(os.sep, "/") for p in skipped)
        shown = ", ".join(names[:5]) + (", ..." if len(names) > 5 else "")
        out.warnings.append("skipped %d unrecognised file(s) outside content folders: %s"
                            % (len(names), shown))
    return out


def _infer_prefix(loose_content: List[str], anchor: str) -> Optional[Tuple[str, ...]]:
    """For structureless bundles: recover the library folder from the
    ``asset_info.id`` of the DSON files (e.g. ``/People/Genesis 9/Poses/x.duf``).
    All files carrying a usable id must agree."""
    prefixes: Set[Tuple[str, ...]] = set()
    for p in loose_content:
        if not is_dson(p):
            continue
        info = dson.read_asset_info(p)
        ident = info.get("id") if info else None
        if not isinstance(ident, str):
            continue
        id_parts = [x for x in urllib.parse.unquote(ident.split("#")[0]).replace("\\", "/").split("/") if x]
        rel = os.path.relpath(p, anchor).split(os.sep)
        n = len(rel)
        if len(id_parts) <= n or [x.lower() for x in id_parts[-n:]] != [x.lower() for x in rel]:
            continue
        prefix = tuple(id_parts[:-n])
        if prefix[0].lower() not in KNOWN_TOP or ".." in prefix:
            continue
        prefixes.add((KNOWN_TOP[prefix[0].lower()],) + prefix[1:])
    if len({tuple(x.lower() for x in p) for p in prefixes}) == 1:
        return sorted(prefixes)[0]
    return None
