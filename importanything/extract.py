"""Safe archive extraction into a staging directory.

``.zip`` is handled with the standard library; ``.rar`` and ``.7z`` (and zips
using compression methods the stdlib lacks) go through external tools:
``7z`` first, then ``unrar`` / ``bsdtar`` where applicable.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from .constants import ext_of
from .errors import ExtractionError, NoExtractorError, UnsupportedFormatError

GIB = 1024 ** 3

_WIN_ILLEGAL = re.compile(r'[<>:"|?*\\\x00-\x1f]')
_WIN_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.I)
_DRIVE = re.compile(r"^[A-Za-z]:")


def sanitize_component(name: str) -> str:
    """Make one path component legal on NTFS mounted with ``windows_names``.

    Replaces ``< > : " | ? * \\`` and control characters with ``_``, strips
    trailing dots/spaces, and defuses reserved device names (CON, NUL, ...).
    Also normalises to Unicode NFC (macOS zips use NFD).
    """
    out = unicodedata.normalize("NFC", name)
    out = _WIN_ILLEGAL.sub("_", out)
    out = out.rstrip(" .")
    if not out:
        out = "_"
    if _WIN_RESERVED.match(out):
        out = "_" + out
    return out


@dataclass
class Limits:
    """Guards against absurd archives (zip bombs, runaway nesting)."""
    max_total_bytes: int = 200 * GIB    # unpacked size of one bundle, nested included
    max_file_bytes: int = 64 * GIB      # a single unpacked file
    max_entries: int = 1_000_000        # files + folders, nested included
    max_depth: int = 3                  # archives inside archives


@dataclass
class Budget:
    """Running totals for one bundle, shared by nested archives."""
    limits: Limits = field(default_factory=Limits)
    bytes_used: int = 0
    entries_used: int = 0

    def add_entries(self, n: int) -> None:
        self.entries_used += n
        if self.entries_used > self.limits.max_entries:
            raise ExtractionError(
                "archive has too many entries (limit %d)" % self.limits.max_entries)

    def check_declared(self, total: int, biggest: int, dest: Path) -> None:
        if biggest > self.limits.max_file_bytes:
            raise ExtractionError(
                "archive contains a file of %d bytes (limit %d)"
                % (biggest, self.limits.max_file_bytes))
        if self.bytes_used + total > self.limits.max_total_bytes:
            raise ExtractionError(
                "archive unpacks to %d bytes (limit %d)"
                % (self.bytes_used + total, self.limits.max_total_bytes))
        try:
            free = shutil.disk_usage(dest).free
        except OSError:
            return
        if total > free:
            raise ExtractionError(
                "not enough free space in staging dir %s: need %d bytes, have %d"
                % (dest, total, free))

    def add_bytes(self, n: int) -> None:
        self.bytes_used += n
        if self.bytes_used > self.limits.max_total_bytes:
            raise ExtractionError(
                "unpacked data exceeds limit of %d bytes" % self.limits.max_total_bytes)


# --------------------------------------------------------------------------
# format detection
# --------------------------------------------------------------------------

def detect_kind(path) -> str:
    """Return 'zip', 'rar', '7z', 'exe' or 'unknown' (magic first, then name)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
    except OSError:
        head = b""
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return "zip"
    if head[:6] == b"Rar!\x1a\x07":
        return "rar"
    if head[:6] == b"7z\xbc\xaf\x27\x1c":
        return "7z"
    if head[:2] == b"MZ":
        return "exe"
    return {".zip": "zip", ".rar": "rar", ".7z": "7z", ".exe": "exe"}.get(
        ext_of(os.path.basename(str(path))), "unknown")


def find_tool(name: str) -> Optional[str]:
    """Locate an external extractor.  Overridable in tests."""
    if name == "7z":
        for cand in ("/usr/bin/7z", "7z", "7zz", "7za", "7zr"):
            p = cand if os.path.isabs(cand) and os.access(cand, os.X_OK) else shutil.which(cand)
            if p:
                return p
        return None
    return shutil.which(name)


def available_extractors(kind: str) -> List[str]:
    order = {"rar": ["7z", "unrar", "bsdtar"],
             "7z": ["7z", "bsdtar"],
             "zip": ["7z", "bsdtar"]}.get(kind, [])
    return [t for t in order if find_tool(t)]


# --------------------------------------------------------------------------
# path safety
# --------------------------------------------------------------------------

def safe_parts(name: str) -> Tuple[Optional[List[str]], Optional[str]]:
    """Split an archive member name into safe components.

    Returns ``(parts, None)`` or ``(None, reason)`` when the entry must be
    rejected.  ``parts`` may be empty (entry is "." or the archive root).
    Backslashes are treated as separators.
    """
    norm = name.replace("\\", "/")
    if "\x00" in norm:
        return None, "NUL byte in name"
    if norm.startswith("/") or _DRIVE.match(norm):
        return None, "absolute path"
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None, "path traversal ('..')"
    return parts, None


