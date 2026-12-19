"""Operators: import bundles, the Genesis 9 conversions, and library upkeep.

Each reads what it needs on the main thread, then hands plain values to a background job."""
import io
import os

import bpy
from bpy.props import BoolProperty, CollectionProperty, FloatProperty, IntProperty, StringProperty
from bpy.types import OperatorFileListElement

from . import common, jobs
from .. import archive, cli
from ..constants import MANIFEST_NAME
from ..convert import launcher
from ..extract import Limits
from ..importer import import_many
from ..library import scan_library

LABELS = {"refit": "Genesis 9 refit", "characters": "Character conversion", "poser": "Poser conversion",
          "humanoid": "Humanoid conversion"}
SUMMARIES = {"refit": launcher.summarize, "characters": launcher.summarize_characters,
             "poser": launcher.summarize_poser, "humanoid": launcher.summarize_humanoid}
BUNDLE_EXTS = (".zip", ".rar", ".7z")
MODEL_EXTS = (".glb", ".gltf", ".obj")


def _convert(job, what, out, library, bases, run, written_to=None, **kw):
    """Run one conversion in the background Blender; its summary goes into ``out``."""
    if not run["layfigure"]:
        out.write(f"{LABELS[what]} not run: {run['why']}\n")
        return None
    job.log(f"{LABELS[what]}...")
    try:
        result = getattr(launcher, what)(library, extra_roots=bases, blender=run["blender"],
                                         layfigure=run["layfigure"], env=run["env"], progress=job.log,
                                         cancel=job.cancel, **kw)
    except launcher.RefitUnavailable as exc:
        out.write(f"{LABELS[what]} not run: {exc}\n")
        return None
    written_to = written_to or library
    if what == "humanoid":
        if os.path.isfile(os.path.join(written_to, MANIFEST_NAME)) and result.get("files"):
            scan_library(written_to)         # the sources are not library files: nothing to register them with
    else:
        cli._record_converted(written_to, result)
    out.write(SUMMARIES[what](result) + "\n")
    return result


def _setup(op):
    """(library, bases, run options) or None after reporting what is missing."""
    p = common.prefs()
    try:
        library, bases = common.require_library(p)
    except common.SetupError as exc:
        op.report({"ERROR"}, str(exc))
        return None
    run, why = common.run_options(p)
    run["why"] = why
    return library, bases, run


def _start(op, title, work, on_done=None):
    try:
        jobs.start(title, work, on_done)
    except RuntimeError as exc:
        op.report({"ERROR"}, str(exc))
        return {"CANCELLED"}
    op.report({"INFO"}, f"{title} started; progress is in the Layfigure Import panel")
    return {"FINISHED"}


def _done_refresh(_job):
    common.refresh_layfigure()


def _done_import(job):
    """After an import: refresh Layfigure, then offer to archive the imported files (True: asked)."""
    common.refresh_layfigure()
    sources = job.data.get("archivable") or []
    win = jobs.main_window()
    if not sources or win is None:
        return False
    lines = [ln for ln in job.report.splitlines() if " source(s) " in ln]
    with bpy.context.temp_override(window=win, screen=win.screen):
        bpy.ops.layfigure_import.archive_sources(
            "INVOKE_DEFAULT", sources="\n".join(sources), library=job.data["library"],
            summary=f"{job.title} {job.status}" + (f": {lines[-1]}" if lines else ""))
    return True


class _Job:
    @classmethod
    def poll(cls, context):
        return not jobs.running()


class _Files:
    """Several files picked in the file browser, or dropped on Blender."""
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})
    files: CollectionProperty(type=OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})

    def picked(self, exts):
        names = [f.name for f in self.files if f.name]
        paths = [os.path.join(self.directory, n) for n in names] if names else (
            [self.filepath] if self.filepath and not os.path.isdir(self.filepath) else [])
        return [os.path.abspath(p) for p in paths if p.lower().endswith(exts)]

    def invoke(self, context, event):
        if self.files or self.filepath:      # dropped on Blender: just confirm the options
            return context.window_manager.invoke_props_dialog(self)
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}


