"""Tests for Layfigure Import (stdlib unittest, synthetic fixtures).

Fixtures are built under $LAYFIGURE_IMPORT_TEST_TMP (default: system temp dir).

    LAYFIGURE_IMPORT_TEST_TMP=/some/scratch python3 -B -m unittest discover -s tests -v
"""
import gzip
import io
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import layfigure_import as ia                      # noqa: E402
from layfigure_import import cli, dson, extract    # noqa: E402
from layfigure_import.constants import MANIFEST_NAME, STAGING_DIRNAME  # noqa: E402

BASE_TMP = os.environ.get("LAYFIGURE_IMPORT_TEST_TMP") or tempfile.gettempdir()
SEVENZ = extract.find_tool("7z")


def duf(asset_type="character", asset_id="/People/Genesis 9/Hero.duf", pad=""):
    return json.dumps({
        "file_version": "0.6.0.0",
        "asset_info": {"id": asset_id.replace(" ", "%20"), "type": asset_type,
                       "contributor": {"author": "Test"}, "revision": "1.0"},
        "scene": {"pad": pad},
    }).encode("utf-8")


SUPPLEMENT = (b'<ProductSupplement VERSION="0.1">\n <ProductName VALUE="Hero for Genesis 9"/>\n'
              b' <InstallTypes VALUE="Content"/>\n</ProductSupplement>\n')
MANIFEST_DSX = (b'<DAZInstallManifest VERSION="0.1">\n <GlobalID VALUE="x"/>\n'
                b' <File TARGET="Content" ACTION="Install" VALUE="Content/People/Genesis 9/Hero.duf"/>\n'
                b'</DAZInstallManifest>\n')
PNG = b"\x89PNG\r\n\x1a\n" + b"fakepng"

DIM_FILES = {
    "Content/data/Daz 3D/Genesis 9/Base/Morphs/Test/Hero/Hero Body.dsf": gzip.compress(duf("modifier")),
    "Content/People/Genesis 9/Characters/Hero.duf": duf("character", "/People/Genesis 9/Characters/Hero.duf"),
    "Content/People/Genesis 9/Characters/Hero.png": PNG,
    "Content/People/Genesis 9/Characters/Hero.tip.png": PNG,
    "Content/People/Genesis 9/Characters/Hero Shape.duf": b"\xef\xbb\xbf" + duf("preset_shape"),
    "Content/People/Genesis 9/Characters/Hero Shape.duf.png": PNG,
    "Content/Runtime/Textures/Test/Hero/skin.jpg": b"jpegdata",
    "Manifest.dsx": MANIFEST_DSX,
    "Supplement.dsx": SUPPLEMENT,
}


def make_zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def zip_bytes(files):
    buf = io.BytesIO()
    make_zip(buf, files)
    return buf.getvalue()


def tree(root):
    """{relative posix path: bytes} for every file below root."""
    out = {}
    root = Path(root)
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    return out


def write_tree(root, files):
    for rel, data in files.items():
        p = Path(root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def make_rar4_store(path, files):
    """Hand-written RAR 4 archive using the 'store' method (no rar binary)."""
    def block(body):
        return struct.pack("<H", zlib.crc32(body) & 0xFFFF) + body
    out = b"Rar!\x1a\x07\x00"
    out += block(struct.pack("<BHHHI", 0x73, 0, 13, 0, 0))
    for name, data in files.items():
        raw = name.replace("/", "\\").encode("ascii")
        body = struct.pack("<BHHIIBIIBBHI", 0x74, 0x8000, 32 + len(raw), len(data), len(data),
                           2, zlib.crc32(data) & 0xFFFFFFFF, 0x5A210000, 20, 0x30,
                           len(raw), 0x20) + raw
        out += block(body) + data
    out += block(struct.pack("<BHH", 0x7B, 0x4000, 7))
    Path(path).write_bytes(out)
    return path


class Base(unittest.TestCase):
    def setUp(self):
        os.makedirs(BASE_TMP, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="iatest-", dir=BASE_TMP))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.lib = self.tmp / "library"
        self.src = self.tmp / "src"
        self.src.mkdir()

    def manifest(self):
        with open(self.lib / MANIFEST_NAME, encoding="utf-8") as fh:
            return json.load(fh)

    def assertNoStaging(self):
        self.assertFalse((self.lib / STAGING_DIRNAME).exists(), "staging dir left behind")
        self.assertEqual([p for p in self.lib.rglob(".ia-tmp-*")], [])


class DsonHelperTests(Base):
    def test_plain_gzip_and_bom(self):
        data = duf("wearable")
        variants = {"plain.duf": data, "gz.duf": gzip.compress(data),
                    "bom.duf": b"\xef\xbb\xbf" + data,
                    "gzbom.dsf": gzip.compress(b"\xef\xbb\xbf" + data)}
        write_tree(self.tmp, variants)
        for name in variants:
            self.assertEqual(dson.load_json(self.tmp / name)["asset_info"]["type"], "wearable", name)
            self.assertEqual(dson.read_asset_info(self.tmp / name)["type"], "wearable", name)

    def test_asset_info_beyond_head_and_garbage(self):
        doc = {"pad": "x" * 200000, "asset_info": {"type": "scene"}}
        (self.tmp / "big.duf").write_bytes(gzip.compress(json.dumps(doc).encode()))
        self.assertEqual(dson.read_asset_type(self.tmp / "big.duf"), "scene")
        (self.tmp / "bad.duf").write_bytes(b"\x1f\x8bnot really gzip")
        self.assertIsNone(dson.read_asset_info(self.tmp / "bad.duf"))
        (self.tmp / "bad2.duf").write_bytes(b"{ not json")
        self.assertIsNone(dson.read_asset_info(self.tmp / "bad2.duf"))


class SanitizeTests(unittest.TestCase):
    def test_windows_names(self):
        s = ia.sanitize_component
        self.assertEqual(s('a<b>c:d"e|f?g*h'), "a_b_c_d_e_f_g_h")
        self.assertEqual(s("trailing. . "), "trailing")
        self.assertEqual(s("..."), "_")
        self.assertEqual(s("NUL"), "_NUL")
        self.assertEqual(s("com1.txt"), "_com1.txt")
        self.assertEqual(s("ReadMe's"), "ReadMe's")
        self.assertEqual(s("e\u0301"), "\u00e9")  # NFD -> NFC


