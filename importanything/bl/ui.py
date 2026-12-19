import bpy

from . import common, jobs


class IMPORT_ANYTHING_PT_panel(bpy.types.Panel):
    bl_label = "ImportAnything"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ImportAnything"

    def draw(self, context):
        layout = self.layout
        target, bases = common.libraries()
        col = layout.column(align=True)
        if target:
            col.label(text=f"Library: {target}", icon="ASSET_MANAGER")
            for b in bases:
                col.label(text=f"Reads: {b}", icon="DOT")
        else:
            col.label(text="No library set", icon="ERROR")
        col.operator("preferences.addon_show", text="Settings", icon="PREFERENCES").module = common.ROOT_PKG

        job = jobs.current()
        if job is not None:
            box = layout.box()
            icon = {"running": "SORTTIME", "done": "CHECKMARK", "failed": "ERROR"}.get(job.status, "CANCEL")
            box.label(text=f"{job.title}: {job.status} ({job.seconds} s)", icon=icon)
            if job.status == "running" and job.last_line:
                box.label(text=job.last_line[:90])
            row = box.row(align=True)
            if job.status == "running":
                row.operator("import_anything.cancel", icon="CANCEL")
            row.operator("import_anything.show_report", icon="TEXT")

        layout.operator("import_anything.import_bundle", icon="IMPORT")
        box = layout.box()
        box.label(text="To Genesis 9")
        col = box.column(align=True)
        col.operator("import_anything.refit", text="Refit Wearables")
        col.operator("import_anything.characters", text="Characters")
        col.operator("import_anything.poser", text="Poser Items")
        col.operator("import_anything.humanoid", text="Generated Humanoid...")
        row = layout.row(align=True)
        row.operator("import_anything.scan", icon="FILE_REFRESH")
        row.operator("import_anything.doctor", icon="VIEWZOOM")


class IMPORT_ANYTHING_FH_bundle(bpy.types.FileHandler):
    """Drop a .zip / .rar / .7z on Blender to import it."""
    bl_idname = "IMPORT_ANYTHING_FH_bundle"
    bl_label = "DAZ / Poser content bundle"
    bl_import_operator = "import_anything.import_bundle"
    bl_file_extensions = ".zip;.rar;.7z"

    @classmethod
    def poll_drop(cls, context):
        return context.area is not None and context.area.type == "VIEW_3D"


def _menu_import(self, context):
    self.layout.operator("import_anything.import_bundle", text="DAZ / Poser Bundle (ImportAnything)")


CLASSES = (IMPORT_ANYTHING_PT_panel, IMPORT_ANYTHING_FH_bundle)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.TOPBAR_MT_file_import.append(_menu_import)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(_menu_import)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