# -- import -----------------------------------------------------------------------------------
class LAYFIGURE_IMPORT_OT_import(_Job, _Files, bpy.types.Operator):
    bl_idname = "layfigure_import.import_bundle"
    bl_label = "Import Content Bundle"
    bl_description = ("Unpack DAZ Studio / Poser bundles (.zip, .rar, .7z or a folder) into the library, "
                      "then bring older items and characters onto Genesis 9")
    bl_options = {"REGISTER"}

    filter_glob: StringProperty(default="*.zip;*.rar;*.7z", options={"HIDDEN"})
    filter_folder: BoolProperty(default=True, options={"HIDDEN"})
    import_folder: BoolProperty(
        name="Import This Folder", default=False,
        description="Import the folder shown (an already unpacked bundle) instead of the selected files")
    overwrite: BoolProperty(name="Overwrite", description="Replace library files whose content differs "
                            "(default: keep the existing file and warn)")
    dry_run: BoolProperty(name="Dry Run", description="Only report what would be done")
    convert_models: BoolProperty(name="Loose Models to Props", default=True,
                                 description="Turn a loose .obj with its .mtl and textures into a DSON prop")
    model_scale: FloatProperty(name="Model Height", default=100.0, min=1.0,
                               description="Height in centimetres for a loose model with no real-world size")
    refit: BoolProperty(name="Refit to Genesis 9", default=True,
                        description="Afterwards, convert older-generation wearables to Genesis 9")
    characters: BoolProperty(name="Characters to Genesis 9", default=True,
                             description="Afterwards, convert older-generation characters to Genesis 9")
    max_depth: IntProperty(name="Archive Depth", default=Limits.max_depth, min=0, max=10,
                           description="How many levels of archives inside archives to unpack")
    verbose: BoolProperty(name="List Every File", description="List every file action in the report")

    def draw(self, context):
        col = self.layout.column()
        for prop in ("import_folder", "overwrite", "dry_run", "convert_models", "model_scale", "refit",
                     "characters", "max_depth", "verbose"):
            col.prop(self, prop)

    def execute(self, context):
        setup = _setup(self)
        if not setup:
            return {"CANCELLED"}
        library, bases, run = setup
        if self.import_folder:
            sources = [os.path.abspath(bpy.path.abspath(self.directory))]
        else:
            sources = self.picked(BUNDLE_EXTS)
            if not sources and self.filepath and os.path.isdir(self.filepath):
                sources = [os.path.abspath(self.filepath)]       # a folder dropped on Blender
        if not sources:
            self.report({"ERROR"}, "Pick .zip / .rar / .7z files, or tick Import This Folder")
            return {"CANCELLED"}
        opts = dict(overwrite=self.overwrite, dry_run=self.dry_run, limits=Limits(max_depth=self.max_depth),
                    convert_models=self.convert_models, model_scale=self.model_scale)
        after = [w for w, on in (("refit", self.refit), ("characters", self.characters)) if on]
        dry_run, verbose = self.dry_run, self.verbose

        def work(job):
            out, reports, told = io.StringIO(), [], set()
            for i, src in enumerate(sources, 1):
                if job.cancel.is_set():
                    out.write(f"cancelled before {src}\n")
                    break
                job.log(f"importing {i}/{len(sources)}: {os.path.basename(src)}")
                r = import_many([src], library, **opts)[0]
                reports.append(r)
                cli._print_report(r, verbose, out)
                for w in r.library_warnings:
                    if w not in told:
                        told.add(w)
                        out.write(f"library warning: {w}\n")
            ok = sum(1 for r in reports if r.ok)
            out.write(f"{ok} of {len(sources)} source(s) {'planned' if dry_run else 'imported'} into {library}\n")
            if ok and not dry_run:
                within = cli.imported_files(reports)       # convert what was just imported, not the library
                for what in after:
                    if job.cancel.is_set():
                        break
                    out.write("\n")
                    if not within:
                        out.write(f"{LABELS[what]}: nothing in the imported bundle(s) to bring onto Genesis 9\n")
                        continue
                    _convert(job, what, out, library, bases, run, within=within)
            job.data["archivable"] = [] if dry_run else archive.archivable(reports)
            job.data["library"] = library
            return out.getvalue()

        n = len(sources)
        return _start(self, f"Import of {n} bundle{'s' if n > 1 else ''}", work, _done_import)


