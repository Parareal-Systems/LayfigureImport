"""Tests for the Poser readers (stdlib unittest, synthetic fixtures).

    LAYFIGURE_IMPORT_TEST_TMP=/some/scratch python3 -B -m unittest discover -s tests -v

One test parses real Poser files when a library holding them is available: set
``LAYFIGURE_IMPORT_POSER_LIBRARY`` or keep a LayfigureLibrary in the Layfigure folder next
to this project. It is skipped otherwise.
"""
import gzip
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from layfigure_import import cli                       # noqa: E402
from layfigure_import.poser import obj, reader         # noqa: E402

BASE_TMP = os.environ.get("LAYFIGURE_IMPORT_TEST_TMP") or tempfile.gettempdir()
REAL_LIBRARY = os.environ.get("LAYFIGURE_IMPORT_POSER_LIBRARY") or str(
    Path(__file__).resolve().parent.parent.parent / "Layfigure" / "LayfigureLibrary")

# A conforming figure the way Poser 5+ writes it, with the irregularities seen in real files:
# every actor declared twice, names with spaces and figure suffixes, two-line statements,
# bare keywords, eight raw number lines after sphereMatsRaw, and no dependable indentation.
CR2 = """{
version
	{
	number 5
	}
figureResFile :Runtime:Geometries:Maker:Thing:shirt.obj
actor BODY:3
	{
	}
controlProp GoalCenterOfMass 1:3
	{
	}
actor hip:3
	{
	storageOffset 0 0 0
	geomHandlerGeom 13 hip
	}
actor chest:3
	{
	storageOffset 0 0 0
	geomHandlerGeom 13 chest
	}
figureResFile :Runtime:Geometries:Maker:Thing:shirt.obj
actor BODY:3
	{
	name    BODY
	on
	parent UNIVERSE
	conformingTarget BODY:1
	channels
		{
		}
	endPoint 0 0.74 0.25
	origin 0 0.464 0.006
	orientation 0 0 0
	}
controlProp GoalCenterOfMass 1:3
	{
	name GoalCenterOfMass
	parent BODY:3
	origin 0 0 0
	}
        actor hip:3
            {
            name    hip
            on
            bend 1
            parent BODY:3
            conformingTarget hip:1
            channels
                {
                groups
                    {
                    groupNode Transforms
                        {
                        parmNode xtran
                        }
                    }
                targetGeom AdjustWaist
                    {
                    name AdjustWaist
                    initValue 0
                    keys
                        {
                        static  0
                        k  0  0
                        }
                    valueOpDeltaAdd
                    Figure 3
                    BODY:3
                    AdjustWaist
                    deltaAddDelta 1.000000
                    indexes 2
                    numbDeltas 4
                    deltas
                        {
                        d 0 -0.0004 0 -4.2e-005
                        d 3 0.001 0 0
                        }
                    }
                twistY chest_twisty
                    {
                    name chest_twisty
                    otherActor chest:3
                    matrixActor NULL
                    center 0 0.464 0.006
                    startPt 0.442
                    endPt 0.507
                    flipped
                    sphereMatsRaw
                    0.065 0 0 0
                    0 0.0669153 0 0
                    0 0 0.0669153 0
                    -1e-005 0.550567 0.0062848 1
                    0.111061 0 0 0
                    0 0.111061 0 0
                    0 0 0.111061 0
                    -1e-006 0.510134 0.0121278 1
                    calcWeights
                    }
                rotateY yrot
                    {
                    name yrot
                    keys
                        {
                        k  0  0
                        }
                    }
                rotateZ zrot
                    {
                    keys
                        {
                        k  0  0
                        }
                    }
                rotateX xrot
                    {
                    keys
                        {
                        k  0  0
                        }
                    }
                }
            endPoint 0 0.306988 0.00298
            origin 0 0.406988 0.00298
            orientation 0 0 0
            }
actor chest:3
	{
	name chest
	parent hip:3
	channels
		{
		targetGeom AdjustWaist
			{
			indexes 1
			numbDeltas 4
			deltas
				{
				d 1 0 0.1 0
				}
			}
		}
	endPoint 0 0.621 -0.018
	origin 0 0.516 -0.003
	orientation -6.0871 0 0
	}
figure
	{
	name    TestShirt
	root    BODY:3
	addChild    GoalCenterOfMass 1:3
	BODY:3
	addChild    hip:3
	BODY:3
	addChild    chest:3
	hip:3
	defaultPick hip:3
	weld    chest:3
	hip:3
	material cloth
		{
		KdColor 0.9 0.8 0.7 1
		tMin 0
		tMax 0
		bumpStrength 0.005
		textureMap ":Runtime:textures:Maker:Thing:Cloth.JPG"
		0 0
		bumpMap ":Runtime:Textures:Maker:Thing:clothB.jpg"
		0 0
		reflectionMap NO_MAP
		transparencyMap NO_MAP
		shaderTree
			{
			node "poser" "PoserSurface"
				{
				name "PoserSurface"
				nodeInput "Diffuse_Color"
					{
					name "Diffuse_Color"
					value 0.9 0.8 0.7
					node "Image_Map"
					file ""
					}
				nodeInput "Transparency_Max"
					{
					name "Transparency"
					value 0 0 1
					node NO_NODE
					file ""
					}
				}
			node "image_map" "Image_Map"
				{
				name "Image_Map"
				nodeInput "Image_Source"
					{
					name "Image_Source"
					value 0 0 0
					node NO_NODE
					file ":Runtime:textures:Maker:Thing:Cloth.JPG"
					}
				}
			}
		}
	material trim
		{
		KdColor 0.2 0.2 0.2 1
		tMax 1
		textureMap NO_MAP
		transparencyMap NO_MAP
		shaderTree
			{
			node "poser" "PoserSurface"
				{
				name "PoserSurface"
				nodeInput "Diffuse_Color"
					{
					name "Diffuse_Color"
					value 0.2 0.2 0.2
					node "Ramp"
					file ":NO_MAP"
					}
				nodeInput "Transparency_Max"
					{
					name "Transparency"
					value 0.25 0 1
					node NO_NODE
					file ":NO_MAP"
					}
				nodeInput "AlternateDiffuse"
					{
					name "Alternate_Diffuse"
					value 1 1 1
					node "Shine"
					file ""
					}
				}
			node "colorramp" "Ramp"
				{
				nodeInput "Color1"
					{
					value 1 0 0
					node NO_NODE
					}
				nodeInput "Color2"
					{
					value 0 0 0
					node NO_NODE
					}
				}
			node "blinn" "Shine"
				{
				nodeInput "Specular_Color"
					{
					value 1 1 1
					node NO_NODE
					}
				}
			}
		}
	}
}
"""

