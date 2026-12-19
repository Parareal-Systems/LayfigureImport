"""The Blender extension: preferences, operators and the Layfigure Import panel. Imports bpy."""
from . import jobs, ops, prefs, ui


def register():
    prefs.register()
    ops.register()
    ui.register()


def unregister():
    jobs.stop()
    ui.unregister()
    ops.unregister()
    prefs.unregister()
