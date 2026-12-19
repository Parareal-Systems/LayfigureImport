"""Layfigure Import - unpack DAZ Studio / Poser bundles into a Layfigure library.

Standard library only; no ``bpy`` dependency.

    from layfigure_import import import_bundle
    report = import_bundle("Some Product.zip", "/path/to/LayfigureLibrary")
    print(report.product["id"], report.counts, report.warnings)
"""
__version__ = "1.0.0"

from .errors import (ExtractionError, LayfigureImportError, ManifestError,  # noqa: E402,F401
                     NoContentError, NoExtractorError, UnsupportedFormatError)
from .extract import Limits, sanitize_component  # noqa: E402,F401
from .importer import Action, ProductReport, import_bundle, import_many  # noqa: E402,F401
from .library import (CaseResolver, find_case_collisions, fix_case_collisions,  # noqa: E402,F401
                      load_manifest, register_converted, scan_library, write_manifest)
from .dson import load_json, read_asset_info  # noqa: E402,F401

__all__ = [
    "import_bundle", "import_many", "ProductReport", "Action", "Limits",
    "scan_library", "find_case_collisions", "fix_case_collisions",
    "load_manifest", "write_manifest", "register_converted", "CaseResolver", "sanitize_component",
    "load_json", "read_asset_info",
    "LayfigureImportError", "UnsupportedFormatError", "NoExtractorError",
    "ExtractionError", "NoContentError", "ManifestError",
]


# -- Blender extension entry points ---------------------------------------------------------
# Only Blender calls these; the library and the command line above never import bpy.
def register():
    from . import bl
    bl.register()


def unregister():
    from . import bl
    bl.unregister()