class ImportTests(Base):
    def test_dim_package(self):
        z = make_zip(self.src / "IM00012345-01_HeroforGenesis9.zip", DIM_FILES)
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(r.status, "imported")
        p = r.product
        self.assertEqual(p["name"], "Hero for Genesis 9")
        self.assertEqual(p["id"], "hero-for-genesis-9")
        self.assertEqual(p["group"], "IM00012345")
        self.assertEqual(p["source"], z.name)
        self.assertEqual(p["sha256"], ia.importer.sha256_file(z))
        self.assertEqual(p["formats"], ["dson"])
        self.assertEqual(p["figures"], ["Genesis 9"])
        expected = sorted((k[len("Content/"):] for k in DIM_FILES if k.startswith("Content/")),
                          key=str.lower)
        self.assertEqual(p["files"], expected)
        self.assertEqual(sorted(tree(self.lib)), sorted(expected + [MANIFEST_NAME]))
        self.assertEqual(r.counts["copy"], len(expected))
        load = {l["path"]: l for l in p["loadable"]}
        self.assertEqual(set(load), {"People/Genesis 9/Characters/Hero.duf",
                                     "People/Genesis 9/Characters/Hero Shape.duf"})
        hero = load["People/Genesis 9/Characters/Hero.duf"]
        self.assertEqual((hero["type"], hero["name"], hero["thumbnail"]),
                         ("character", "Hero", "People/Genesis 9/Characters/Hero.png"))
        shape = load["People/Genesis 9/Characters/Hero Shape.duf"]
        self.assertEqual((shape["type"], shape["thumbnail"]),
                         ("preset_shape", "People/Genesis 9/Characters/Hero Shape.duf.png"))
        m = self.manifest()
        self.assertEqual((m["format"], m["version"]), ("layfigure-library", 1))
        self.assertEqual(len(m["products"]), 1)
        self.assertEqual(set(m["products"][0]) >= {"id", "name", "source", "sha256", "installed",
                                                   "files", "formats", "figures", "loadable",
                                                   "warnings"}, True)
        self.assertNoStaging()

    def test_product_folder_wrapper_junk_and_promos(self):
        z = make_zip(self.src / "Cool Dress.zip", {
            "Cool Dress/My Library/People/Genesis 8 Female/Clothing/Dress.duf": duf("wearable"),
            "Cool Dress/My Library/data/Vendor/Cool Dress/Dress/dress.dsf": duf("figure"),
            "Cool Dress/My Library/data/DAZ 3D/Genesis 8/Female/Morphs/V/fit.dsf": duf("modifier"),
            "Cool Dress/promo1.jpg": b"promo",
            "Cool Dress/readme.txt": b"hello",
            "Cool Dress/installer.url": b"[InternetShortcut]",
            "__MACOSX/Cool Dress/._promo1.jpg": b"junk",
            "Cool Dress/.DS_Store": b"junk",
            "Cool Dress/My Library/People/Thumbs.db": b"junk",
        })
        r = ia.import_bundle(z, self.lib)
        files = set(r.product["files"])
        self.assertEqual(files, {
            "People/Genesis 8 Female/Clothing/Dress.duf",
            "data/Vendor/Cool Dress/Dress/dress.dsf",
            "data/DAZ 3D/Genesis 8/Female/Morphs/V/fit.dsf",
            "Documentation/Cool Dress/promo1.jpg",
            "Documentation/Cool Dress/readme.txt"})
        self.assertEqual(r.product["name"], "Cool Dress")
        self.assertEqual(r.product["figures"], ["Genesis 8 Female"])
        self.assertEqual(r.product["loadable"][0]["type"], "wearable")
        self.assertTrue(any("installer.url" in w for w in r.warnings))
        self.assertFalse(any("MACOSX" in f or "DS_Store" in f or "Thumbs" in f
                             for f in tree(self.lib)))

    def test_deep_nesting_and_multiple_roots(self):
        z = make_zip(self.src / "multi.zip", {
            "a/b/c/My DAZ 3D Library/Props/One/one.duf": duf("prop"),
            "a/part2/Content/Environments/Two/two.duf": duf("scene"),
            "a/part2/Content/runtime/textures/Two/t.png": PNG,
        })
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(set(r.product["files"]), {
            "Props/One/one.duf", "Environments/Two/two.duf", "Runtime/Textures/Two/t.png"})
        self.assertEqual({l["type"] for l in r.product["loadable"]}, {"prop", "scene"})

    def test_nested_zip_in_zip(self):
        inner = zip_bytes(DIM_FILES)
        middle = zip_bytes({"IM00012345-01_Hero.zip": inner, "promo.jpg": b"p"})
        z = self.src / "bundle.zip"
        make_zip(z, {"stuff/middle.zip": middle, "cover.png": PNG})
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(r.product["name"], "Hero for Genesis 9")
        self.assertIn("People/Genesis 9/Characters/Hero.duf", r.product["files"])
        self.assertIn("Documentation/Hero for Genesis 9/promo.jpg", r.product["files"])
        self.assertIn("Documentation/Hero for Genesis 9/cover.png", r.product["files"])
        self.assertFalse(any(f.endswith(".zip") for f in tree(self.lib)))
        self.assertNoStaging()

    def test_nesting_limit(self):
        inner = zip_bytes(DIM_FILES)
        middle = zip_bytes({"inner.zip": inner})
        z = make_zip(self.src / "outer.zip", {
            "middle.zip": middle, "Props/x.duf": duf("prop")})
        r = ia.import_bundle(z, self.lib, limits=ia.Limits(max_depth=2))
        self.assertEqual(r.product["files"], ["Props/x.duf"])
        self.assertTrue(any("nesting limit" in w for w in r.warnings), r.warnings)

    @unittest.skipUnless(SEVENZ, "7z binary not available")
    def test_7z_archive(self):
        stage = self.tmp / "build7z"
        write_tree(stage, {k: v for k, v in DIM_FILES.items()})
        arc = self.src / "hero.7z"
        subprocess.run([SEVENZ, "a", "-bd", "-y", str(arc), "."], cwd=stage, check=True,
                       stdout=subprocess.DEVNULL)
        self.assertEqual(extract.detect_kind(arc), "7z")
        r = ia.import_bundle(arc, self.lib)
        self.assertEqual(r.product["name"], "Hero for Genesis 9")
        self.assertEqual(len(r.product["files"]), 7)
        self.assertEqual((self.lib / "Runtime/Textures/Test/Hero/skin.jpg").read_bytes(), b"jpegdata")
        self.assertNoStaging()

    @unittest.skipUnless(SEVENZ, "7z binary not available")
    def test_7z_with_symlink_is_scrubbed(self):
        stage = self.tmp / "build7z"
        write_tree(stage, {"Props/a.duf": duf("prop")})
        os.symlink("/etc/passwd", stage / "Props" / "link.duf")
        arc = self.src / "links.7z"
        subprocess.run([SEVENZ, "a", "-bd", "-y", "-snl", str(arc), "."], cwd=stage, check=True,
                       stdout=subprocess.DEVNULL)
        r = ia.import_bundle(arc, self.lib)
        self.assertEqual(r.product["files"], ["Props/a.duf"])
        self.assertFalse((self.lib / "Props" / "link.duf").exists())

    def test_rar_store_fixture(self):
        """A hand-built store-only RAR4 file (no rar binary exists here)."""
        if not extract.available_extractors("rar"):
            self.skipTest("no rar-capable extractor")
        arc = make_rar4_store(self.src / "poses.rar", {
            "Poses Pack/People/Genesis 9/Poses/wave.duf": duf("preset_pose"),
            "Poses Pack/promo.jpg": b"promo"})
        self.assertEqual(extract.detect_kind(arc), "rar")
        try:
            r = ia.import_bundle(arc, self.lib)
        except ia.ExtractionError as exc:
            self.skipTest("extractors rejected the synthetic RAR4 fixture: %s" % exc)
        self.assertEqual(set(r.product["files"]), {
            "People/Genesis 9/Poses/wave.duf", "Documentation/poses/promo.jpg"})
        self.assertEqual(r.product["loadable"][0]["type"], "preset_pose")

    def test_headless_poser_bundle(self):
        z = make_zip(self.src / "OldProp.zip", {
            "Libraries/Props/Old/thing.pp2": b"{ version }",
            "Libraries/Props/Old/thing.png": PNG,
            "Libraries/Character/Old/fig.crz": b"x",
            "Geometries/Old/thing.obj": b"v 0 0 0",
            "textures/Old/thing.jpg": b"j",
        })
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(set(r.product["files"]), {
            "Runtime/Libraries/Props/Old/thing.pp2", "Runtime/Libraries/Props/Old/thing.png",
            "Runtime/Libraries/Character/Old/fig.crz", "Runtime/Geometries/Old/thing.obj",
            "Runtime/Textures/Old/thing.jpg"})
        self.assertEqual(r.product["formats"], ["poser"])
        self.assertEqual(r.product["loadable"], [])
        self.assertTrue(any("Layfigure cannot load" in w for w in r.warnings))

    def test_poser_runtime_and_mixed_formats(self):
        z = make_zip(self.src / "Mixed.zip", {
            "Runtime/libraries/Pose/x.pz2": b"x",
            "People/Genesis 3 Male/x.duf": duf("preset_pose")})
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(r.product["formats"], ["dson", "poser"])
        self.assertIn("Runtime/Libraries/Pose/x.pz2", r.product["files"])
        self.assertFalse(any("cannot load" in w for w in r.warnings))

    def test_case_collision_merge_into_existing(self):
        write_tree(self.lib, {
            "data/Daz 3D/Genesis 9/Base/base.dsf": duf("figure"),
            "People/Genesis 9/Genesis 9.duf": duf("character")})
        z = make_zip(self.src / "morphs.zip", {
            "Content/DATA/DAZ 3D/genesis 9/Base/Morphs/new.dsf": duf("modifier"),
            "Content/data/daz 3d/Genesis 9/Base/Morphs/other.dsf": duf("modifier"),
            "Content/people/GENESIS 9/Characters/New.duf": duf("character"),
            "Content/Props/Thing/a.duf": duf("prop"),
            "Content/props/thing/b.duf": duf("prop")})
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(set(r.product["files"]), {
            "data/Daz 3D/Genesis 9/Base/Morphs/new.dsf",
            "data/Daz 3D/Genesis 9/Base/Morphs/other.dsf",
            "People/Genesis 9/Characters/New.duf",
            "Props/Thing/a.duf", "Props/Thing/b.duf"})
        self.assertEqual(sorted(os.listdir(self.lib / "data")), ["Daz 3D"])
        self.assertEqual(sorted(os.listdir(self.lib / "People")), ["Genesis 9"])
        self.assertEqual(sorted(os.listdir(self.lib / "Props")), ["Thing"])
        self.assertEqual(ia.find_case_collisions(self.lib), [])
        self.assertEqual(r.product["figures"], ["Genesis 9"])

    def test_case_duplicate_inside_bundle(self):
        z = make_zip(self.src / "dups.zip", {
            "Props/A/x.duf": duf("prop", pad="1"),
            "props/a/X.DUF": duf("prop", pad="2"),
            "Props/A/same.png": PNG, "PROPS/A/SAME.PNG": PNG})
        r = ia.import_bundle(z, self.lib)
        # one spelling survives per file (the first in sort order of the bundle)
        self.assertEqual([f.lower() for f in r.product["files"]],
                         ["props/a/same.png", "props/a/x.duf"])
        self.assertEqual(len(os.listdir(self.lib / "Props" / "A")), 2)
        self.assertEqual(os.listdir(self.lib), ["Props", MANIFEST_NAME]
                         if os.listdir(self.lib)[0] == "Props" else [MANIFEST_NAME, "Props"])
        self.assertEqual(sum("two different files" in w for w in r.warnings), 1)

    def test_idempotent_reimport(self):
        z = make_zip(self.src / "hero.zip", DIM_FILES)
        r1 = ia.import_bundle(z, self.lib)
        before = tree(self.lib)
        m1 = self.manifest()
        r2 = ia.import_bundle(z, self.lib)
        self.assertEqual(r2.counts["copy"], 0)
        self.assertEqual(r2.counts["identical"], r1.counts["copy"])
        self.assertEqual(r2.bytes_written, 0)
        m2 = self.manifest()
        self.assertEqual(len(m2["products"]), 1)
        for key in ("id", "name", "sha256", "files", "loadable", "figures", "formats", "warnings"):
            self.assertEqual(m1["products"][0][key], m2["products"][0][key], key)
        after = tree(self.lib)
        del before[MANIFEST_NAME], after[MANIFEST_NAME]
        self.assertEqual(before, after)

    def test_same_name_different_archive_gets_distinct_id(self):
        a = make_zip(self.src / "a.zip", DIM_FILES)
        other = dict(DIM_FILES)
        other["Content/People/Genesis 9/Characters/Extra.duf"] = duf("character")
        b = make_zip(self.src / "b.zip", other)
        ra = ia.import_bundle(a, self.lib)
        rb = ia.import_bundle(b, self.lib)
        self.assertNotEqual(ra.product["id"], rb.product["id"])
        self.assertTrue(rb.product["id"].startswith("hero-for-genesis-9-"))
        self.assertEqual(len(self.manifest()["products"]), 2)
        rb2 = ia.import_bundle(b, self.lib)
        self.assertEqual(rb2.product["id"], rb.product["id"])
        self.assertEqual(len(self.manifest()["products"]), 2)

    def test_conflict_keep_then_overwrite(self):
        old, new = duf("prop", pad="old"), duf("scene", pad="new")
        write_tree(self.lib, {"Props/T/thing.duf": old})
        z = make_zip(self.src / "t.zip", {"Props/T/thing.duf": new, "Props/T/extra.duf": new})
        r = ia.import_bundle(z, self.lib)
        self.assertEqual((r.counts["conflict"], r.counts["copy"]), (1, 1))
        self.assertEqual((self.lib / "Props/T/thing.duf").read_bytes(), old)
        self.assertTrue(any("conflict" in w and "Props/T/thing.duf" in w for w in r.warnings))
        # loadable type reflects what is actually in the library
        types = {l["path"]: l["type"] for l in r.product["loadable"]}
        self.assertEqual(types["Props/T/thing.duf"], "prop")
        r = ia.import_bundle(z, self.lib, overwrite=True)
        self.assertEqual((r.counts["overwrite"], r.counts["identical"]), (1, 1))
        self.assertEqual((self.lib / "Props/T/thing.duf").read_bytes(), new)
        self.assertTrue(any("overwrote" in w for w in r.warnings))
        self.assertEqual(len(self.manifest()["products"]), 1)

    def test_file_blocks_folder(self):
        write_tree(self.lib, {"Props/T": b"i am a file"})
        z = make_zip(self.src / "t.zip", {"Props/T/thing.duf": duf("prop"),
                                          "Props/U/ok.duf": duf("prop")})
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(r.product["files"], ["Props/U/ok.duf"])
        self.assertEqual(r.counts["skip"], 1)
        self.assertEqual((self.lib / "Props/T").read_bytes(), b"i am a file")

    def test_path_traversal_and_symlink_entries(self):
        z = self.src / "evil.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("Props/ok.duf", duf("prop"))
            zf.writestr("../escape1.duf", b"x")
            zf.writestr("Props/../../escape2.duf", b"x")
            zf.writestr("/abs_escape3.duf", b"x")
            zf.writestr("C:\\escape4.duf", b"x")
            zf.writestr("..\\..\\escape5.duf", b"x")
            link = zipfile.ZipInfo("Props/link.duf")
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(link, "/etc/passwd")
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(r.product["files"], ["Props/ok.duf"])
        self.assertEqual(sum("unsafe archive entry" in w for w in r.warnings), 5)
        self.assertEqual(sum("symlink" in w for w in r.warnings), 1)
        everything = [p.name for p in self.tmp.rglob("*")] + [p.name for p in Path(BASE_TMP).glob("*")]
        self.assertFalse(any("escape" in n for n in everything), everything)
        self.assertFalse(os.path.exists("/abs_escape3.duf"))

    def test_backslash_entry_names(self):
        z = make_zip(self.src / "win.zip", {
            "Content\\People\\Genesis 9\\Poses\\wave.duf": duf("preset_pose"),
            "Content\\People\\Genesis 9\\Poses\\wave.png": PNG,
            "Content\\Empty Folder\\": b""})
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(r.product["files"], ["People/Genesis 9/Poses/wave.duf",
                                              "People/Genesis 9/Poses/wave.png"])
        self.assertTrue((self.lib / "People" / "Genesis 9" / "Poses" / "wave.duf").is_file())
        self.assertFalse(any("\\" in n for n in tree(self.lib)))

    def test_cp437_and_unflagged_utf8_names(self):
        z = self.src / "names.zip"
        make_zip(z, {"Props/CafX/a.duf": duf("prop"), "Props/NaXXve/b.duf": duf("prop")})
        raw = z.read_bytes()
        self.assertEqual(raw.count(b"CafX"), 2)
        raw = raw.replace(b"CafX", b"Caf\x82")                    # cp437 e-acute
        raw = raw.replace(b"NaXXve", "Na\u00efve".encode("utf-8"))  # utf-8, flag not set
        z.write_bytes(raw)
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(r.product["files"], ["Props/Caf\u00e9/a.duf", "Props/Na\u00efve/b.duf"])

    def test_windows_illegal_names_are_sanitised(self):
        z = make_zip(self.src / "names.zip", {
            'People/Genesis 9/Vendor: "Best"?/pose 1*.duf': duf("preset_pose"),
            "People/Genesis 9/Trailing. /x.duf": duf("preset_pose"),
            "People/Genesis 9/aux/y.duf": duf("preset_pose")})
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(set(r.product["files"]), {
            "People/Genesis 9/Vendor_ _Best__/pose 1_.duf",
            "People/Genesis 9/Trailing/x.duf", "People/Genesis 9/_aux/y.duf"})
        self.assertEqual(sum("renamed" in w for w in r.warnings), 3)
        for f in r.product["files"]:
            self.assertTrue((self.lib / f).is_file())

    def test_illegal_names_from_directory_source(self):
        d = self.src / "bundle"
        try:
            write_tree(d, {"Props/What?/a:b.duf": duf("prop")})
        except OSError:
            self.skipTest("fixture filesystem rejects Windows-illegal names")
        r = ia.import_bundle(d, self.lib)
        self.assertEqual(r.product["files"], ["Props/What_/a_b.duf"])
        self.assertTrue(any("renamed" in w for w in r.warnings))

    def test_loose_files_go_to_unsorted(self):
        z = make_zip(self.src / "Loose Pack.zip", {
            "stuff/a.duf": duf("preset_pose", "/somewhere/else/a.duf"),
            "stuff/a.png": PNG, "stuff/sub/b.duf": duf("preset_pose", "/b.duf"),
            "notes.txt": b"n"})
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(set(r.product["files"]), {
            "Unsorted/Loose Pack/a.duf", "Unsorted/Loose Pack/a.png",
            "Unsorted/Loose Pack/sub/b.duf", "Documentation/Loose Pack/notes.txt"})
        self.assertTrue(any("Unsorted/Loose Pack" in w for w in r.warnings))
        self.assertEqual(r.product["loadable"][0]["thumbnail"], "Unsorted/Loose Pack/a.png")

    def test_loose_files_placed_by_asset_id(self):
        z = make_zip(self.src / "poses.zip", {
            "Poses/Wave/wave.duf": duf("preset_pose", "/People/Genesis 9/Poses/Wave/wave.duf"),
            "Poses/Wave/wave.png": PNG,
            "Poses/Wave/bow.duf": duf("preset_pose", "/People/Genesis 9/Poses/Wave/bow.duf")})
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(set(r.product["files"]), {
            "People/Genesis 9/Poses/Wave/wave.duf", "People/Genesis 9/Poses/Wave/wave.png",
            "People/Genesis 9/Poses/Wave/bow.duf"})
        self.assertTrue(any("asset_info.id" in w for w in r.warnings))

    def test_directory_source_is_copied_not_moved(self):
        d = self.src / "Unpacked Thing"
        files = {"Content/People/Genesis 9/x.duf": duf("character"),
                 "Content/data/V/Genesis 9/m.dsf": duf("modifier"),
                 "extras.zip": zip_bytes({"Props/extra.duf": duf("prop")})}
        write_tree(d, files)
        before = tree(d)
        r = ia.import_bundle(d, self.lib)
        self.assertEqual(tree(d), before)
        self.assertEqual(set(r.product["files"]), {
            "People/Genesis 9/x.duf", "data/V/Genesis 9/m.dsf", "Props/extra.duf"})
        self.assertEqual(r.product["name"], "Unpacked Thing")
        self.assertEqual(r.product["sha256"], ia.importer.sha256_tree(d))
        r2 = ia.import_bundle(d, self.lib)
        self.assertEqual(r2.counts["copy"], 0)
        self.assertEqual(len(self.manifest()["products"]), 1)
        self.assertNoStaging()

    def test_source_inside_library_rejected(self):
        write_tree(self.lib, {"People/x.duf": duf()})
        with self.assertRaises(ia.LayfigureImportError):
            ia.import_bundle(self.lib / "People", self.lib)

    def test_dry_run_writes_nothing(self):
        z = make_zip(self.src / "hero.zip", DIM_FILES)
        stage = self.tmp / "stage"
        r = ia.import_bundle(z, self.lib, dry_run=True, staging_dir=stage)
        self.assertEqual(r.status, "dry-run")
        self.assertFalse(self.lib.exists())
        self.assertFalse(stage.exists())
        self.assertEqual(r.counts["copy"], 7)
        self.assertEqual(len(r.product["loadable"]), 2)
        self.assertEqual(r.product["loadable"][0]["type"], "preset_shape")
        # against an existing library: nothing changes, conflicts are reported
        write_tree(self.lib, {"people/genesis 9/characters/hero.duf": b"different"})
        before = tree(self.lib)
        listing = sorted(str(p) for p in self.lib.rglob("*"))
        r = ia.import_bundle(z, self.lib, dry_run=True, staging_dir=stage)
        self.assertEqual(tree(self.lib), before)
        self.assertEqual(sorted(str(p) for p in self.lib.rglob("*")), listing)
        self.assertEqual((r.counts["conflict"], r.counts["copy"]), (1, 6))
        self.assertIn("people/genesis 9/characters/hero.duf", r.product["files"])
        self.assertFalse((self.lib / MANIFEST_NAME).exists())

    def test_unsupported_and_batch_continues(self):
        exe = self.src / "setup.exe"
        exe.write_bytes(b"MZ\x90\x00" + b"\0" * 64)
        disguised = self.src / "installer.zip"
        disguised.write_bytes(b"MZ\x90\x00" + b"\0" * 64)
        unknown = self.src / "notes.dat"
        unknown.write_bytes(b"hello")
        corrupt = self.src / "broken.zip"
        corrupt.write_bytes(b"PK\x03\x04 this is not a zip")
        nocontent = make_zip(self.src / "tool.zip", {"bin/tool.dll": b"x", "readme.txt": b"y"})
        good = make_zip(self.src / "hero.zip", DIM_FILES)
        missing = self.src / "missing.zip"
        with self.assertRaises(ia.UnsupportedFormatError):
            ia.import_bundle(exe, self.lib)
        reports = ia.import_many([exe, disguised, unknown, corrupt, nocontent, missing, good],
                                 self.lib)
        self.assertEqual([r.status for r in reports],
                         ["unsupported", "unsupported", "unsupported", "error", "no-content",
                          "error", "imported"])
        self.assertTrue(all(r.error for r in reports[:6]))
        self.assertEqual(len(self.manifest()["products"]), 1)
        self.assertEqual(sorted(os.listdir(self.lib)),
                         sorted(["data", "People", "Runtime", MANIFEST_NAME]))

    def test_size_and_entry_limits(self):
        z = make_zip(self.src / "big.zip", {"Props/big.duf": b"0" * 200000})
        with self.assertRaises(ia.ExtractionError):
            ia.import_bundle(z, self.lib, limits=ia.Limits(max_total_bytes=1000))
        with self.assertRaises(ia.ExtractionError):
            ia.import_bundle(z, self.lib, limits=ia.Limits(max_file_bytes=1000))
        many = make_zip(self.src / "many.zip", {"Props/%d.duf" % i: b"{}" for i in range(20)})
        with self.assertRaises(ia.ExtractionError):
            ia.import_bundle(many, self.lib, limits=ia.Limits(max_entries=5))
        self.assertNoStaging()

    def test_encrypted_zip_rejected(self):
        z = make_zip(self.src / "enc.zip", {"Props/a.duf": duf("prop")})
        raw = bytearray(z.read_bytes())
        for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            i = raw.find(sig)
            raw[i + off] |= 1
        z.write_bytes(bytes(raw))
        with self.assertRaises(ia.ExtractionError) as cm:
            ia.import_bundle(z, self.lib)
        self.assertIn("password", str(cm.exception))

    def test_no_extractor_available(self):
        arc = self.src / "x.7z"
        arc.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\0" * 32)
        with mock.patch.object(extract, "find_tool", return_value=None):
            with self.assertRaises(ia.NoExtractorError) as cm:
                ia.import_bundle(arc, self.lib)
            self.assertIn("install", str(cm.exception))
            reports = ia.import_many([arc], self.lib)
        self.assertEqual(reports[0].status, "error")

    def test_corrupt_manifest_is_not_clobbered(self):
        write_tree(self.lib, {MANIFEST_NAME: b"{ broken"})
        z = make_zip(self.src / "hero.zip", DIM_FILES)
        with self.assertRaises(ia.ManifestError):
            ia.import_bundle(z, self.lib)
        self.assertEqual((self.lib / MANIFEST_NAME).read_bytes(), b"{ broken")
        self.assertEqual(sorted(os.listdir(self.lib)), [MANIFEST_NAME])