# -- conversions ------------------------------------------------------------------------------
class _Convert(_Job):
    what = ""
    overwrite: BoolProperty(name="Redo Converted", description="Convert again what was converted before")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def options(self):
        return {}

    def execute(self, context):
        setup = _setup(self)
        if not setup:
            return {"CANCELLED"}
        library, bases, run = setup
        if not run["layfigure"]:
            self.report({"ERROR"}, f"{LABELS[self.what]} needs Layfigure: {run['why']}")
            return {"CANCELLED"}
        what, kw = self.what, dict(self.options(), overwrite=self.overwrite)

        def work(job):
            out = io.StringIO()
            _convert(job, what, out, library, bases, run, **kw)
            return out.getvalue()

        return _start(self, LABELS[what], work, _done_refresh)


class LAYFIGURE_IMPORT_OT_refit(_Convert, bpy.types.Operator):
    bl_idname = "layfigure_import.refit"
    bl_label = "Refit Wearables to Genesis 9"
    bl_description = "Convert the library's older-generation clothing, hair and props to Genesis 9"
    what = "refit"


class LAYFIGURE_IMPORT_OT_characters(_Convert, bpy.types.Operator):
    bl_idname = "layfigure_import.characters"
    bl_label = "Characters to Genesis 9"
    bl_description = "Convert the library's Genesis 1, 2, 3 and 8 characters to Genesis 9 characters"
    what = "characters"

    resolution: IntProperty(name="Skin Resolution", default=2048, min=256, max=8192,
                            description="Size of the baked skin maps, in pixels")
    bake: BoolProperty(name="Bake Skin", default=True, description="Bake the skin too, not only the shape")

    def options(self):
        return {"resolution": self.resolution, "bake": self.bake}


class LAYFIGURE_IMPORT_OT_poser(_Convert, bpy.types.Operator):
    bl_idname = "layfigure_import.poser"
    bl_label = "Poser Items to Genesis 9"
    bl_description = "Convert the library's Poser generation-4 items to Genesis 9"
    what = "poser"


class LAYFIGURE_IMPORT_OT_humanoid(_Job, _Files, bpy.types.Operator):
    bl_idname = "layfigure_import.humanoid"
    bl_label = "Generated Humanoid to Genesis 9"
    bl_description = ("Turn generated humanoid models (.glb, .gltf, .obj: one textured mesh) into Genesis 9 "
                      "garments, hair, morphs and a character preset")

    filter_glob: StringProperty(default="*.glb;*.gltf;*.obj", options={"HIDDEN"})
    result_name: StringProperty(name="Name",
                                description="Name for the result (one model only; default: from the file)")
    faces: IntProperty(name="Faces", default=200000, min=1000, description="Size of the rigged copy")
    head: BoolProperty(name="Head Morph", default=True,
                       description="Make a Genesis 9 head morph (needs the optional MediaPipe Python)")
    overwrite: BoolProperty(name="Redo Converted", description="Convert again what was converted before")

    def execute(self, context):
        setup = _setup(self)
        if not setup:
            return {"CANCELLED"}
        library, bases, run = setup
        if not run["layfigure"]:
            self.report({"ERROR"}, f"{LABELS['humanoid']} needs Layfigure: {run['why']}")
            return {"CANCELLED"}
        models = self.picked(MODEL_EXTS)
        if not models:
            self.report({"ERROR"}, "Pick .glb, .gltf or .obj models")
            return {"CANCELLED"}
        if self.result_name and len(models) > 1:
            self.report({"ERROR"}, "A name is for one model; pick one model, or leave the name empty")
            return {"CANCELLED"}
        kw = dict(models=models, name=self.result_name or None, faces=self.faces, head=self.head, overwrite=self.overwrite)

        def work(job):
            out = io.StringIO()
            _convert(job, "humanoid", out, library, bases, run, **kw)
            return out.getvalue()

        return _start(self, LABELS["humanoid"], work, _done_refresh)


# -- library upkeep ---------------------------------------------------------------------------
class LAYFIGURE_IMPORT_OT_scan(_Job, bpy.types.Operator):
    bl_idname = "layfigure_import.scan"
    bl_label = "Rescan Library"
    bl_description = f"Rebuild the library's {MANIFEST_NAME} from what is on disk"

    def execute(self, context):
        setup = _setup(self)
        if not setup:
            return {"CANCELLED"}
        library = setup[0]

        def work(job):
            job.log(f"scanning {library}")
            return cli.scan_summary(library, scan_library(library))

        return _start(self, "Library scan", work, _done_refresh)


