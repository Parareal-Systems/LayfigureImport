"""Find real test cases for the Genesis 9 conversions in a content library: what its older wearables and
characters hold that the `refit` and `characters` commands have to handle.

    python3 tools/survey_library.py <library>... [--examples N]

Reads People/ (all but Genesis 9) and the figure and morph files the wearable presets there load. Prints:
- wearable presets per figure folder, and the presets that set a dial (with the dials);
- the kinds of modifiers presets and figure files carry (skin, smoothing, dForce, strand hair, push, ...);
- items whose visible dials drive hidden morphs through a formula (not the ones driven by joint angles);
- figure files that hold several figures;
- character presets per figure folder (for `characters`).
--examples: how many examples to list per line (default 3). Nothing is written.
"""
import collections
import gzip
import json
import os
import sys
from urllib.parse import unquote

args = sys.argv[1:]
examples = 3
if "--examples" in args:
    k = args.index("--examples")
    examples = int(args[k + 1])
    del args[k:k + 2]
if not args:
    sys.exit(__doc__)


def load(path):
    try:
        with open(path, "rb") as f:
            head = f.read(2)
        with (gzip.open if head == b"\x1f\x8b" else open)(path, "rt", encoding="utf-8-sig", errors="replace") as f:
            return json.load(f)
    except (OSError, ValueError, EOFError):
        return None


def kind(m):
    if "skin" in m:
        return "skin binding"
    if "morph" in m:
        return "morph"
    extra = m.get("extra") or ()
    extra = [extra] if isinstance(extra, dict) else [e for e in extra if isinstance(e, dict)]
    types = sorted({e.get("type", "?") for e in extra if e.get("type") != "studio_modifier_channels"})
    return ", ".join(t.rsplit("/", 1)[-1] for t in types) or ("dial" if "channel" in m else "?")


def short(items):
    items = list(items)
    more = f" ... ({len(items)} in all)" if len(items) > examples else ""
    return "; ".join(str(x) for x in items[:examples]) + more


for root in args:
    root = os.path.abspath(root)
    print(f"===== {root}")
    summaries, listings = {}, {}

    def real_path(path, root=root, listings=listings):
        """The file a library path names, matched without regard to case as DAZ Studio does (None if missing)."""
        cur = root
        for part in [p for p in path.split("/") if p]:
            if cur not in listings:
                try:
                    listings[cur] = {n.lower(): n for n in os.listdir(cur)}
                except OSError:
                    listings[cur] = {}
            name = listings[cur].get(part.lower())
            if name is None:
                return None
            cur = os.path.join(cur, name)
        return cur

    def summary(path, summaries=summaries):
        """What the survey needs of a library file, by its library path: {"kinds": {modifier id: kind},
        "figures": count}, or None when missing. Only this is kept: the files can hold millions of numbers."""
        if path not in summaries:
            real = real_path(path)
            doc = load(real) if real and os.path.isfile(real) else None
            summaries[path] = None if doc is None else {
                "kinds": {m.get("id"): kind(m) for m in doc.get("modifier_library") or ()},
                "figures": sum(1 for n in doc.get("node_library") or () if n.get("type") == "figure")}
        return summaries[path]

    people = os.path.join(root, "People")
    wearables, dial_presets, characters = collections.Counter(), [], collections.defaultdict(list)
    preset_kinds, figure_kinds = collections.Counter(), collections.Counter()
    figures = {}                                            # figure file (library path) -> a preset using it
    for d, _dirs, files in os.walk(people):
        rel_dir = os.path.relpath(d, root).replace(os.sep, "/")
        parts = rel_dir.split("/")
        if len(parts) < 2 or parts[1].lower().startswith("genesis 9"):
            continue
        for n in sorted(files):
            if not n.lower().endswith(".duf"):
                continue
            doc = load(os.path.join(d, n))
            if not doc:
                continue
            rel = f"/{rel_dir}/{n}"
            if (doc.get("asset_info") or {}).get("type") == "character" and "developer kit" not in rel.lower():
                characters[parts[1]].append(n[:-4])
            scene = doc.get("scene") or {}
            fitted = [x for x in scene.get("nodes") or () if x.get("conform_target")]
            if not fitted:
                continue
            wearables[parts[1]] += 1
            ours = set()
            for x in fitted:
                ours.add(x.get("id"))
                ours.update(g.get("id") for g in x.get("geometries") or ())
                path = unquote((x.get("url") or "").split("#")[0])
                if path:
                    figures.setdefault(path, rel)
            dials = []
            own = {m.get("id"): kind(m) for m in doc.get("modifier_library") or ()}
            for m in scene.get("modifiers") or ():
                if unquote((m.get("parent") or "").lstrip("#")) not in ours:
                    continue                                # the body's, or another figure's in the scene
                path, _, frag = unquote(m.get("url") or "").partition("#")
                found = own if not path else (summary(path) or {}).get("kinds") or {}
                preset_kinds[found.get(frag, "(not found)")] += 1
                ch = m.get("channel") or {}
                v = ch.get("current_value", ch.get("value"))
                if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) > 1e-4:
                    dials.append(f"{frag}={round(v, 3)}")
            if dials:
                dial_presets.append(f"{rel} [{', '.join(dials[:4])}]")

    chains, several = collections.defaultdict(list), []
    for path, preset in sorted(figures.items()):
        info = summary(path)
        if not info:
            continue
        if info["figures"] > 1:
            several.append(path)
        figure_kinds.update(info["kinds"].values())
        links, visible, ids = [], set(), set()           # (driver, target, sources) of each value formula
        for d, _dirs, files in os.walk(os.path.join(os.path.dirname(real_path(path)), "Morphs")):
            for n in files:
                if not n.lower().endswith(".dsf"):
                    continue
                for m in (load(os.path.join(d, n)) or {}).get("modifier_library") or ():
                    if not isinstance(m.get("channel"), dict) or "id" not in m:
                        continue
                    ids.add(m["id"])
                    if m["channel"].get("visible", True):
                        visible.add(m["id"])
                    for f in m.get("formulas") or ():
                        target, _, prop = unquote(str(f.get("output", ""))).partition("?")
                        if prop.startswith("value"):
                            links.append((m["id"], target.rsplit("#", 1)[-1], {
                                unquote(str(op.get("url", ""))).split("#")[-1].split("?")[0]
                                for op in f.get("operations") or () if op.get("op") == "push" and "url" in op}))
        for driver, target, sources in links:
            if target in ids and target not in visible:
                for s in (sources | {driver}) & visible - {target}:
                    chains[path].append(f"{s} -> {target}")

    print("wearable presets:", dict(wearables) or "none")
    print(f"presets that set a dial ({len(dial_presets)}):", short(dial_presets) or "none")
    print("modifiers in wearable presets:", dict(preset_kinds.most_common()) or "none")
    print("modifiers in their figure files:", dict(figure_kinds.most_common()) or "none")
    print(f"items whose visible dials drive hidden morphs ({len(chains)}):")
    for path, found in sorted(chains.items(), key=lambda kv: -len(kv[1]))[:max(examples, 1) * 3]:
        print(f"   {path}: {len(set(found))} ({short(sorted(set(found)))})")
    print(f"figure files holding several figures ({len(several)}):", short(several) or "none")
    print("character presets:", {k: f"{len(v)} ({short(v)})" for k, v in sorted(characters.items())} or "none")
