import bpy

from . import common, jobs


class LAYFIGURE_IMPORT_PT_panel(bpy.types.Panel):
    bl_label = "Layfigure Import"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Layfigure Import"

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
                row.operator("layfigure_import.cancel", icon="CANCEL")
            row.operator("layfigure_import.show_report", icon="TEXT")

        layout.operator("layfigure_import.import_bundle", icon="IMPORT")
        box = layout.box()
        box.label(text="To Genesis 9")
        col = box.column(align=True)
        col.operator("layfigure_import.refit", text="Refit Wearables")
        col.operator("layfigure_import.characters", text="Characters")
        col.operator("layfigure_import.poser", text="Poser Items")
        col.operator("layfigure_import.humanoid", text="Generated Humanoid...")
        row = layout.row(align=True)
        row.operator("layfigure_import.scan", icon="FILE_REFRESH")
        row.operator("layfigure_import.doctor", icon="VIEWZOOM")


class LAYFIGURE_IMPORT_FH_bundle(bpy.types.FileHandler):
    """Drop a .zip / .rar / .7z on Blender to import it."""
    bl_idname = "LAYFIGURE_IMPORT_FH_bundle"
    bl_label = "DAZ / Poser content bundle"
    bl_import_operator = "layfigure_import.import_bundle"
    bl_file_extensions = ".zip;.rar;.7z"

    @classmethod
    def poll_drop(cls, context):
        return context.area is not None and context.area.type == "VIEW_3D"


def _menu_import(self, context):
    self.layout.operator("layfigure_import.import_bundle", text="DAZ / Poser Bundle (Layfigure Import)")


CLASSES = (LAYFIGURE_IMPORT_PT_panel, LAYFIGURE_IMPORT_FH_bundle)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.TOPBAR_MT_file_import.append(_menu_import)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(_menu_import)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