class ScanDoctorTests(Base):
    SUPPORT = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<ContentDBInstall VERSION="1.0">\n <Products>\n'
        '  <Product VALUE="Heath 9">\n   <Assets>\n'
        '    <Asset VALUE="People/Genesis 9/Characters/Heath 9.duf"/>\n   </Assets>\n'
        '   <SupportAssets VALUE="/Runtime/Support/STORE_1_Heath_9.dsx">\n'
        '    <SupportAsset VALUE="/data/DAZ 3D/Genesis 9/Base/Morphs/Heath/Heath.dsf"/>\n'
        '    <SupportAsset VALUE="/People/Genesis 9/Characters/Heath 9.duf"/>\n'
        '    <SupportAsset VALUE="/People/Genesis 9/Characters/Missing.duf"/>\n'
        '   </SupportAssets>\n  </Product>\n </Products>\n</ContentDBInstall>\n').encode()

    def build_library(self):
        write_tree(self.lib, {
            "data/Daz 3D/Genesis 9/Base/Morphs/Heath/Heath.dsf": gzip.compress(duf("modifier")),
            "data/DAZ 3D/Genesis 9/Base/Morphs/Other/o.dsf": duf("modifier"),
            "data/DAZ 3D/Genesis 9/Base/shared.dsf": duf("figure"),
            "data/Daz 3D/Genesis 9/Base/shared.dsf": duf("figure"),
            "data/Daz 3D/Genesis 9/Base/differs.dsf": duf("figure", pad="a"),
            "data/DAZ 3D/Genesis 9/Base/differs.dsf": duf("figure", pad="b"),
            "People/Genesis 9/Characters/Heath 9.duf": duf("character"),
            "People/Genesis 9/Characters/Heath 9.png": PNG,
            "People/Genesis 9/Genesis 9.duf": duf("character"),
            "Props/Thing/thing.duf": duf("prop"),
            "Props/Thing/Readme.txt": b"a", "Props/Thing/README.TXT": b"a",
            "Runtime/Support/STORE_1_Heath_9.dsx": self.SUPPORT,
            "Runtime/Support/STORE_1_Heath_9.dsa": b"// script",
            "Runtime/Textures/t.jpg": b"j",
            ".daz_library/.lock": b"",
        })

    def test_scan_with_external_manifest(self):
        self.build_library()
        before = tree(self.lib)
        out = self.tmp / "out" / "manifest.json"
        m = ia.scan_library(self.lib, manifest_out=out)
        self.assertEqual(tree(self.lib), before)
        self.assertFalse((self.lib / MANIFEST_NAME).exists())
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), m)
        self.assertEqual((m["format"], m["version"]), ("layfigure-library", 1))
        by_id = {p["id"]: p for p in m["products"]}
        self.assertEqual(set(by_id), {"store-1-heath-9", "pre-existing"})
        heath = by_id["store-1-heath-9"]
        self.assertEqual(heath["name"], "Heath 9")
        self.assertEqual(set(heath["files"]), {
            "People/Genesis 9/Characters/Heath 9.duf",
            "data/Daz 3D/Genesis 9/Base/Morphs/Heath/Heath.dsf",
            "Runtime/Support/STORE_1_Heath_9.dsx", "Runtime/Support/STORE_1_Heath_9.dsa"})
        self.assertEqual(heath["loadable"], [{
            "path": "People/Genesis 9/Characters/Heath 9.duf", "type": "character",
            "name": "Heath 9", "thumbnail": "People/Genesis 9/Characters/Heath 9.png"}])
        self.assertIsNone(heath["sha256"])
        rest = by_id["pre-existing"]
        self.assertIn("Props/Thing/thing.duf", rest["files"])
        self.assertFalse(any(f.startswith(".daz_library") for f in rest["files"]))
        self.assertEqual(sum(len(p["files"]) for p in m["products"]), len(before) - 1)
        self.assertEqual(rest["figures"], ["Genesis 9"])

    def test_scan_keeps_imported_products(self):
        z = make_zip(self.src / "hero.zip", DIM_FILES)
        r = ia.import_bundle(z, self.lib)
        write_tree(self.lib, {"Props/Later/added.duf": duf("prop")})
        os.unlink(self.lib / "Runtime/Textures/Test/Hero/skin.jpg")
        m = ia.scan_library(self.lib)
        self.assertEqual(self.manifest(), m)
        by_id = {p["id"]: p for p in m["products"]}
        self.assertEqual(set(by_id), {r.product["id"], "pre-existing"})
        hero = by_id[r.product["id"]]
        self.assertEqual(hero["sha256"], r.product["sha256"])
        self.assertEqual(len(hero["files"]), 6)
        self.assertTrue(any("no longer present" in w for w in hero["warnings"]))
        self.assertEqual(by_id["pre-existing"]["files"], ["Props/Later/added.duf"])
        m2 = ia.scan_library(self.lib)
        self.assertEqual(len(m2["products"]), 2)

    def test_doctor_report_is_read_only(self):
        self.build_library()
        before = tree(self.lib)
        found = ia.find_case_collisions(self.lib)
        self.assertEqual(tree(self.lib), before)
        self.assertEqual([(c["dir"], c["names"], c["kinds"]) for c in found], [
            ("Props/Thing", ["README.TXT", "Readme.txt"], ["file", "file"]),
            ("data", ["DAZ 3D", "Daz 3D"], ["dir", "dir"])])

    def test_doctor_fix_on_fixture_copy(self):
        self.build_library()
        copy = self.tmp / "copy"
        shutil.copytree(self.lib, copy)
        original = tree(self.lib)
        log = ia.fix_case_collisions(copy)
        self.assertEqual(tree(self.lib), original)        # original untouched
        self.assertEqual(len(log["merged"]), 1)
        # identical duplicates removed; the differing file is left for the user
        self.assertEqual(log["duplicates_removed"], 2)
        self.assertEqual(len(log["unresolved"]), 1)
        remaining = ia.find_case_collisions(copy)
        self.assertEqual(log["remaining"], remaining)
        self.assertEqual([c["dir"] for c in remaining], ["data"])
        fixed = tree(copy)
        lowered = {}
        for rel, data in original.items():
            lowered.setdefault(rel.lower(), set()).add(data)
        for rel, data in fixed.items():           # no content lost or altered
            self.assertIn(data, lowered[rel.lower()])
        self.assertEqual({d for datas in lowered.values() for d in datas},
                         set(fixed.values()) | set())
        keep = [d for d in os.listdir(copy / "data") if (copy / "data" / d / "Genesis 9" / "Base" / "Morphs" / "Heath").exists()]
        self.assertEqual(len(keep), 1)
        self.assertTrue((copy / "data" / keep[0] / "Genesis 9/Base/Morphs/Other/o.dsf").exists())
        self.assertEqual(sorted(os.listdir(copy / "Props/Thing")), ["README.TXT", "thing.duf"])

    def test_doctor_fix_clean_merge(self):
        write_tree(self.lib, {"data/Daz 3D/A/a.dsf": b"1", "data/Daz 3D/A/b.dsf": b"2",
                              "data/Daz 3D/A/e.dsf": b"5",
                              "data/DAZ 3D/a/c.dsf": b"3", "data/DAZ 3D/B/d.dsf": b"4"})
        log = ia.fix_case_collisions(self.lib)
        self.assertEqual(log["remaining"], [])
        self.assertEqual(log["unresolved"], [])
        self.assertEqual(sorted(tree(self.lib)), [
            "data/Daz 3D/A/a.dsf", "data/Daz 3D/A/b.dsf", "data/Daz 3D/A/c.dsf",
            "data/Daz 3D/A/e.dsf", "data/Daz 3D/B/d.dsf"])

    def test_import_into_library_with_existing_collision_warns(self):
        write_tree(self.lib, {"data/DAZ 3D/x.dsf": b"1", "data/Daz 3D/y.dsf": b"2"})
        z = make_zip(self.src / "m.zip", {"data/daz 3d/z.dsf": duf("modifier")})
        r = ia.import_bundle(z, self.lib)
        self.assertEqual(r.product["files"], ["data/DAZ 3D/z.dsf"])
        # about the library, not the product: reported beside it, not stored with it
        self.assertTrue(any("case-colliding" in w for w in r.library_warnings))
        self.assertFalse(any("case-colliding" in w for w in r.warnings + r.product["warnings"]))
        self.assertEqual(sorted(os.listdir(self.lib / "data")), ["DAZ 3D", "Daz 3D"])

    def test_library_collision_is_reported_once_per_run(self):
        write_tree(self.lib, {"data/DAZ 3D/x.dsf": b"1", "data/Daz 3D/y.dsf": b"2"})
        a = make_zip(self.src / "a.zip", {"data/daz 3d/a.dsf": duf("modifier")})
        b = make_zip(self.src / "b.zip", {"data/daz 3d/b.dsf": duf("modifier", pad="b")})
        ra, rb = ia.import_many([a, b], self.lib)
        self.assertEqual(len(ra.library_warnings), 1)
        self.assertEqual(rb.library_warnings, [])
        out = io.StringIO()
        c = make_zip(self.src / "c.zip", {"data/daz 3d/c.dsf": duf("modifier", pad="c")})
        d = make_zip(self.src / "d.zip", {"data/daz 3d/d.dsf": duf("modifier", pad="d")})
        with redirect_stdout(out):
            cli.main([str(c), str(d), "--library", str(self.lib), "--no-refit", "--no-characters"])
        self.assertEqual(out.getvalue().count("case-colliding"), 1)
        # a manifest written before this change repeats it on every product: scan drops it
        man = ia.load_manifest(self.lib / MANIFEST_NAME)
        man["products"][0]["warnings"].append("library already has case-colliding entries 'a' and 'A' in data")
        ia.write_manifest(self.lib / MANIFEST_NAME, man)
        self.assertFalse(any("case-colliding" in w for p in ia.scan_library(self.lib)["products"]
                             for w in p["warnings"]))


