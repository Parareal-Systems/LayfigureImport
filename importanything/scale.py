"""Find content modelled at another scale than life size (a unit mix-up: everything ten times too big).

Stdlib only: the size of each piece is read from the vertices in its ``.dsf`` (centimetres), its
name from the node it belongs to. Pieces whose real size everybody knows from their name (a fork,
a cup, a chair, a suitcase) vote: a set is flagged only when enough of them, of more than one
kind, are life size at one and the same other power of ten, and nearly all such pieces agree.
"""
from __future__ import annotations

import os
import re
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from . import dson
from .constants import ext_of

# Things whose size is known from a word of the piece's name: (kind, words, smallest, largest life
# size of its longest side in metres). Only words that name the thing itself: not "glass" (a wall),
# "water" (a pool), "door" (its handle).
SIZED = (
    ("cutlery", {"fork", "forks", "spoon", "spoons", "knife", "knives", "chopsticks"}, 0.08, 0.32),
    ("cup", {"cup", "cups", "mug", "mugs", "teacup"}, 0.04, 0.30),
    ("bottle", {"bottle", "bottles", "wine", "champagne", "whiskey", "whisky", "vodka", "beer", "coke", "cola"},
     0.06, 0.48),
    ("plate", {"plate", "plates", "dish", "saucer", "bowl"}, 0.08, 0.50),
    ("chair", {"chair", "chairs", "seat", "seats", "stool", "armchair"}, 0.55, 2.50),
    ("bed", {"bed", "sofa", "couch"}, 1.20, 3.60),
    ("table", {"table", "desk"}, 0.35, 3.60),
    ("luggage", {"suitcase", "suitcases", "briefcase", "backpack"}, 0.30, 1.00),
    ("screen", {"tv", "television", "monitor", "laptop", "tablet"}, 0.15, 2.20),
    ("paper", {"book", "books", "brochure", "magazine", "newspaper"}, 0.08, 0.50),
)
# a piece named for a part or an accessory of such a thing is not that thing
NOT_SIZED = {"lamp", "light", "lights", "cloth", "cover", "leg", "legs", "handle", "cushion", "pillow", "belt",
             "rack", "holder", "shelf", "group", "set"}
SCALES = (1.0, 0.1, 0.01, 10.0, 100.0)             # life size first; else a unit mix-up (cm / mm / dm / m)
MIN_VOTES, MIN_KINDS, AGREE = 4, 2, 0.8
MAX_FILE_BYTES = 64 * 1024 * 1024                  # a larger .dsf is a figure or a whole building, not a fork
_NOT_PIECES = ("/morphs/", "/uv sets/", "/projection morphs/")


def set_scale(pieces: Iterable[Tuple[str, float]]) -> Tuple[float, str]:
    """``pieces``: (name, longest side in metres) of one set -> (factor, why).

    The factor brings the set to life size: 1.0 unless at least 4 pieces of 2 kinds whose size is
    known from their name are life size only at one other power of ten, and 80 % of all such
    pieces agree. A piece counts once per name ("Chair 01 (2)" is "Chair 01"); one that is life
    size as it stands votes for 1.
    """
    seen, votes = set(), {}
    for name, size in pieces:
        base = re.sub(r"(\s*\(\d+\)|\.\d{3})+$", "", name).strip().lower()
        if base in seen or size <= 0:
            continue
        seen.add(base)
        words = re.findall(r"[a-z]+", base)
        if any(w in NOT_SIZED for w in words):
            continue
        kind = next(((k, lo, hi) for w in words for k, ws, lo, hi in SIZED if w in ws), None)
        if kind is None:
            continue
        f = next((f for f in SCALES if kind[1] <= size * f <= kind[2]), None)
        if f is not None:
            votes.setdefault(f, []).append((kind[0], name, size))
    total = sum(len(v) for v in votes.values())
    if not total:
        return 1.0, ""
    f, won = max(votes.items(), key=lambda kv: len(kv[1]))
    if (f == 1.0 or len(won) < MIN_VOTES or len({k for k, _n, _s in won}) < MIN_KINDS
            or len(won) < AGREE * total):
        return 1.0, ""
    eg = ", ".join("%s %.2f m" % (n, sz) for _k, n, sz in sorted(won, key=lambda v: v[0])[:3])
    return f, "%d of %d pieces of known size are life size at %gx (%s ...)" % (len(won), total, f, eg)


def pieces_of(path) -> List[Tuple[str, float]]:
    """(name, longest side in metres) of each geometry in a ``.dsf``; [] for anything else."""
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            return []
        doc = dson.load_json(path)
    except (OSError, ValueError, EOFError):
        return []
    if not isinstance(doc, dict):
        return []
    geos = [g for g in doc.get("geometry_library") or () if isinstance(g, dict)]
    nodes = [n for n in doc.get("node_library") or () if isinstance(n, dict) and n.get("type") != "bone"]
    out = []
    for i, g in enumerate(geos):
        values = (g.get("vertices") or {}).get("values") or ()
        try:
            lo = [min(v[k] for v in values) for k in range(3)]
            hi = [max(v[k] for v in values) for k in range(3)]
        except (ValueError, TypeError, IndexError):
            continue
        node = nodes[i] if len(nodes) == len(geos) else (nodes[0] if len(geos) == 1 and nodes else {})
        name = node.get("label") or node.get("name") or g.get("name") or os.path.splitext(os.path.basename(str(path)))[0]
        out.append((str(name), max(h - l for h, l in zip(hi, lo)) / 100.0))
    return out


def product_scale(files: Iterable[str], reader: Callable[[str], Optional[str]]) -> List[dict]:
    """Sets of a product that are not modelled at life size.

    ``files``: library-relative paths; ``reader(rel)`` gives a path the file can be read from.
    A set is the content of one ``data/<vendor>/<product>/`` folder, so a bundle of three sets
    of which two are ten times too big gets two entries. Returns
    ``[{"path": "data/<vendor>/<product>", "factor": 0.1, "why": "..."}]``: scale the set by
    ``factor`` (about the origin) to bring it to life size.
    """
    sets: Dict[str, List[str]] = {}
    for rel in files:
        parts = rel.split("/")
        low = "/" + rel.lower()
        if len(parts) < 5 or parts[0].lower() != "data" or ext_of(rel) != ".dsf":
            continue
        if any(x in low for x in _NOT_PIECES):
            continue
        sets.setdefault("/".join(parts[:3]), []).append(rel)
    out = []
    for folder in sorted(sets, key=str.lower):
        pieces: List[Tuple[str, float]] = []
        for rel in sets[folder]:
            src = reader(rel)
            if src:
                pieces.extend(pieces_of(src))
        factor, why = set_scale(pieces)
        if factor != 1.0:
            out.append({"path": folder, "factor": factor, "why": why})
    return out


def scale_warning(entry: dict) -> str:
    return ("%s is not modelled at life size (%gx its real size): %s"
            % (entry["path"], 1.0 / entry["factor"], entry["why"]))