def _zip_member_name(info: zipfile.ZipInfo) -> str:
    name = info.filename
    if not info.flag_bits & 0x800:
        # zipfile decoded the raw bytes as cp437.  Many tools write UTF-8
        # without setting the flag; prefer UTF-8 when the bytes are valid.
        try:
            raw = name.encode("cp437")
            if any(b >= 0x80 for b in raw):
                name = raw.decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return name


_STDLIB_ZIP_METHODS = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED,
                       zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA}


def _extract_zip(path: Path, dest: Path, budget: Budget, warnings: List[str]) -> None:
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ExtractionError("cannot open zip %s: %s" % (path.name, exc))
    with zf:
        infos = zf.infolist()
        budget.add_entries(len(infos))
        if any(i.flag_bits & 0x1 for i in infos):
            raise ExtractionError("zip %s is password-protected" % path.name)
        files = [i for i in infos if not i.is_dir()]
        if any(i.compress_type not in _STDLIB_ZIP_METHODS for i in files):
            # e.g. Deflate64, written by Windows Explorer for large files.
            _extract_external(path, dest, "zip", budget, warnings)
            return
        budget.check_declared(sum(i.file_size for i in files),
                              max((i.file_size for i in files), default=0), dest)
        made_dirs = set()
        for info in infos:
            raw_name = _zip_member_name(info)
            parts, reason = safe_parts(raw_name)
            if parts is None:
                warnings.append("skipped unsafe archive entry %r (%s)" % (raw_name, reason))
                continue
            if not parts:
                continue
            mode = info.external_attr >> 16
            if mode and stat.S_ISLNK(mode):
                warnings.append("skipped symlink entry %r" % raw_name)
                continue
            clean = [sanitize_component(p) for p in parts]
            if clean != parts:
                warnings.append("renamed %r to %r (characters not allowed on NTFS)"
                                % ("/".join(parts), "/".join(clean)))
            target = dest.joinpath(*clean)
            is_dir = info.is_dir() or raw_name.endswith("\\")
            try:
                if is_dir:
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if target.parent not in made_dirs:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    made_dirs.add(target.parent)
                written = 0
                with zf.open(info) as src, open(target, "wb") as out:
                    while True:
                        chunk = src.read(1 << 20)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > budget.limits.max_file_bytes:
                            raise ExtractionError(
                                "entry %r exceeds the per-file size limit" % raw_name)
                        budget.add_bytes(len(chunk))
                        out.write(chunk)
            except ExtractionError:
                raise
            except (zipfile.BadZipFile, EOFError, RuntimeError, NotImplementedError,
                    ValueError) as exc:
                raise ExtractionError("zip %s is corrupt at %r: %s"
                                      % (path.name, raw_name, exc))
            except OSError as exc:
                warnings.append("could not extract %r: %s" % (raw_name, exc))


# --------------------------------------------------------------------------
# external tools
# --------------------------------------------------------------------------