class ConvertedTests(Base):
    """Converted files in the manifest: with the product they were made from."""
    SRC = "People/Genesis 8 Female/Clothing/Set/Top.duf"
    MADE = ["People/Genesis 9/Clothing/Set/Top.duf", "People/Genesis 9/Clothing/Set/Top.png",
            "data/Vendor/Set/Top/Genesis 9/Top_G9.dsf"]

    def _import(self):
        z = make_zip(self.src / "set.zip", {
            self.SRC: duf("wearable"), "data/Vendor/Set/Top/Top.dsf": duf("figure"),
            "Props/Other/Thing.duf": duf("prop")})
        return z, ia.import_bundle(z, self.lib)

    def _convert(self):
        write_tree(self.lib, {self.MADE[0]: duf("wearable"), self.MADE[1]: PNG, self.MADE[2]: duf("figure"),
                              "People/Genesis 9/Stray/Stray.duf": duf("wearable")})
        return ia.register_converted(self.lib, {
            "/" + self.SRC: ["/" + f for f in self.MADE] + ["/People/Genesis 9/gone.duf"],
            "/People/Elsewhere/Stray.duf": ["/People/Genesis 9/Stray/Stray.duf"]})

    def test_register_converted(self):
        _z, r = self._import()
        self.assertEqual(r.product["figures"], ["Genesis 8 Female"])
        res = self._convert()
        self.assertEqual(res, {"products": [r.product["id"]], "unowned": ["People/Genesis 9/Stray/Stray.duf"]})
        p = ia.load_manifest(self.lib / MANIFEST_NAME)["products"][0]
        for f in self.MADE:
            self.assertIn(f, p["files"])
        self.assertEqual(p["genesis9"], {self.SRC: sorted(self.MADE, key=str.lower)})
        self.assertEqual(p["figures"], ["Genesis 8 Female", "Genesis 9"])      # made for: still first
        made = next(l for l in p["loadable"] if l["path"] == self.MADE[0])
        self.assertEqual((made["type"], made["thumbnail"]), ("wearable", self.MADE[1]))

    def test_scan_and_reimport_keep_converted(self):
        z, _r = self._import()
        self._convert()
        for step in ("scan", "reimport", "scan"):
            if step == "scan":
                ia.scan_library(self.lib)
            else:
                ia.import_bundle(z, self.lib)
            man = ia.load_manifest(self.lib / MANIFEST_NAME)
            p = next(q for q in man["products"] if q.get("sha256"))
            self.assertEqual(p["genesis9"], {self.SRC: sorted(self.MADE, key=str.lower)}, step)
            self.assertEqual(p["figures"], ["Genesis 8 Female", "Genesis 9"], step)
            self.assertIn(self.MADE[2], p["files"], step)
        os.unlink(self.lib / self.MADE[0])
        os.unlink(self.lib / self.MADE[1])
        os.unlink(self.lib / self.MADE[2])
        p = next(q for q in ia.scan_library(self.lib)["products"] if q.get("sha256"))
        self.assertNotIn("genesis9", p)
        self.assertEqual(p["figures"], ["Genesis 8 Female"])

    def test_figure_order_for_a_later_alphabet(self):
        from layfigure_import.library import ordered_figures
        files = ["People/Victoria 4/x.duf", "People/Genesis 9/x.duf", "People/Genesis/x.duf"]
        self.assertEqual(ordered_figures(files), ["Genesis", "Genesis 9", "Victoria 4"])
        self.assertEqual(ordered_figures(files, ["victoria 4", "Nobody"]), ["Victoria 4", "Genesis", "Genesis 9"])


