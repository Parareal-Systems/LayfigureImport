"""Shared constants: file classification and known library folders."""
from __future__ import annotations

MANIFEST_NAME = "layfigure_library.json"
MANIFEST_FORMAT = "layfigure-library"
MANIFEST_VERSION = 1

#: Default staging folder name when staging inside the library root.
STAGING_DIRNAME = ".layfigure_import-staging"

#: Folder in the library root where imported bundle files are put away (not content: scans skip it).
ARCHIVE_DIRNAME = "archive"

# Known top-level content folders.  Key: lower-case name, value: canonical
# spelling used when the folder does not exist in the library yet.
KNOWN_TOP = {
    "data": "data",
    "runtime": "Runtime",
    "people": "People",
    "props": "Props",
    "environments": "Environments",
    "environment": "Environment",
    "animals": "Animals",
    "vehicles": "Vehicles",
    "scenes": "Scenes",
    "scene subsets": "Scene Subsets",
    "scene builder": "Scene Builder",
    "light presets": "Light Presets",
    "lights": "Lights",
    "shader presets": "Shader Presets",
    "shaders": "Shaders",
    "scripts": "Scripts",
    "documentation": "Documentation",
    "readme's": "ReadMe's",
    "readme": "ReadMe",
    "camera presets": "Camera Presets",
    "cameras": "Cameras",
    "render presets": "Render Presets",
    "render settings": "Render Settings",
    "figures": "Figures",
    "architecture": "Architecture",
    "layered images": "Layered Images",
    "aniblocks": "aniBlocks",
    "animations": "Animations",
}

# Children of a Poser Runtime.  A bundle that starts at one of these with no
# Runtime/ parent is "headless" and gets wrapped under Runtime/.
POSER_RUNTIME_CHILDREN = {
    "libraries": "Libraries",
    "geometries": "Geometries",
    "textures": "Textures",
}

DSON_EXTS = {".duf", ".dsf", ".dse"}

_POSER_PLAIN = {".cr2", ".pz2", ".pz3", ".pp2", ".hr2", ".fc2", ".hd2", ".lt2",
                ".cm2", ".mc6", ".obj", ".pmd"}
_POSER_COMPRESSED = {".crz", ".p2z", ".pzz", ".ppz", ".hrz", ".fcz", ".hdz",
                     ".ltz", ".cmz", ".mcz", ".obz"}
POSER_EXTS = _POSER_PLAIN | _POSER_COMPRESSED

ARCHIVE_EXTS = {".zip", ".rar", ".7z"}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp"}
DOC_EXTS = IMAGE_EXTS | {".pdf", ".txt", ".rtf", ".html", ".htm", ".md", ".doc", ".docx"}

JUNK_DIRS = {"__macosx", ".git", ".svn"}
JUNK_FILES = {".ds_store", "thumbs.db", "desktop.ini", "ehthumbs.db"}

# DAZ Install Manager package metadata that lives beside Content/.
DIM_META_FILES = {"manifest.dsx", "supplement.dsx"}


def ext_of(name: str) -> str:
    dot = name.rfind(".")
    return name[dot:].lower() if dot > 0 else ""


def is_dson(name: str) -> bool:
    return ext_of(name) in DSON_EXTS


def is_poser(name: str) -> bool:
    return ext_of(name) in POSER_EXTS


def is_content(name: str) -> bool:
    e = ext_of(name)
    return e in DSON_EXTS or e in POSER_EXTS


def is_doc(name: str) -> bool:
    return ext_of(name) in DOC_EXTS


def is_junk_file(name: str) -> bool:
    low = name.lower()
    return low in JUNK_FILES or low.startswith("._")


def is_junk_dir(name: str) -> bool:
    return name.lower() in JUNK_DIRS
