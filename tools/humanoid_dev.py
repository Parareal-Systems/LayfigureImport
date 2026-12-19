"""Work on the later stages of the `humanoid` command without redoing the slow first one.

    blender -b --factory-startup --python tools/humanoid_dev.py -- \
        <model> <out root> [--library DIR]... [--layfigure DIR] [--fresh]

The first run does the whole conversion and keeps the rig stage (load, fit, bind: about four minutes
on an A-pose model) in <out root>.rig.pkl, its texture beside it. Later runs load that and redo only
the rest (un-pose, split, garments, head, writing the files): about a minute, against two to five
for a whole run. The un-pose is redone too, from the cached fit and weights. --fresh redoes the rig
stage; do so after changing load_model, the fit or the bind, which the cache does not notice.

--library: roots holding Genesis 9 (as for the `humanoid` command); --layfigure: the Layfigure folder
(default: beside this repo, or LAYFIGURE_PATH). Prints the bind statistics and the report.
"""
import json
import os
import pickle
import sys
import time

args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
roots, layfigure, fresh, rest = [], None, False, []
i = 0
while i < len(args):
    if args[i] == "--library":
        roots.append(os.path.abspath(args[i + 1])); i += 2
    elif args[i] == "--layfigure":
        layfigure = args[i + 1]; i += 2
    elif args[i] == "--fresh":
        fresh = True; i += 1
    else:
        rest.append(args[i]); i += 1
if len(rest) != 2:
    sys.exit(__doc__)
model, out = os.path.abspath(rest[0]), os.path.abspath(rest[1])
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
layfigure = layfigure or os.environ.get("LAYFIGURE_PATH") or os.path.join(os.path.dirname(REPO), "Layfigure")
sys.dont_write_bytecode = True
sys.path.insert(0, layfigure)
sys.path.insert(0, REPO)

import bpy  # noqa: E402
import layfigure.dson.figure  # noqa: E402,F401
import layfigure.dson.library  # noqa: E402,F401
import layfigure.dson.morphs  # noqa: E402,F401
import layfigure.dson.scene  # noqa: E402,F401
from layfigure import dson  # noqa: E402
from layfigure_import import models  # noqa: E402
from layfigure_import.convert import g9fit, humanoid_g9, poser_g9  # noqa: E402

os.makedirs(out, exist_ok=True)
lib = dson.library.Library(roots + [out])
body = g9fit.G9Body(lib, dson)
cache = out.rstrip("/") + ".rig.pkl"
t = time.time()
if os.path.exists(cache) and not fresh:
    rig = pickle.load(open(cache, "rb"))
    rig.image = bpy.data.images.load(cache + ".png") if os.path.exists(cache + ".png") else None
    rig.R = humanoid_g9.unpose(body, rig.world, rig.V, rig.W)
    print("DEV rig stage from %s" % cache, flush=True)
else:
    rig = humanoid_g9.rigged(bpy, body, model)
    image = rig.image
    if image is not None:
        image.file_format = "PNG"
        image.save(filepath=cache + ".png")
    rig.image = None                       # a Blender image does not pickle
    pickle.dump(rig, open(cache, "wb"), protocol=4)
    rig.image = image
print("DEV rig %.0fs" % (time.time() - t), json.dumps(rig.bind), flush=True)
vendor, label = models.naming(os.path.splitext(os.path.basename(model))[0])
report = humanoid_g9.finish(bpy, body, rig, out, vendor, label, poser_g9._clean(label))
report.pop("fit", None)
print("DEV report", json.dumps(report, indent=1))
