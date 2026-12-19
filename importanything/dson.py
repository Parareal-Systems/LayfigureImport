"""Tiny DSON reader.

DSON files (.duf/.dsf) are JSON, optionally gzip-compressed regardless of the
extension, and sometimes start with a UTF-8 BOM.
"""
from __future__ import annotations

import gzip
import json
import re
import zlib
from typing import Any, Optional

GZIP_MAGIC = b"\x1f\x8b"
_ASSET_INFO_RE = re.compile(r'"asset_info"\s*:\s*\{')


def _decode(raw: bytes, strict: bool = True) -> str:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", errors="strict" if strict else "replace")
    return raw.decode("utf-8-sig", errors="strict" if strict else "replace")


def read_bytes(path) -> bytes:
    """Return the decompressed bytes of a plain or gzip-compressed file."""
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] == GZIP_MAGIC:
        raw = gzip.decompress(raw)
    return raw


def load_json(path) -> Any:
    """Parse a DSON file (plain or gzip JSON, optional BOM)."""
    return json.loads(_decode(read_bytes(path)))


def _read_head(path, limit: int) -> bytes:
    with open(path, "rb") as fh:
        magic = fh.read(2)
        fh.seek(0)
        if magic != GZIP_MAGIC:
            return fh.read(limit)
        # Decompress only as much as needed; scene files can be huge.
        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
        out = b""
        while len(out) < limit:
            chunk = fh.read(16384)
            if not chunk:
                break
            out += dec.decompress(chunk, limit - len(out))
            if dec.eof:
                break
        return out


def read_asset_info(path, head_bytes: int = 65536) -> Optional[dict]:
    """Return the ``asset_info`` object of a DSON file, or None.

    Only the first ``head_bytes`` are parsed when possible (asset_info is the
    first key in practice); falls back to a full parse otherwise.  Never
    raises for malformed files.
    """
    try:
        head = _decode(_read_head(path, head_bytes), strict=False)
        m = _ASSET_INFO_RE.search(head)
        if m:
            try:
                obj, _ = json.JSONDecoder().raw_decode(head, m.end() - 1)
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                pass
        doc = load_json(path)
        info = doc.get("asset_info") if isinstance(doc, dict) else None
        return info if isinstance(info, dict) else None
    except (OSError, ValueError, EOFError, zlib.error, UnicodeError):
        return None


def read_asset_type(path) -> Optional[str]:
    info = read_asset_info(path)
    if info:
        t = info.get("type")
        if isinstance(t, str):
            return t
    return None
