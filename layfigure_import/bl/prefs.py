import bpy
from bpy.props import CollectionProperty, StringProperty

from . import common


class LayfigureImportBase(bpy.types.PropertyGroup):
    path: StringProperty(name="Library", subtype="DIR_PATH")


class LayfigureImportPreferences(bpy.types.AddonPreferences):
    bl_idname = common.ROOT_PKG

    library: StringProperty(
        name="Library", subtype="DIR_PATH",
        description="Layfigure library that imports and conversions write into "
                    "(empty: Layfigure's first content library)")
    bases: CollectionProperty(type=LayfigureImportBase)
    layfigure_path: StringProperty(
        name="Layfigure", subtype="DIR_PATH",
        description="Only for a Layfigure that is not installed as an extension: its folder "
                    "(the one holding layfigure/). Empty: the installed extension")
    landmark_python: StringProperty(
        name="MediaPipe Python", subtype="FILE_PATH",
        description="Optional, for the head morph of generated humanoids: a Python with MediaPipe "
                    "installed (it cannot go into Blender's own Python; see requirements.txt)")
    face_model: StringProperty(
        name="Face Model", subtype="FILE_PATH",
        description="face_landmarker.task for the head morph (empty: ~/.cache/layfigure_import/face_landmarker.task)")

    def draw(self, context):
        layout = self.layout
        target, bases = common.libraries(self)

        box = layout.box()
        box.label(text="Libraries", icon="ASSET_MANAGER")
        box.prop(self, "library")
        if not self.library:
            box.label(text=f"Using Layfigure's: {target}" if target else
                      "No library yet: set one here or in Layfigure's preferences", icon="INFO")
        box.label(text="Also read from (for example the one holding Genesis 9):")
        for i, b in enumerate(self.bases):
            row = box.row(align=True)
            row.prop(b, "path", text="")
            row.operator("layfigure_import.remove_base", text="", icon="X").index = i
        box.operator("layfigure_import.add_base", icon="ADD")
        extra = [b for b in bases if b not in {bpy.path.abspath(x.path) for x in self.bases}]
        for b in extra:
            box.label(text=f"From Layfigure: {b}", icon="DOT")

        box = layout.box()
        box.label(text="Genesis 9 conversions", icon="ARMATURE_DATA")
        folder, why = common.layfigure_folder(self)
        box.label(text=f"Layfigure: {folder}" if folder else f"Not available: {why}",
                  icon="CHECKMARK" if folder else "ERROR")
        box.label(text=f"Run in this Blender: {bpy.app.binary_path}", icon="BLENDER")
        box.prop(self, "layfigure_path")
        box.prop(self, "landmark_python")
        box.prop(self, "face_model")

        box = layout.box()
        box.label(text="Archives", icon="FILE_ARCHIVE")
        box.label(text=".zip: built in", icon="CHECKMARK")
        tools = common.extractors()
        found = [f"{t} ({p})" for t, p in tools.items() if p]
        if found:
            box.label(text=".rar / .7z: " + ", ".join(found), icon="CHECKMARK")
        else:
            box.label(text=".rar / .7z need 7-Zip, unrar or bsdtar installed; none found", icon="ERROR")


class LAYFIGURE_IMPORT_OT_add_base(bpy.types.Operator):
    bl_idname = "layfigure_import.add_base"
    bl_label = "Add Library"
    bl_description = "Add a library to read from"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        common.prefs().bases.add()
        return {"FINISHED"}


class LAYFIGURE_IMPORT_OT_remove_base(bpy.types.Operator):
    bl_idname = "layfigure_import.remove_base"
    bl_label = "Remove Library"
    bl_options = {"INTERNAL"}

    index: bpy.props.IntProperty()

    def execute(self, context):
        common.prefs().bases.remove(self.index)
        return {"FINISHED"}


CLASSES = (LayfigureImportBase, LayfigureImportPreferences, LAYFIGURE_IMPORT_OT_add_base,
           LAYFIGURE_IMPORT_OT_remove_base)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