class LAYFIGURE_IMPORT_OT_doctor(_Job, bpy.types.Operator):
    bl_idname = "layfigure_import.doctor"
    bl_label = "Check Library"
    bl_description = ("Find folders and files whose names differ only in case (they break on Windows and "
                      "in case-insensitive lookups)")

    fix: BoolProperty(name="Fix", description="Merge the colliding folders and files")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        setup = _setup(self)
        if not setup:
            return {"CANCELLED"}
        library, fix = setup[0], self.fix

        def work(job):
            job.log(f"checking {library}")
            text = cli.doctor_summary(cli.doctor(library, fix=fix))
            return text.replace("re-run with --fix", "run Check Library again with Fix ticked").replace(
                "run 'scan'", "run Rescan Library")

        return _start(self, "Library check", work)


class LAYFIGURE_IMPORT_OT_archive(_Job, bpy.types.Operator):
    bl_idname = "layfigure_import.archive_sources"
    bl_label = "Archive Imported Files"
    bl_description = "Move the imported bundle files into the library's archive folder"
    bl_options = {"INTERNAL"}

    sources: StringProperty(options={"HIDDEN", "SKIP_SAVE"})       # one path per line
    library: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    summary: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    def paths(self):
        return [p for p in self.sources.splitlines() if p]

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(
            self, width=460, title="Archive the imported files?", confirm_text="Archive")

    def draw(self, context):
        col = self.layout.column(align=True)
        if self.summary:
            col.label(text=self.summary, icon="CHECKMARK")
            col.separator()
        col.label(text=f"Move into {archive.archive_dir(self.library)}:")
        paths = self.paths()
        for p in paths[:10]:
            col.label(text=os.path.basename(p), icon="FILE_ARCHIVE")
        if len(paths) > 10:
            col.label(text=f"... and {len(paths) - 10} more")
        col.separator()
        col.label(text="Cancel leaves them where they are.", icon="INFO")
        self.layout.operator("layfigure_import.show_report", icon="TEXT")

    def execute(self, context):
        sources, library = self.paths(), self.library
        if not sources or not library:
            return {"CANCELLED"}

        def work(job):
            job.log(f"archiving {len(sources)} file(s)")
            return archive.summary(archive.archive_sources(sources, library), library)

        return _start(self, "Archive", work)


# -- job control ------------------------------------------------------------------------------
class LAYFIGURE_IMPORT_OT_cancel(bpy.types.Operator):
    bl_idname = "layfigure_import.cancel"
    bl_label = "Cancel"
    bl_description = "Stop the running job (an import stops after the current bundle)"

    @classmethod
    def poll(cls, context):
        return jobs.running()

    def execute(self, context):
        jobs.cancel()
        return {"FINISHED"}


class LAYFIGURE_IMPORT_OT_show_report(bpy.types.Operator):
    bl_idname = "layfigure_import.show_report"
    bl_label = "Show Report"
    bl_description = "Open the last job's report in a Text Editor window"

    @classmethod
    def poll(cls, context):
        return jobs.report_text() is not None

    def execute(self, context):
        text = jobs.report_text()
        for win in context.window_manager.windows:
            for area in win.screen.areas:
                if area.type == "TEXT_EDITOR":
                    area.spaces.active.text = text
                    return {"FINISHED"}
        bpy.ops.wm.window_new()
        area = context.window_manager.windows[-1].screen.areas[0]
        area.ui_type = "TEXT_EDITOR"
        area.spaces.active.text = text
        return {"FINISHED"}


CLASSES = (LAYFIGURE_IMPORT_OT_import, LAYFIGURE_IMPORT_OT_refit, LAYFIGURE_IMPORT_OT_characters,
           LAYFIGURE_IMPORT_OT_poser, LAYFIGURE_IMPORT_OT_humanoid, LAYFIGURE_IMPORT_OT_scan,
           LAYFIGURE_IMPORT_OT_doctor, LAYFIGURE_IMPORT_OT_archive, LAYFIGURE_IMPORT_OT_cancel, LAYFIGURE_IMPORT_OT_show_report)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