PP2 = """{
		version
			{
			number 5
			}
		prop Helmet:1
			{
			}
		prop Helmet:1
			{
			name Helmet
			on
			smartparent head:1
			objFileGeom 0 0 :Runtime:Geometries:Maker:Thing:helmet.obj
			channels
				{
				propagatingScale Scale
					{
					keys
						{
						k 0 1
						k 30 2
						}
					}
				rotateY yRotate
					{
					keys
						{
						k 0 -26.5
						}
					}
				rotateX xRotate
					{
					keys
						{
						k 0 83
						}
					}
				rotateZ zRotate
					{
					keys
						{
						k 0 0
						}
					}
				translateX xTran
					{
					keys
						{
						k 0 0.32
						}
					}
				}
			origin 0.1 0.7 0
			endPoint 0.1 0.77 0
			material steel
				{
				KdColor 1 1 1 1
				textureMap ":Runtime:Textures:Maker:Thing:steel.jpg"
				0 0
				}
			}
		}
"""

PZ2 = """{

version
	{
	number 5
	}
figure
	{
	material cloth
		{
		KdColor 0.1 0.2 0.9 1
		tMax 0
		textureMap NO_MAP
		shaderTree
			{
			node "poser" "Gl\xe4nzend"
				{
				nodeInput "Diffuse_Color"
					{
					value 0.1 0.2 0.9
					node NO_NODE
					file ":NO_MAP"
					}
				}
			}
		}
	}
}
"""

