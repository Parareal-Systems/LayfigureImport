"""Shared helpers for the Blender side: preferences, the libraries to use, and Layfigure.

Everything the conversions need comes from inside Blender: they run in a background copy of this
same Blender (``bpy.app.binary_path``), with Layfigure's DSON reader taken from the installed
Layfigure extension. Nothing has to be on PATH.
"""
import importlib
import os
import sys

import bpy

ROOT_PKG = __package__.rsplit(".", 1)[0]


class SetupError(Exception):
    """Something the person has to set up first; the message says what."""


def prefs():
    addon = bpy.context.preferences.addons.get(ROOT_PKG)
    return addon.preferences if addon else None


# -- Layfigure ----------------------------------------------------------------------------
def layfigure_key():
    """The add-on key of the enabled Layfigure extension, or None."""
    for key in bpy.context.preferences.addons.keys():
        if key == "layfigure" or key.endswith(".layfigure"):
            return key
    return None


def _layfigure_parent(path):
    """The folder that holds ``layfigure/`` for ``path`` (that folder itself, or the package)."""
    path = os.path.abspath(bpy.path.abspath(path))
    if os.path.isdir(os.path.join(path, "layfigure", "dson")):
        return path
    if os.path.basename(path) == "layfigure" and os.path.isdir(os.path.join(path, "dson")):
        return os.path.dirname(path)
    return None


def layfigure_folder(p=None):
    """(folder holding ``layfigure/``, None) or (None, why not)."""
    p = p or prefs()
    if p and p.layfigure_path:
        found = _layfigure_parent(p.layfigure_path)
        return (found, None) if found else (None, f"no Layfigure package at {p.layfigure_path}")
    key = layfigure_key()
    mod = sys.modules.get(key) if key else None
    if mod and getattr(mod, "__file__", None):
        found = _layfigure_parent(os.path.dirname(mod.__file__))
        if found:
            return found, None
    return None, "the Layfigure extension is not installed and enabled"


def layfigure_roots():
    """Layfigure's content libraries, in its order."""
    key = layfigure_key()
    if not key:
        return []
    try:
        return list(importlib.import_module(key + ".bl.common").get_roots())
    except Exception:
        return []


def refresh_layfigure():
    """Have Layfigure re-read its libraries, so new content shows up."""
    key = layfigure_key()
    if key:
        try:
            importlib.import_module(key + ".bl.common").get_library(refresh=True)
        except Exception as exc:
            print("Layfigure Import: could not refresh Layfigure's library:", exc)


# -- libraries --------------------------------------------------------------------------------
def libraries(p=None):
    """(library to write into, [other libraries to read from]).

    The library set in these preferences, else Layfigure's first one; the base libraries are
    the ones listed here and the rest of Layfigure's."""
    p = p or prefs()
    layfigure = layfigure_roots()
    target = os.path.abspath(bpy.path.abspath(p.library)) if p and p.library else (layfigure[0] if layfigure else None)
    bases, seen = [], {target}
    for r in ([bpy.path.abspath(b.path) for b in p.bases if b.path] if p else []) + layfigure:
        r = os.path.abspath(r)
        if r not in seen and os.path.isdir(r):
            seen.add(r)
            bases.append(r)
    return target, bases


def require_library(p=None):
    target, bases = libraries(p)
    if not target:
        raise SetupError("No library: set one in Layfigure Import's preferences, or add one to Layfigure's")
    return target, bases


# -- running conversions ----------------------------------------------------------------------
def run_options(p=None):
    """Keyword arguments for ``convert.launcher``: this Blender, Layfigure, and the environment."""
    p = p or prefs()
    folder, why = layfigure_folder(p)
    env = {}
    if p and p.landmark_python:
        env["LAYFIGURE_IMPORT_LANDMARK_PYTHON"] = os.path.abspath(bpy.path.abspath(p.landmark_python))
    if p and p.face_model:
        env["LAYFIGURE_IMPORT_FACE_MODEL"] = os.path.abspath(bpy.path.abspath(p.face_model))
    return {"blender": bpy.app.binary_path, "layfigure": folder, "env": env}, why


def extractors():
    """{tool: path or None} for the archive tools .rar and .7z need (.zip needs none)."""
    from ..extract import find_tool
    return {t: find_tool(t) for t in ("7z", "unrar", "bsdtar")}