def prop_dsf(label, size_cm):
    return json.dumps({
        "file_version": "0.6.0.0", "asset_info": {"id": "/x.dsf", "type": "prop"},
        "geometry_library": [{"id": "g", "vertices": {"count": 2, "values": [[0, 0, 0], [size_cm, 1, 2]]}}],
        "node_library": [{"id": "n", "type": "node", "label": label}]}).encode("utf-8")


class ScaleTests(Base):
    BIG = {"Fork": 168, "Spoon": 170, "Cup 01": 90, "Wine Bottle": 300, "Chair 01": 1100, "Suitcase": 780,
           "Chair Leg": 5, "Wall": 90000}
    LIFE = {"Fork": 17, "Cup": 9, "Bottle": 30, "Chair": 110, "Suitcase": 78}

    def _files(self, vendor_set, pieces):
        return {"data/V/%s/%s/%s.dsf" % (vendor_set, n, n): gzip.compress(prop_dsf(n, s))
                for n, s in pieces.items()}

    def test_set_scale_votes(self):
        from layfigure_import import scale
        m = [(n, s / 100.0) for n, s in self.BIG.items()]
        self.assertEqual(scale.set_scale(m)[0], 0.1)
        self.assertEqual(scale.set_scale([(n, s / 100.0) for n, s in self.LIFE.items()]), (1.0, ""))
        self.assertEqual(scale.set_scale(m[:3])[0], 1.0)                       # too few pieces
        self.assertEqual(scale.set_scale([("Fork %d" % i, 1.7) for i in range(6)])[0], 1.0)   # one kind
        mixed = m + [(n + " b", s / 100.0) for n, s in self.LIFE.items()]
        self.assertEqual(scale.set_scale(mixed)[0], 1.0)                       # no agreement

    def test_import_flags_the_oversized_set_only(self):
        files = dict(self._files("Big Cabin", self.BIG), **self._files("Real Cabin", self.LIFE))
        files["data/V/Big Cabin/Fork/Morphs/Fork.dsf"] = prop_dsf("Fork", 17)   # not a piece
        files["Environments/Cabins/Big Cabin.duf"] = duf("scene")
        r = ia.import_bundle(make_zip(self.src / "cabins.zip", files), self.lib)
        scale = r.product["scale"]
        self.assertEqual([(s["path"], s["factor"]) for s in scale], [("data/V/Big Cabin", 0.1)])
        self.assertEqual(sum("not modelled at life size" in w for w in r.product["warnings"]), 1)
        p = ia.scan_library(self.lib)["products"][0]
        self.assertEqual(p["scale"], scale)                                     # kept by a rescan
        r2 = ia.import_bundle(make_zip(self.src / "real.zip", self._files("Real Cabin 2", self.LIFE)), self.lib)
        self.assertNotIn("scale", r2.product)