OBJ = """# test
v 0 0 0
v 1 0 0
v 1 1 0
v 0 1 0
v 2 0 0
v 2 1 0
vt 0 0
vt 0.5 0
vt 0.5 1
vt 0 1
vt 0.5 0
vt 1 0
vt 1 1
vt 0.6 0.9
g hip
usemtl cloth
f 1/1 2/2 3/3 4/4
g chest extra
usemtl trim
f 2/5 5/6 6/7 3/8
f -1/7 -2/6 -5/2
f 1 2 5
f 1/1 2/2 3/3 4/4 5/6 99/1
"""


class ReaderTests(unittest.TestCase):
    def parse(self, text, name="item.cr2"):
        return reader.parse_lines(text.splitlines(), path=name)

    def test_cr2_structure(self):
        pf = self.parse(CR2)
        self.assertEqual(pf.warnings, [])
        self.assertEqual((pf.kind, pf.version, pf.figure_name), ("cr2", "5", "TestShirt"))
        self.assertEqual(pf.geometry, [":Runtime:Geometries:Maker:Thing:shirt.obj"])
        self.assertEqual([a.name for a in pf.actors], ["BODY", "GoalCenterOfMass 1", "hip", "chest"])
        self.assertEqual([a.name for a in pf.bones], ["BODY", "hip", "chest"])
        self.assertTrue(pf.is_conforming)
        hip = pf.actor("hip:3")
        self.assertEqual((hip.full_name, hip.parent, hip.geom_group, hip.conforming_target),
                         ("hip:3", "BODY", "hip", "hip"))
        self.assertEqual(hip.origin, (0.0, 0.406988, 0.00298))
        self.assertEqual(hip.end_point, (0.0, 0.306988, 0.00298))
        self.assertEqual((hip.rotation_order, hip.joint_zones), ("YZX", 1))
        self.assertEqual(pf.actor("chest").orientation, (-6.0871, 0.0, 0.0))
        self.assertEqual(pf.actor("chest").parent, "hip")
        self.assertEqual(pf.actor("BODY").parent, "UNIVERSE")
        self.assertIn(("GoalCenterOfMass 1", "BODY"), pf.children)
        self.assertEqual(pf.welds, [("chest", "hip")])

    def test_morphs_are_metadata_only(self):
        pf = self.parse(CR2)
        self.assertEqual([(m.name, m.actor, m.deltas, m.vertices) for m in pf.morphs],
                         [("AdjustWaist", "hip", 2, 4), ("AdjustWaist", "chest", 1, 4)])

    def test_materials(self):
        pf = self.parse(CR2)
        cloth, trim = pf.materials
        self.assertEqual((cloth.name, cloth.owner, cloth.kd), ("cloth", None, (0.9, 0.8, 0.7)))
        self.assertEqual(cloth.maps, {"diffuse": ":Runtime:textures:Maker:Thing:Cloth.JPG",
                                      "bump": ":Runtime:Textures:Maker:Thing:clothB.jpg"})
        self.assertEqual((cloth.transparency, cloth.bump_strength, cloth.procedural), (0.0, 0.005, False))
        self.assertEqual(cloth.color, (0.9, 0.8, 0.7))
        # The shader tree wins over tMax; ":NO_MAP" is no map; a procedural diffuse is averaged
        # and a specular node plugged into the alternate diffuse is ignored.
        self.assertEqual(trim.maps, {})
        self.assertEqual(trim.transparency, 0.25)
        self.assertTrue(trim.procedural)
        self.assertEqual(trim.color, (0.1, 0.0, 0.0))

    def test_pp2_prop(self):
        pf = self.parse(PP2, "helmet.pp2")
        self.assertEqual(pf.warnings, [])
        self.assertEqual(len(pf.actors), 1)
        prop = pf.actors[0]
        self.assertEqual((prop.kind, prop.name, prop.smart_parent), ("prop", "Helmet", "head"))
        self.assertEqual(pf.geometry, [":Runtime:Geometries:Maker:Thing:helmet.obj"])
        self.assertEqual(prop.rotation_order, "YXZ")
        self.assertEqual(prop.transform, {"s": 1.0, "ry": -26.5, "rx": 83.0, "rz": 0.0, "tx": 0.32})
        self.assertEqual([(m.name, m.owner) for m in pf.materials], [("steel", "Helmet")])
        self.assertFalse(pf.is_conforming)

    def test_pz2_material_pose_latin1_and_gzip(self):
        tmp = Path(tempfile.mkdtemp(prefix="iaposer-", dir=BASE_TMP))
        self.addCleanup(shutil.rmtree, tmp, True)
        plain, packed = tmp / "Blue.pz2", tmp / "Blue.p2z"
        plain.write_bytes(PZ2.encode("latin-1"))
        packed.write_bytes(gzip.compress(PZ2.encode("latin-1")))
        for path, compressed in ((plain, False), (packed, True)):
            pf = reader.parse(path)
            self.assertEqual((pf.kind, pf.compressed, pf.actors, pf.geometry), ("pz2", compressed, [], []))
            self.assertEqual([(m.name, m.kd, m.maps) for m in pf.materials], [("cloth", (0.1, 0.2, 0.9), {})])
            self.assertEqual(pf.materials[0].nodes, ["poser"])

    def test_broken_input_does_not_raise(self):
        pf = self.parse("{\nactor a:1\n{\norigin 1 2\n}\n}\n}\nfigure\n{\nmaterial m\n{\nKdColor x y z\n")
        self.assertEqual(len(pf.warnings), 2)
        self.assertIsNone(pf.actor("a").origin)

    def test_strip_figure(self):
        self.assertEqual(reader.strip_figure("hip:18"), "hip")
        self.assertEqual(reader.strip_figure("GoalCenterOfMass 1:3"), "GoalCenterOfMass 1")
        self.assertEqual(reader.strip_figure("UNIVERSE"), "UNIVERSE")
        self.assertEqual(reader.strip_figure("odd:name"), "odd:name")

    def test_references(self):
        self.assertEqual(reader.ref_to_relpath(':Runtime:Geometries:a b:c.obj'), "Runtime/Geometries/a b/c.obj")
        self.assertEqual(reader.ref_to_relpath('"Runtime\\Textures\\x.jpg"'), "Runtime/Textures/x.jpg")
        self.assertEqual(reader.ref_to_relpath("C:/Poser/Runtime/textures/x.jpg"), "Runtime/textures/x.jpg")
        tmp = Path(tempfile.mkdtemp(prefix="iaposer-", dir=BASE_TMP))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "Runtime" / "Textures" / "Maker" / "Thing").mkdir(parents=True)
        (tmp / "Runtime" / "Textures" / "Maker" / "Thing" / "cloth.jpg").write_bytes(b"x")
        (tmp / "Runtime" / "Libraries" / "Character" / "Thing").mkdir(parents=True)
        cr2 = tmp / "Runtime" / "Libraries" / "Character" / "Thing" / "shirt.cr2"
        cr2.write_text(CR2)
        (cr2.parent / "local.obj").write_text(OBJ)
        roots = [str(tmp / "missing"), str(tmp)]
        self.assertEqual(reader.resolve_ref(":Runtime:textures:Maker:Thing:Cloth.JPG", roots),
                         "/Runtime/Textures/Maker/Thing/cloth.jpg")
        self.assertIsNone(reader.resolve_ref(":Runtime:textures:Maker:Thing:nope.jpg", roots))
        self.assertIsNone(reader.resolve_ref(":Runtime:Textures:Maker:Thing", roots))      # a folder
        self.assertEqual(reader.resolve_ref("LOCAL.obj", roots, near=str(cr2)),
                         "/Runtime/Libraries/Character/Thing/local.obj")
        self.assertEqual(reader.geometry_paths(reader.parse(cr2), roots), [None])

    def test_find_poser_files_skips_dson_twins(self):
        tmp = Path(tempfile.mkdtemp(prefix="iaposer-", dir=BASE_TMP))
        self.addCleanup(shutil.rmtree, tmp, True)
        char = tmp / "runtime" / "Libraries" / "Character" / "Thing"
        pose = tmp / "runtime" / "Libraries" / "Pose" / "Thing"
        char.mkdir(parents=True)
        pose.mkdir(parents=True)
        for name in ("shirt.cr2", "Genesis.cr2", "Genesis.duf", "helmet.PP2", "note.txt"):
            (char / name).write_text("{\n}\n")
        (pose / "Blue.pz2").write_text("{\n}\n")
        figures, poses = reader.find_poser_files([str(tmp), str(tmp / "missing")])
        self.assertEqual(figures, ["/runtime/Libraries/Character/Thing/helmet.PP2",
                                   "/runtime/Libraries/Character/Thing/shirt.cr2"])
        self.assertEqual(poses, ["/runtime/Libraries/Pose/Thing/Blue.pz2"])