def _run(cmd: List[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("LC_ALL", "C.UTF-8")
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env)


def _tail(data: bytes, lines: int = 6) -> str:
    text = data.decode("utf-8", errors="replace").strip().splitlines()
    return " | ".join(l.strip() for l in text[-lines:] if l.strip())


def _7z_list(tool: str, path: Path) -> List[dict]:
    proc = _run([tool, "l", "-slt", "-ba", "-sccUTF-8", "-p", "--", str(path)])
    if proc.returncode >= 2:
        raise ExtractionError("7z cannot read %s: %s"
                              % (path.name, _tail(proc.stderr) or _tail(proc.stdout)))
    entries, cur = [], {}
    for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            if cur:
                entries.append(cur)
                cur = {}
            continue
        key, sep, val = line.partition(" = ")
        if sep:
            cur[key.strip()] = val
        elif line.endswith(" ="):
            cur[line[:-2].strip()] = ""
    if cur:
        entries.append(cur)
    return [e for e in entries if "Path" in e]


def _7z_entry_is_link(e: dict) -> bool:
    if e.get("Symbolic Link") or e.get("Hard Link"):
        return True
    attrs = e.get("Attributes", "")
    # unix-style attributes look like "A_ lrwxrwxrwx"
    return bool(re.search(r"(^|\s)l[rwxst-]{9}", attrs))


def _extract_7z_tool(tool: str, path: Path, dest: Path, budget: Budget,
                     warnings: List[str]) -> None:
    entries = _7z_list(tool, path)
    if any(e.get("Encrypted") == "+" for e in entries):
        raise ExtractionError("%s is password-protected" % path.name)
    budget.add_entries(len(entries))
    sizes = []
    for e in entries:
        try:
            sizes.append(int(e.get("Size") or 0))
        except ValueError:
            sizes.append(0)
    budget.check_declared(sum(sizes), max(sizes, default=0), dest)
    cmd = [tool, "x", "-y", "-bd", "-p", "-sccUTF-8", "-o" + str(dest)]
    links = [e["Path"] for e in entries if _7z_entry_is_link(e)]
    exclude_file = None
    if links:
        exclude_file = dest.parent / (dest.name + ".exclude.txt")
        exclude_file.write_text("\n".join(links) + "\n", encoding="utf-8")
        cmd += ["-scsUTF-8", "-x@" + str(exclude_file)]
        warnings.append("skipped %d link entr%s in %s"
                        % (len(links), "y" if len(links) == 1 else "ies", path.name))
    cmd += ["--", str(path)]
    try:
        proc = _run(cmd)
    finally:
        if exclude_file is not None:
            try:
                exclude_file.unlink()
            except OSError:
                pass
    if proc.returncode == 1:
        warnings.append("7z reported warnings for %s: %s" % (path.name, _tail(proc.stderr)))
    elif proc.returncode != 0:
        raise ExtractionError("7z failed on %s (exit %d): %s"
                              % (path.name, proc.returncode,
                                 _tail(proc.stderr) or _tail(proc.stdout)))


def _extract_unrar(tool: str, path: Path, dest: Path, budget: Budget,
                   warnings: List[str]) -> None:
    proc = _run([tool, "x", "-y", "-p-", "-o+", "-c-", "-idq", "--", str(path),
                 str(dest) + os.sep])
    if proc.returncode != 0:
        raise ExtractionError("unrar failed on %s (exit %d): %s"
                              % (path.name, proc.returncode,
                                 _tail(proc.stderr) or _tail(proc.stdout)))


def _extract_bsdtar(tool: str, path: Path, dest: Path, budget: Budget,
                    warnings: List[str]) -> None:
    # bsdtar refuses '..' and absolute paths unless -P is given.
    proc = _run([tool, "-x", "-f", str(path), "-C", str(dest)])
    if proc.returncode != 0:
        raise ExtractionError("bsdtar failed on %s (exit %d): %s"
                              % (path.name, proc.returncode, _tail(proc.stderr)))


_TOOL_FUNCS = {"7z": _extract_7z_tool, "unrar": _extract_unrar, "bsdtar": _extract_bsdtar}


def _scrub(dest: Path, budget: Budget, warnings: List[str]) -> None:
    """Remove links/special files an external tool created and account sizes."""
    removed = 0
    for dirpath, dirnames, filenames in os.walk(dest, topdown=True, followlinks=False):
        for d in list(dirnames):
            full = os.path.join(dirpath, d)
            if os.path.islink(full):
                os.unlink(full)
                dirnames.remove(d)
                removed += 1
        for f in filenames:
            full = os.path.join(dirpath, f)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                os.unlink(full)
                removed += 1
                continue
            if st.st_size > budget.limits.max_file_bytes:
                raise ExtractionError("extracted file %s exceeds the per-file size limit" % f)
            budget.add_bytes(st.st_size)
    if removed:
        warnings.append("removed %d symlink/special file(s) created during extraction" % removed)


def _extract_external(path: Path, dest: Path, kind: str, budget: Budget,
                      warnings: List[str]) -> None:
    tools = available_extractors(kind)
    if not tools:
        wanted = {"rar": "7z, unrar or bsdtar", "7z": "7z or bsdtar"}.get(kind, "7z or bsdtar")
        raise NoExtractorError(
            "no extractor available for .%s archives (%s): install %s"
            % (kind, path.name, wanted))
    errors = []
    for i, name in enumerate(tools):
        if i:
            shutil.rmtree(dest, ignore_errors=True)
            dest.mkdir(parents=True, exist_ok=True)
        saved = (budget.bytes_used, budget.entries_used)
        local_warnings: List[str] = []
        try:
            _TOOL_FUNCS[name](find_tool(name), path, dest, budget, local_warnings)
            _scrub(dest, budget, local_warnings)
        except ExtractionError as exc:
            errors.append(str(exc))
            budget.bytes_used, budget.entries_used = saved
            if "limit" in str(exc) or "password" in str(exc) or "free space" in str(exc):
                break  # another tool will not help
            continue
        warnings.extend(local_warnings)
        return
    raise ExtractionError("; ".join(errors))


# --------------------------------------------------------------------------
# public entry point
# --------------------------------------------------------------------------

def extract_archive(path, dest, budget: Optional[Budget] = None,
                    warnings: Optional[List[str]] = None) -> str:
    """Extract one archive (no recursion) into the empty directory ``dest``.

    Returns the detected kind.  Raises UnsupportedFormatError for .exe and
    unknown files, NoExtractorError when a needed tool is missing and
    ExtractionError for corrupt/encrypted/oversized archives.
    """
    path, dest = Path(path), Path(dest)
    budget = budget if budget is not None else Budget()
    warnings = warnings if warnings is not None else []
    kind = detect_kind(path)
    if kind == "exe":
        raise UnsupportedFormatError(
            "%s is a Windows executable/installer; run it on Windows (or Wine) "
            "and import the folder it installs" % path.name)
    if kind == "unknown":
        raise UnsupportedFormatError(
            "%s is not a supported archive (zip, rar, 7z) or a directory" % path.name)
    dest.mkdir(parents=True, exist_ok=True)
    if kind == "zip":
        _extract_zip(path, dest, budget, warnings)
    else:
        _extract_external(path, dest, kind, budget, warnings)
    return kind
