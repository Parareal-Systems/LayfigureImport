"""One background job at a time, so imports and conversions (minutes, sometimes) do not freeze Blender.

The work runs in a thread and must not touch bpy: it gets plain values read beforehand on the main
thread. A timer keeps the panel up to date, and when the job ends puts its report in the
"Layfigure Import Report" text and calls ``on_done`` on the main thread.
"""
import threading
import time
import traceback

import bpy

TEXT_NAME = "Layfigure Import Report"

_job = None


class Job:
    def __init__(self, title, work, on_done=None):
        self.title = title
        self.work = work
        self.on_done = on_done
        self.cancel = threading.Event()
        self.status = "running"            # running | done | failed | cancelled
        self.report = ""
        self.started = time.monotonic()
        self.ended = None
        self.data = {}                       # what the work leaves for on_done
        self._lines = []
        self._lock = threading.Lock()

    def log(self, line):
        """A progress line, for the panel and the system console. Safe from the worker thread."""
        with self._lock:
            self._lines.append(line)
            del self._lines[:-50]
        print("Layfigure Import:", line, flush=True)

    @property
    def last_line(self):
        with self._lock:
            return self._lines[-1] if self._lines else ""

    @property
    def seconds(self):
        return int((self.ended or time.monotonic()) - self.started)

    def _run(self):
        try:
            self.report = self.work(self) or ""
            self.status = "cancelled" if self.cancel.is_set() else "done"
        except Exception:
            self.report += "\n" + traceback.format_exc()
            self.status = "cancelled" if self.cancel.is_set() else "failed"
        self.ended = time.monotonic()


def current():
    return _job


def running():
    return _job is not None and _job.status == "running"


def start(title, work, on_done=None):
    """Run ``work(job) -> report text`` in the background."""
    global _job
    if running():
        raise RuntimeError(f"{_job.title} is still running")
    _job = Job(title, work, on_done)
    threading.Thread(target=_job._run, name="Layfigure Import", daemon=True).start()
    if not bpy.app.timers.is_registered(_poll):
        bpy.app.timers.register(_poll, first_interval=0.5)
    _redraw()
    return _job


def cancel():
    if running():
        _job.cancel.set()
        _job.log("cancelling...")


def _redraw():
    wm = bpy.context.window_manager
    for win in (wm.windows if wm else ()):
        for area in win.screen.areas:
            if area.type in ("VIEW_3D", "PREFERENCES", "TEXT_EDITOR"):
                area.tag_redraw()


def _poll():
    _redraw()
    if _job is None:
        return None
    if _job.status == "running":
        return 0.5
    _finish(_job)
    return None


def report_text():
    return bpy.data.texts.get(TEXT_NAME)


def _finish(job):
    text = report_text() or bpy.data.texts.new(TEXT_NAME)
    text.clear()
    text.write(f"{job.title}: {job.status} after {job.seconds} s\n\n{job.report}")
    print(f"Layfigure Import: {job.title} {job.status}; the report is in the text '{TEXT_NAME}'", flush=True)
    if job.on_done and job.status == "done":
        try:
            if job.on_done(job):             # it showed its own dialog
                return
        except Exception:
            traceback.print_exc()
    _notify(job)


def main_window():
    """A window to show a dialog in, or None (background mode). Timers run with none in context."""
    wm = bpy.context.window_manager
    if bpy.app.background or wm is None:
        return None
    return bpy.context.window or next(iter(wm.windows), None)


def _notify(job):
    icon = {"done": "CHECKMARK", "failed": "ERROR", "cancelled": "CANCEL"}.get(job.status, "INFO")

    def draw(menu, _context):
        lines = [ln for ln in job.report.strip().splitlines() if ln.strip()]
        for ln in lines[:12]:
            menu.layout.label(text=ln[:120])
        if len(lines) > 12:
            menu.layout.label(text=f"... {len(lines) - 12} more line(s)")
        menu.layout.operator("layfigure_import.show_report", icon="TEXT")

    # A popup needs a window (without one Blender crashes); timers run with none in context, so lend the first.
    wm = bpy.context.window_manager
    win = main_window()
    if win is None:
        return                               # nowhere to show it; the text and the console have it
    try:
        with bpy.context.temp_override(window=win, screen=win.screen):
            wm.popup_menu(draw, title=f"{job.title}: {job.status}", icon=icon)
    except Exception:
        pass


def stop():
    """On unregister: cancel what is running and drop the timer."""
    cancel()
    if bpy.app.timers.is_registered(_poll):
        bpy.app.timers.unregister(_poll)
