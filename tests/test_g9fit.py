"""Tests for the refit's preset and morph bookkeeping (stdlib unittest, synthetic fixtures shaped like real
Genesis 8 presets). The geometry work needs Blender; these parts do not, so ``mathutils`` is stubbed when it
is missing.

    python3 -B -m unittest discover -s tests -v
"""
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    import mathutils  # noqa: F401
except ImportError:                                   # outside Blender
    _mu = types.ModuleType("mathutils")
    _mu.Vector = object
    _bvh = types.ModuleType("mathutils.bvhtree")
    _bvh.BVHTree = object
    _mu.bvhtree = _bvh
    sys.modules["mathutils"], sys.modules["mathutils.bvhtree"] = _mu, _bvh

from layfigure_import.convert import g9fit  # noqa: E402

SRC = "/data/Vendor/Outfit/Skirt/Skirt_100.dsf"
NEW = "/data/Vendor/Outfit/Skirt/Genesis 9/Skirt_100_G9.dsf"
DIAL = "/data/Vendor/Outfit/Skirt/Morphs/Vendor/Base/Flare.dsf"
NEW_DIAL = "/data/Vendor/Outfit/Skirt/Genesis 9/Morphs/Vendor/Base/Flare.dsf"
PRESET = "/People/Genesis 8 Female/Clothing/Outfit/Skirt.duf"


def preset():
    """A wearable preset the way DAZ Studio saves one: the node and its geometry instance have different ids,
    and dials, skin binding and surface settings name the geometry instance, smoothing and dForce the node."""
    url = g9fit._url(SRC)
    return {
        "asset_info": {"id": g9fit._url(PRESET), "type": "wearable"},
        "modifier_library": [
            {"id": "DzMeshSmoothModifier", "parent": f"{url}#Skirt_100",
             "extra": [{"type": "studio/modifier/smoothing"}]},
            {"id": "DZ__SPS_Cloth", "extra": [{"type": "studio/simulation_settings/dynamic_simulation"}]},
            {"id": "Saved Fix", "parent": "#Skirt", "channel": {"id": "value", "current_value": 0.4},
             "morph": {"vertex_count": 4, "deltas": {"count": 1, "values": [[2, 0.0, 1.0, 0.0]]}}},
            {"id": "SkinBinding-old", "parent": f"{url}#Skirt_100", "skin": {"joints": []}},
        ],
        "scene": {
            "nodes": [
                {"id": "Skirt_100", "url": f"{url}#Skirt_100", "conform_target": "#Genesis8Female",
                 "geometries": [{"id": "Skirt", "url": f"{url}#Skirt"}]},
                {"id": "lThighBend", "url": f"{url}#lThighBend"},
            ],
            "modifiers": [
                {"id": "Flare", "url": g9fit._url(DIAL, "Flare"), "parent": "#Skirt",
                 "channel": {"id": "value", "current_value": 1}},
                {"id": "pJCMThighFwd_57_L", "url": g9fit._url(DIAL.replace("Flare", "pJCMThighFwd_57_L"),
                                                             "pJCMThighFwd_57_L"),
                 "parent": "#Skirt", "channel": {"id": "value", "current_value": -1}},
                {"id": "SkinBinding", "url": f"{url}#SkinBinding", "parent": "#Skirt"},
                {"id": "dForce Simulation", "url": f"{url}#dForce%20Simulation", "parent": "#Skirt_100"},
                {"id": "DzMeshSmoothModifier-1", "url": "#DzMeshSmoothModifier", "parent": "#Skirt_100"},
                {"id": "DZ__SPS_Cloth-1", "url": "#DZ__SPS_Cloth", "parent": "#Skirt", "groups": ["Cloth"]},
                {"id": "Saved Fix-1", "url": "#Saved%20Fix", "parent": "#Skirt"},
                {"id": "Lashes", "url": "/data/DAZ 3D/Genesis 8/Female/Morphs/Lashes.dsf#Lashes",
                 "parent": "#Genesis8Female", "channel": {"id": "value", "current_value": 1}},
            ],
        },
    }