class ObjTests(unittest.TestCase):
    def setUp(self):
        self.mesh = obj.parse_obj(OBJ.splitlines())

    def test_counts_groups_materials(self):
        m = self.mesh
        self.assertEqual((len(m.vertices), len(m.uvs), len(m.faces)), (6, 8, 4))
        self.assertEqual(m.groups, ["hip", "chest"])
        self.assertEqual(m.materials, ["cloth", "trim"])
        self.assertEqual(m.face_group, [0, 1, 1, 1])
        self.assertEqual(m.face_material, [0, 1, 1, 1])
        self.assertEqual(m.faces, [[0, 1, 2, 3], [1, 4, 5, 2], [5, 4, 1], [0, 1, 4]])
        self.assertEqual(m.face_uvs, [[0, 1, 2, 3], [4, 5, 6, 7], [6, 5, 1], None])
        self.assertEqual(m.warnings, ["1 malformed OBJ line(s) ignored"])     # the face naming vertex 99
        self.assertEqual(m.group_vertices("chest"), [0, 1, 2, 4, 5])
        self.assertEqual(m.group_vertices("nope"), [])

    def test_gzip_obj(self):
        tmp = Path(tempfile.mkdtemp(prefix="iaposer-", dir=BASE_TMP))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "a.obz").write_bytes(gzip.compress(OBJ.encode()))
        self.assertEqual(len(obj.read_obj(tmp / "a.obz").faces), 4)

    def test_polygons_split_ngons(self):
        m = obj.parse_obj(["v 0 0 0", "v 1 0 0", "v 2 1 0", "v 1 2 0", "v 0 1 0",
                           "vt 0 0", "vt 1 0", "vt 1 1", "vt .5 1", "vt 0 1",
                           "f 1/1 2/2 3/3 4/4 5/5"])
        polys, groups, mats, uvs = obj.polygons(m)
        self.assertEqual(polys, [[0, 1, 2], [0, 2, 3], [0, 3, 4]])
        self.assertEqual(uvs, polys)
        self.assertEqual((groups, mats, m.groups, m.materials), ([0, 0, 0], [0, 0, 0], ["default"], ["default"]))

    def test_uv_set_seams(self):
        polys, _g, _m, uvs = obj.polygons(self.mesh)
        values, overrides = obj.uv_set(self.mesh, polys, uvs)
        # One UV per vertex first; vertex 2 is used with a second UV in polygon 1 (a seam).
        # Vertex 1 is used with vt 5 there, which equals its own vt 2, so that is no seam.
        self.assertEqual(values[:6], [[0, 0], [0.5, 0], [0.5, 1], [0, 1], [1, 0], [1, 1]])
        self.assertEqual(values[6:], [[0.6, 0.9]])
        self.assertEqual(overrides, [[1, 2, 6]])
        flipped, _ = obj.uv_set(self.mesh, polys, uvs, flip_v=True)
        self.assertEqual(flipped[2], [0.5, 0.0])
        # What a DSON reader rebuilds from it matches the OBJ corner for corner.
        lookup = {(p, v): u for p, v, u in overrides}
        for pi, (poly, tex) in enumerate(zip(polys, uvs)):
            if tex is None:
                continue
            for v, t in zip(poly, tex):
                self.assertEqual(tuple(values[lookup.get((pi, v), v)]), self.mesh.uvs[t])