OBJ = b"""mtllib idol.mtl
o idol
v -1 -0.5 0
v 1 -0.5 0
v 1 1.5 0.2
v -1 1.5 0.2
vt 0 0
vt 1 0
vt 1 1
vt 0 1
usemtl Skin
f 1/1 2/2 3/3
usemtl Trim
f 1/1 3/3 4/4
"""
MTL = b"""newmtl Skin
Kd 0.5 0.4 0.3
map_Kd -s 1 1 1 idol colour.png
norm C:\\exports\\idol_normal.png
newmtl Trim
Kd 0.1 0.2 0.3
d 0.5
Pr 0.7
"""


class ModelTests(Base):
    """Loose .obj models (with .mtl and textures) become DSON props."""
    FILES = {"Meshy_AI_Stone_Idol_0906203232_texture_obj/Meshy_AI_Stone_Idol_0906203232_texture.obj": OBJ,
             "Meshy_AI_Stone_Idol_0906203232_texture_obj/idol.mtl": MTL,
             "Meshy_AI_Stone_Idol_0906203232_texture_obj/idol colour.png": PNG,
             "Meshy_AI_Stone_Idol_0906203232_texture_obj/idol_normal.png": PNG + b"n",
             "Meshy_AI_Stone_Idol_0906203232_texture_obj/idol colour_roughness.png": PNG + b"r"}
    BASE = "data/Meshy/Stone Idol/Stone Idol/"

    def test_obj_bundle_becomes_a_prop(self):
        r = ia.import_bundle(make_zip(self.src / "idol.zip", self.FILES), self.lib)
        p = r.product
        self.assertEqual(sorted(p["files"], key=str.lower), sorted([
            self.BASE + "Stone Idol.dsf", self.BASE + "UV Sets/Meshy/Base/default.dsf",
            "Props/Meshy/Stone Idol/Stone Idol.duf",
            "Runtime/Textures/Meshy/Stone Idol/idol colour.png",
            "Runtime/Textures/Meshy/Stone Idol/idol colour_roughness.png",
            "Runtime/Textures/Meshy/Stone Idol/idol_normal.png"], key=str.lower))
        self.assertEqual(p["formats"], ["dson"])
        self.assertEqual([(l["path"], l["type"]) for l in p["loadable"]],
                         [("Props/Meshy/Stone Idol/Stone Idol.duf", "prop")])
        self.assertFalse(any("Poser-only" in w or "Unsorted" in w for w in p["warnings"]))
        m = r.models[0]
        self.assertEqual((m["label"], m["vertices"], m["polygons"], m["size_cm"], m["textures"]),
                         ("Stone Idol", 4, 2, [200.0, 200.0, 20.0], 3))

        fig = dson.load_json(self.lib / (self.BASE + "Stone Idol.dsf"))          # gzip-compressed
        geo = fig["geometry_library"][0]
        # metres -> centimetres, lowest point on the floor, centred over the origin
        self.assertEqual(geo["vertices"]["values"],
                         [[-100.0, 0.0, -10.0], [100.0, 0.0, -10.0], [100.0, 200.0, 10.0], [-100.0, 200.0, 10.0]])
        self.assertEqual(geo["polygon_material_groups"]["values"], ["Skin", "Trim"])
        self.assertEqual(geo["polylist"]["values"], [[0, 0, 0, 1, 2], [0, 1, 0, 2, 3]])
        self.assertEqual(fig["node_library"][0]["label"], "Stone Idol")
        uv = dson.load_json(self.lib / (self.BASE + "UV Sets/Meshy/Base/default.dsf"))["uv_set_library"][0]
        self.assertEqual(uv["uvs"]["values"], [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])

        mats = dson.load_json(self.lib / "Props/Meshy/Stone Idol/Stone Idol.duf")["scene"]["materials"]
        skin, trim = mats
        tex = "/Runtime/Textures/Meshy/Stone%20Idol/"
        self.assertEqual(skin["diffuse"]["channel"]["image_file"], tex + "idol%20colour.png")
        self.assertEqual(skin["diffuse"]["channel"]["current_value"], [1.0, 1.0, 1.0])
        extra = {c["channel"]["id"]: c["channel"] for c in skin["extra"][0]["channels"]}
        self.assertEqual(extra["Normal Map"]["image_file"], tex + "idol_normal.png")       # found by name
        self.assertEqual(extra["Glossy Roughness"]["image_file"], tex + "idol%20colour_roughness.png")
        self.assertEqual(trim["diffuse"]["channel"]["current_value"], [0.1, 0.2, 0.3])
        self.assertEqual(trim["transparency"]["channel"]["current_value"], 0.5)
        self.assertEqual({c["channel"]["id"]: c["channel"]["current_value"] for c in trim["extra"][0]["channels"]},
                         {"Cutout Opacity": 0.5, "Glossy Roughness": 0.7})

    def test_scale_option_and_opt_out(self):
        z = make_zip(self.src / "idol.zip", self.FILES)
        r = ia.import_bundle(z, self.lib, dry_run=True, staging_dir=self.tmp / "stage", model_scale=2.54)
        self.assertEqual(r.models[0]["size_cm"], [5.08, 5.08, 0.51])
        r = ia.import_bundle(z, self.lib, convert_models=False)
        self.assertEqual(r.models, [])
        self.assertTrue(all(f.startswith("Unsorted/") for f in r.product["files"]))

    def test_obj_without_polygons_and_poser_geometry_are_left_alone(self):
        r = ia.import_bundle(make_zip(self.src / "empty.zip", {"thing/thing.obj": b"v 0 0 0\n"}), self.lib)
        self.assertEqual(r.product["files"], ["Unsorted/empty/thing.obj"])
        self.assertTrue(any("model not converted" in w for w in r.warnings))
        r = ia.import_bundle(make_zip(self.src / "poser.zip", {
            "Runtime/Geometries/V/hat.obj": OBJ, "Runtime/Libraries/Props/V/hat.pp2": b"{}"}), self.lib)
        self.assertEqual(r.models, [])
        self.assertIn("Runtime/Geometries/V/hat.obj", r.product["files"])

    def test_names(self):
        from layfigure_import import models
        self.assertEqual(models.naming("Meshy_AI_Stone_Idol_0906203232_texture"), ("Meshy", "Stone Idol"))
        self.assertEqual(models.naming("old_chair_texture_obj"), ("Models", "old chair"))
        self.assertEqual(models.naming("Lamp"), ("Models", "Lamp"))