class PresetTests(unittest.TestCase):
    def build(self, own_morphs=None):
        inst_map = {"Skirt_100": (NEW, "Skirt_100", "Skirt", SRC, {"dForce Simulation"})}
        morph_map = {"Skirt_100": {DIAL.lower(): {"Flare": NEW_DIAL}}}
        return g9fit.build_preset_doc(preset(), inst_map, "/People/Genesis 9/Clothing/Outfit/Skirt.duf",
                                      morph_map, PRESET, own_morphs)

    def test_modifiers_on_the_geometry_instance_are_kept(self):
        doc = self.build()
        mods = {m["id"]: m for m in doc["scene"]["modifiers"]}
        self.assertEqual(mods["Flare"]["url"], g9fit._url(NEW_DIAL, "Flare"))
        self.assertEqual(mods["Flare"]["channel"]["current_value"], 1)
        self.assertEqual(mods["SkinBinding"]["url"], g9fit._url(NEW, "SkinBinding"))
        self.assertEqual(mods["dForce Simulation"]["url"], g9fit._url(NEW, "dForce Simulation"))
        self.assertEqual(mods["DzMeshSmoothModifier-1"]["url"], "#DzMeshSmoothModifier")
        self.assertIn("DZ__SPS_Cloth-1", mods)
        self.assertNotIn("pJCMThighFwd_57_L", mods)         # its morph was not carried
        self.assertNotIn("Lashes", mods)                    # the body's, not the item's
        self.assertNotIn("Saved Fix-1", mods)               # not carried unless made over
        self.assertEqual([n["id"] for n in doc["scene"]["nodes"]], ["Skirt_100"])

    def test_own_library_keeps_settings_with_the_new_parent(self):
        lib = {m["id"]: m for m in self.build()["modifier_library"]}
        self.assertEqual(set(lib), {"DzMeshSmoothModifier", "DZ__SPS_Cloth"})
        self.assertEqual(lib["DzMeshSmoothModifier"]["parent"], g9fit._url(NEW, "Skirt_100"))

    def test_saved_morph_made_over(self):
        body = SimpleNamespace(lib=SimpleNamespace(resolve=lambda rel: None), dson=None)
        inst = SimpleNamespace(id="Skirt_100", node_id="Skirt_100", geometry_inst="Skirt", path=SRC)
        made, counts = g9fit.preset_morphs(body, "/genesis 8/female", PRESET, preset(), inst, "Skirt", NEW, 4,
                                           lambda idx, d: d * 2)
        self.assertEqual(set(made), {"Saved Fix"})
        self.assertEqual(counts["carried"], 1)
        m = made["Saved Fix"]
        self.assertEqual(m["parent"], g9fit._url(NEW, "Skirt_100"))
        self.assertEqual(m["morph"]["deltas"]["values"], [[2, 0.0, 2.0, 0.0]])
        doc = self.build(made)
        self.assertIn("Saved Fix-1", {x["id"] for x in doc["scene"]["modifiers"]})
        lib = {x["id"]: x for x in doc["modifier_library"]}
        self.assertEqual(lib["Saved Fix"]["parent"], g9fit._url(NEW, "Skirt_100"))
        self.assertEqual(lib["Saved Fix"]["channel"]["current_value"], 0.4)


class FigureSettingsTests(unittest.TestCase):
    def test_settings_kept_skin_morphs_and_other_figures_dropped(self):
        src = {"asset_info": {"id": g9fit._url(SRC)}, "modifier_library": [
            {"id": "SkinBinding", "parent": "#Skirt", "skin": {}},
            {"id": "Built In", "parent": "#Skirt_100", "channel": {"id": "value"}, "morph": {}},
            {"id": "dForce Simulation", "parent": "#Skirt_100",
             "extra": [{"type": "studio/modifier/dynamic_simulation", "vertex_count": 4}],
             "formulas": [{"output": "Skirt_100:#dForce%20Simulation?x"}]},
            {"id": "Line Tessellation", "parent": f"{g9fit._url(SRC)}#Skirt_100",
             "extra": [{"type": "studio/modifier/line_tessellation"}]},
            {"id": "Belt Smoothing", "parent": "#Belt_7", "extra": [{"type": "studio/modifier/smoothing"}]},
        ]}
        kept = g9fit.settings_modifiers(src, "Skirt_100", "Skirt", NEW)
        self.assertEqual([m["id"] for m in kept], ["dForce Simulation", "Line Tessellation"])
        self.assertNotIn("formulas", kept[0])
        self.assertEqual(kept[1]["parent"], g9fit._url(NEW) + "#Skirt_100")


class MorphKindTests(unittest.TestCase):
    def kind(self, ident, vertex_count, index, body=()):
        m = {"id": ident, "channel": {}, "morph": {"vertex_count": vertex_count,
                                                   "deltas": {"count": 1, "values": [[index, 0, 0, 1]]}}}
        return g9fit.morph_kind(m, set(body), 10)

    def test_kinds(self):
        self.assertEqual(self.kind("FBMSomeone", -1, 9), "carried")    # vertex count not given
        self.assertEqual(self.kind("Flare", 10, 9), "carried")
        self.assertEqual(self.kind("Flare", 12, 9), "mismatch")
        self.assertEqual(self.kind("Flare", -1, 10), "mismatch")       # index past the item
        self.assertEqual(self.kind("MCMSomeoneFixFlare", 10, 1), "corrective")
        self.assertEqual(self.kind("FBMHeavy", 10, 1, body={"fbmheavy"}), "body")


if __name__ == "__main__":
    unittest.main()
