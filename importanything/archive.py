"""Put imported bundle files away in the library's ``archive/`` folder.

Only files are moved (an imported folder stays where it is). A split RAR (``name.part1.rar``,
``name.part2.rar``, ...) moves as a set. A file the archive already holds byte for byte is
removed instead of stored twice; a different file of the same name is stored as ``name (2).zip``.
The ``archive/`` folder is not library content: scans skip it.
"""
from __future__ import annotations

import filecmp
import os
import re
import shutil
from pathlib import Path
from typing import Iterable, List

from .constants import ARCHIVE_DIRNAME

_RAR_PART = re.compile(r"^(?P<stem>.+)\.part\d+\.rar$", re.IGNORECASE)


def archive_dir(library) -> Path:
    """``<library>/archive``, or the spelling the library already has (``Archive``, ...)."""
    library = Path(library)
    if library.is_dir():
        with os.scandir(library) as entries:
            for entry in entries:
                if entry.is_dir() and entry.name.lower() == ARCHIVE_DIRNAME:
                    return library / entry.name
    return library / ARCHIVE_DIRNAME


def archivable(reports) -> List[str]:
    """Sources of the reports that were imported (not planned or failed) and are files."""
    return [r.source for r in reports if r.status == "imported" and os.path.isfile(r.source)]


def _set_of(src: Path) -> List[Path]:
    """The file, or every part of a split RAR it belongs to."""
    m = _RAR_PART.match(src.name)
    if not m:
        return [src]
    stem = m.group("stem").lower()
    parts = []
    for p in src.parent.iterdir():
        pm = _RAR_PART.match(p.name)
        if pm and pm.group("stem").lower() == stem and p.is_file():
            parts.append(p)
    return sorted(parts, key=lambda p: p.name.lower()) or [src]


def _split(name: str):
    """(base, ending) with the ending kept whole: ``x.part2.rar`` -> (``x``, ``.part2.rar``)."""
    m = _RAR_PART.match(name)
    if m:
        return m.group("stem"), name[len(m.group("stem")):]
    return os.path.splitext(name)


def _names(folder: Path, parts: List[Path]) -> dict:
    """Where each part goes: its own name, or for a clash with a different file, ``base (n)`` with the
    same ``n`` for the whole set. Parts already archived byte for byte map to None (just remove)."""
    def same(part, dest):
        return dest.is_file() and filecmp.cmp(part, dest, shallow=False)

    clash = [p for p in parts if (folder / p.name).exists() and not same(p, folder / p.name)]
    if not clash:
        return {p: (None if (folder / p.name).exists() else folder / p.name) for p in parts}
    n = 2
    while any((folder / ("%s (%d)%s" % (_split(p.name)[0], n, _split(p.name)[1]))).exists() for p in parts):
        n += 1
    return {p: folder / ("%s (%d)%s" % (_split(p.name)[0], n, _split(p.name)[1])) for p in parts}


def archive_source(source, library) -> List[dict]:
    """Move ``source`` (and its other RAR parts) into the library's archive.

    Returns one record per file: ``{"source", "status", "archived"?, "reason"?, "error"?}`` with
    status ``archived``, ``duplicate`` (already in the archive: the source was removed), ``skipped``
    or ``failed``."""
    src = Path(source)
    folder = archive_dir(library)
    if not src.is_file():
        why = "a folder: left where it is" if src.is_dir() else "no longer there"
        return [{"source": str(src), "status": "skipped", "reason": why}]
    try:
        if folder.resolve() in src.resolve().parents:
            return [{"source": str(src), "status": "skipped", "reason": "already in the archive"}]
    except OSError:
        pass
    parts = _set_of(src)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        targets = _names(folder, parts)
    except OSError as exc:
        return [{"source": str(p), "status": "failed", "error": str(exc)} for p in parts]
    out = []
    for part in parts:
        rec = {"source": str(part)}
        dest = targets[part]
        try:
            if dest is None:
                part.unlink()
                rec.update(status="duplicate", archived=str(folder / part.name))
            else:
                shutil.move(str(part), str(dest))
                rec.update(status="archived", archived=str(dest))
        except OSError as exc:
            rec.update(status="failed", error=str(exc))
        out.append(rec)
    return out


def archive_sources(sources: Iterable, library) -> List[dict]:
    done, out = set(), []
    for s in sources:
        key = os.path.abspath(str(s))
        if key in done:
            continue
        for rec in archive_source(s, library):
            done.add(os.path.abspath(rec["source"]))
            out.append(rec)
    return out


def summary(records: List[dict], library) -> str:
    folder = archive_dir(library)
    moved = [r for r in records if r["status"] == "archived"]
    dup = [r for r in records if r["status"] == "duplicate"]
    lines = [f"Archive ({folder}): {len(moved)} moved, {len(dup)} already there (removed), "
             f"{sum(r['status'] == 'skipped' for r in records)} skipped, "
             f"{sum(r['status'] == 'failed' for r in records)} failed"]
    for r in records:
        if r["status"] == "archived":
            lines.append(f"  {r['source']} -> {os.path.basename(r['archived'])}")
        elif r["status"] == "duplicate":
            lines.append(f"  {r['source']}: identical to {os.path.basename(r['archived'])}, removed")
        elif r["status"] == "skipped":
            lines.append(f"  skipped {r['source']}: {r['reason']}")
        else:
            lines.append(f"  FAILED {r['source']}: {r['error']}")
    return "\n".join(lines) + "\n"