class CliTests(unittest.TestCase):
    def test_poser_is_a_subcommand(self):
        self.assertIn("poser", cli.SUBCOMMANDS)
        args = cli._poser_parser().parse_args(["--library", "L", "--out", "O", "--base-library", "B",
                                               "--item", "/Runtime/Libraries/Character/x.cr2", "--overwrite"])
        self.assertEqual((args.library, args.out, args.base_library, args.item, args.overwrite),
                         ("L", "O", ["B"], ["/Runtime/Libraries/Character/x.cr2"], True))


@unittest.skipUnless(os.path.isdir(os.path.join(REAL_LIBRARY, "Runtime", "Libraries", "Character", "Angelica")),
                     "no library with the generation-4 Poser products")
class RealFileTests(unittest.TestCase):
    def test_all_files_of_both_products(self):
        libs = os.path.join(REAL_LIBRARY, "Runtime", "Libraries")
        files = []
        for sub in ("Character/Angelica", "Pose/Angelica", "Character/Powerage/SupremeArmorM4",
                    "Props/Powerage/SupremeArmorM4"):
            folder = os.path.join(libs, sub)
            files += [os.path.join(folder, n) for n in sorted(os.listdir(folder))
                      if n.lower().endswith(reader.FIGURE_EXT + reader.POSE_EXT)]
        self.assertEqual(len(files), 41)
        conforming = 0
        for path in files:
            pf = reader.parse(path)
            self.assertEqual(pf.warnings, [], path)
            self.assertEqual(pf.version, "5", path)
            self.assertLessEqual(pf.max_depth, 8, path)
            real = [m for m in pf.materials if m.name != "Preview"]
            self.assertTrue(real, path)
            for m in real:
                for ref in m.maps.values():
                    self.assertIsNotNone(reader.resolve_ref(ref, [REAL_LIBRARY]), (path, ref))
            if pf.kind == "pz2":
                self.assertEqual((pf.geometry, pf.actors), ([], []), path)
                continue
            rels = reader.geometry_paths(pf, [REAL_LIBRARY])
            self.assertEqual(len(rels), 1, path)
            self.assertIsNotNone(rels[0], path)
            mesh = obj.read_obj(os.path.join(REAL_LIBRARY, rels[0].lstrip("/")))
            self.assertEqual(mesh.warnings, [], path)
            self.assertTrue(all(t is not None for t in mesh.face_uvs), path)
            named = {m.name for m in real}
            self.assertTrue(set(mesh.materials) <= named, (path, mesh.materials, named))
            if pf.kind == "cr2":
                conforming += pf.is_conforming
                self.assertTrue(set(mesh.groups) <= {a.geom_group for a in pf.bones}, path)
                for a in pf.bones:
                    self.assertIsNotNone(a.origin, (path, a.name))
                    for m in a.morphs:          # delta indices are local to the actor's group
                        self.assertEqual(m.vertices, len(mesh.group_vertices(a.geom_group)), (path, m.name))
            else:
                self.assertEqual(len(pf.actors), 1, path)
                self.assertEqual(pf.actors[0].kind, "prop", path)
        self.assertEqual(conforming, 10)       # every armor piece; the Angelica items declare no target


if __name__ == "__main__":
    unittest.main()