class CliTests(Base):
    def run_cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main([str(a) for a in argv])
        return code, buf.getvalue()

    def test_import_json_dry_run_scan_doctor(self):
        z = make_zip(self.src / "hero.zip", DIM_FILES)
        exe = self.src / "setup.exe"
        exe.write_bytes(b"MZ" + b"\0" * 64)
        code, out = self.run_cli(z, "--library", self.lib, "--dry-run", "--staging-dir",
                                 self.tmp / "st")
        self.assertEqual(code, 0)
        self.assertIn("DRY-RUN", out)
        self.assertIn("People/Genesis 9/Characters/Hero.duf", out)
        self.assertFalse(self.lib.exists())

        code, out = self.run_cli(exe, z, "--library", self.lib, "--json")
        self.assertEqual(code, 1)                      # one source failed ...
        data = json.loads(out)
        self.assertEqual([d["status"] for d in data], ["unsupported", "imported"])  # ... batch went on
        self.assertEqual(data[1]["product"]["name"], "Hero for Genesis 9")
        self.assertEqual(data[1]["counts"]["copy"], 7)

        code, out = self.run_cli("import", z, "--library", self.lib)
        self.assertEqual(code, 0)
        self.assertIn("identical 7", out)

        manifest_out = self.tmp / "m.json"
        before = tree(self.lib)
        code, out = self.run_cli("scan", "--library", self.lib, "--manifest-out", manifest_out)
        self.assertEqual(code, 0)
        self.assertEqual(tree(self.lib), before)
        self.assertEqual(len(json.loads(manifest_out.read_text())["products"]), 1)

        code, out = self.run_cli("doctor", "--library", self.lib)
        self.assertEqual(code, 0)
        self.assertIn("no case collisions", out)
        write_tree(self.lib, {"people/x.duf": duf()})
        code, out = self.run_cli("doctor", "--library", self.lib, "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["collisions"][0]["names"], ["People", "people"])
        self.assertTrue((self.lib / "people" / "x.duf").exists())   # report only
        code, out = self.run_cli("doctor", self.lib, "--fix")
        self.assertEqual(code, 0)
        self.assertTrue((self.lib / "People" / "x.duf").exists())
        self.assertFalse((self.lib / "people").exists())

    def test_module_entry_point(self):
        z = make_zip(self.src / "hero.zip", DIM_FILES)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
                   PYTHONPATH=str(Path(__file__).resolve().parent.parent))
        proc = subprocess.run([sys.executable, "-m", "layfigure_import", str(z), "--library",
                               str(self.lib)], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, cwd=str(self.tmp))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("[OK]", proc.stdout)
        self.assertEqual(len(self.manifest()["products"]), 1)
        proc = subprocess.run([sys.executable, "-m", "layfigure_import"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              cwd=str(self.tmp))
        self.assertEqual(proc.returncode, 2)


class ArchiveTests(Base):
    def test_moves_imported_files_and_scans_skip_them(self):
        from layfigure_import import archive
        z = make_zip(self.src / "hero.zip", DIM_FILES)
        reports = ia.import_many([z], self.lib)
        self.assertEqual(archive.archivable(reports), [str(z)])
        recs = archive.archive_sources(archive.archivable(reports), self.lib)
        self.assertEqual([r["status"] for r in recs], ["archived"])
        self.assertFalse(z.exists())
        self.assertTrue((self.lib / "archive" / "hero.zip").is_file())
        manifest = ia.scan_library(self.lib)
        files = [f for p in manifest["products"] for f in p["files"]]
        self.assertFalse([f for f in files if f.lower().startswith("archive/")], files)

    def test_identical_is_removed_and_different_gets_a_new_name(self):
        from layfigure_import import archive
        (self.lib / "Archive").mkdir(parents=True)             # an existing spelling is kept
        (self.lib / "Archive" / "a.zip").write_bytes(b"one")
        same = self.src / "a.zip"
        same.write_bytes(b"one")
        self.assertEqual(archive.archive_source(same, self.lib)[0]["status"], "duplicate")
        self.assertFalse(same.exists())
        other = self.src / "a.zip"
        other.write_bytes(b"two")
        rec = archive.archive_source(other, self.lib)[0]
        self.assertEqual(rec["status"], "archived")
        self.assertEqual(Path(rec["archived"]), self.lib / "Archive" / "a (2).zip")
        self.assertFalse((self.lib / "archive").exists())

    def test_split_rar_moves_as_a_set_and_folders_stay(self):
        from layfigure_import import archive
        for n in (1, 2, 3):
            (self.src / f"big.part{n}.rar").write_bytes(b"x%d" % n)
        (self.src / "other.part1.rar").write_bytes(b"y")
        (self.lib / "archive").mkdir(parents=True)
        (self.lib / "archive" / "big.part2.rar").write_bytes(b"clash")
        recs = archive.archive_source(self.src / "big.part1.rar", self.lib)
        self.assertEqual(sorted(os.path.basename(r["archived"]) for r in recs),
                         ["big (2).part1.rar", "big (2).part2.rar", "big (2).part3.rar"])
        self.assertTrue((self.src / "other.part1.rar").exists())
        folder = self.src / "unpacked"
        folder.mkdir()
        self.assertEqual(archive.archive_source(folder, self.lib)[0]["status"], "skipped")
        self.assertTrue(folder.is_dir())

    def test_cli_flags(self):
        z = make_zip(self.src / "hero.zip", DIM_FILES)
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli.main([str(z), "--library", str(self.lib), "--no-archive", "--no-refit", "--no-characters"])
        self.assertTrue(z.exists())
        with redirect_stdout(buf):                             # not a terminal: never asks, never moves
            cli.main([str(z), "--library", str(self.lib), "--no-refit", "--no-characters"])
        self.assertTrue(z.exists())
        with redirect_stdout(buf):
            cli.main([str(z), "--library", str(self.lib), "--archive", "--no-refit", "--no-characters"])
        self.assertFalse(z.exists())
        self.assertTrue((self.lib / "archive" / "hero.zip").is_file())


class ConvertAfterImportTests(Base):
    def test_only_imported_older_presets_are_offered(self):
        from layfigure_import.convert import launcher
        files = ["People/Genesis 8 Female/Clothing/X/Shirt.duf", "People/Genesis 9/Characters/Hero.duf",
                 "People/Genesis 8 Female/Clothing/X/Shirt.duf.png", "data/Daz 3D/x.dsf",
                 "Props/Chair.duf"]
        self.assertEqual(launcher.convertible(files), ["/People/Genesis 8 Female/Clothing/X/Shirt.duf"])

    def test_nothing_convertible_does_not_start_blender(self):
        z = make_zip(self.src / "hero.zip", DIM_FILES)          # Genesis 9 only
        buf = io.StringIO()
        with mock.patch("layfigure_import.convert.launcher._run") as run, redirect_stdout(buf):
            cli.main([str(z), "--library", str(self.lib), "--no-archive"])
        run.assert_not_called()
        self.assertIn("nothing in the imported bundle(s)", buf.getvalue())

    def test_imported_files_are_passed_on(self):
        files = dict(DIM_FILES)
        files["Content/People/Genesis 8 Female/Clothing/X/Shirt.duf"] = duf(
            "wearable", "/People/Genesis 8 Female/Clothing/X/Shirt.duf")
        z = make_zip(self.src / "shirt.zip", files)
        seen = []

        def fake_run(script, tag, what, job, **kw):
            seen.append((script, job.get("within")))
            return {"converted": [], "skipped": [], "failed": [], "files": {}}
        with mock.patch("layfigure_import.convert.launcher._run", side_effect=fake_run), \
                redirect_stdout(io.StringIO()):
            cli.main([str(z), "--library", str(self.lib), "--no-archive"])
        self.assertEqual(seen, [("run_g9fit.py", ["/People/Genesis 8 Female/Clothing/X/Shirt.duf"]),
                                ("run_characters.py", ["/People/Genesis 8 Female/Clothing/X/Shirt.duf"])])


if __name__ == "__main__":
    unittest.main()
