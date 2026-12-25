# Layfigure Import

Unpacks DAZ Studio / Poser content bundles (`.zip`, `.rar`, `.7z`, nested
archives, or already-unpacked folders) and merges them into a normalised
**Layfigure library**: a plain unpacked DAZ content directory plus a manifest,
`layfigure_library.json`. The [Layfigure](https://github.com/Parareal-Systems/Layfigure) add-on reads that library.

Python 3.9+ (developed on 3.14), standard library only, no `bpy`. The one optional dependency
(for the `humanoid` command's head morph) is in `requirements.txt`.
`.rar` and `.7z` need an external tool: `7z` (preferred), `unrar` or `bsdtar`.

## What it does

1. **Extracts** into a staging directory, never straight into the library.
   Zip via the stdlib (backslash separators, cp437 and unflagged UTF-8 names
   handled); rar/7z via `7z`, falling back to `unrar` / `bsdtar`. Archives
   inside archives are unpacked up to `--max-depth` (default 3).
   Entries with `..`, absolute paths or drive letters are skipped, symlinks
   are never created or followed, password-protected archives are rejected,
   and size/entry-count limits apply (`Limits`).
2. **Finds the content root(s)**. A root is a folder whose children
   (case-insensitive) include known content folders (`data`, `Runtime`,
   `People`, `Props`, `Environments`, ...). Wrappers such as `Content/`,
   `My Library/`, `My DAZ 3D Library/`, a product-named folder, several levels
   of nesting and several roots per bundle are all handled.
   - Headless Poser bundles starting at `Libraries/`, `Textures/` or
     `Geometries/` are wrapped under `Runtime/`.
   - A loose `.obj` model with its `.mtl` and textures (an export from a modelling
     tool or a generator such as Meshy) is converted to a DSON prop; see "Loose
     3D models".
   - Loose `.duf` files with no structure go to `Unsorted/<product>/`, unless
     every file's `asset_info.id` agrees on a library folder
     (e.g. `/People/Genesis 9/Poses/...`), in which case they go there.
   - Promo images and readmes outside content folders go to
     `Documentation/<product>/`.
   - `__MACOSX`, `.DS_Store`, `Thumbs.db`, `desktop.ini`, `._*` are dropped.
     DAZ Install Manager's `Manifest.dsx` / `Supplement.dsx` are read (product
     name) but not copied.
3. **Merges** into the library case-insensitively: if `data/Daz 3D` exists and
   the bundle has `data/DAZ 3D`, files land in the existing spelling. Names are
   made NTFS-safe (`< > : " | ? *`, control characters, trailing dots/spaces,
   reserved names such as `NUL`) with a warning per rename.
4. **Never silently clobbers**: identical file -> skipped; different file ->
   existing one kept and a warning recorded, or replaced with `--overwrite`.
5. **Records the product** in `layfigure_library.json` (written atomically).

## The Layfigure library contract

A library root is a plain unpacked DAZ content directory:

- `data/...` - DSON assets (figures, morphs, UV sets).
- `People/`, `Props/`, `Environments/`, `Animals/`, `Vehicles/`, `Scenes/`,
  `Light Presets/`, `Shader Presets/`, `Scripts/`, `Documentation/`,
  `ReadMe's/`, ... - user-facing `.duf` presets and `.png` thumbnails.
- `Runtime/` - `Runtime/Textures/...`, plus Poser's `Runtime/Libraries` and
  `Runtime/Geometries`.
- `Unsorted/<product>/` - content whose proper place could not be determined.
- DSON files (`.duf`, `.dsf`) are JSON, plain or gzip-compressed regardless of
  extension, sometimes with a UTF-8 BOM. Layfigure Import copies them
  byte-for-byte; it never recompresses or rewrites them.
- No two siblings differ only by case. Layfigure Import never creates such a
  pair; `doctor` finds pre-existing ones.
- Folders whose name starts with `.` at the library root (`.layfigure_import-staging`,
  DAZ's `.daz_library`) are not content and are ignored by `scan` and `doctor`.

`layfigure_library.json` at the root:

```json
{
 "format": "layfigure-library",
 "version": 1,
 "products": [
  {
   "id": "hero-for-genesis-9",
   "name": "Hero for Genesis 9",
   "source": "IM00012345-01_HeroforGenesis9.zip",
   "sha256": "9f2c...",
   "installed": "2026-11-18T00:10:00+00:00",
   "group": "IM00012345",
   "files": ["data/Daz 3D/Genesis 9/Base/Morphs/...", "People/Genesis 9/Characters/Hero.duf"],
   "formats": ["dson"],
   "figures": ["Genesis 9"],
   "loadable": [
    {"path": "People/Genesis 9/Characters/Hero.duf", "type": "character",
     "name": "Hero", "thumbnail": "People/Genesis 9/Characters/Hero.png"}
   ],
   "warnings": [],
   "genesis9": {
    "People/Genesis 8 Female/Clothing/Set/Top.duf": [
     "data/Vendor/Set/Top/Genesis 9/Top_G9.dsf", "People/Genesis 9/Clothing/Set/Top.duf"]
   },
   "scale": [{"path": "data/Vendor/Big Cabin", "factor": 0.1, "why": "13 of 13 pieces ..."}]
  }
 ]
}
```

`genesis9` and `scale` are present only when they have something to say.

| field | meaning |
|---|---|
| `id` | Stable slug of the product name. If a *different* archive yields the same slug, the first 8 hex digits of its sha256 are appended. Re-importing the same archive always reuses its id. |
| `name` | `ProductName` from `Supplement.dsx` when the bundle has exactly one; otherwise the archive/folder name without extension. |
| `source` | Original archive (or folder) file name. `null` for products created by `scan`. |
| `sha256` | SHA-256 of the source archive. For a folder: a hash over the sorted relative paths and file contents. `null` for products created by `scan`. |
| `installed` | ISO-8601 UTC timestamp of the last import. |
| `group` | **Addition to the base contract.** The DAZ Install Manager SKU prefix (`IM00086958`) when the archive, or the single archive nested in it, is named `IM<8 digits>-<part>_...`; otherwise `null`. Readers may ignore it. |
| `files` | Library-relative POSIX paths, in the spelling that exists on disk. Includes files that were already present (identical, or kept after a conflict). |
| `formats` | `"dson"` if any `.duf/.dsf/.dse`; `"poser"` if any Poser file; `["other"]` only when the product has neither (textures/documentation only). |
| `figures` | Figure families, from `People/<figure>/...` and `data/<vendor>/<figure>/...` (`Genesis`, `Genesis 2 Female`, `Genesis 9`, `Victoria 4`, ...). `data/DAZ 3D/Genesis 8/Female/...` is reported as `Genesis 8 Female`. Sorted by name; when the product's content has been converted, the figures it was made for stay in front and `Genesis 9` follows, so `figures[0]` is what the product was made for. |
| `loadable` | Every `.duf` outside `data/`: `path`, `type` (`asset_info.type` read from the file - `character`, `preset_shape`, `wearable`, `scene`, ...; `null` if unreadable or empty), `name` (file name without extension), `thumbnail` (`<file>.duf.png`, `<file>.png` or `<file>.jpg` if present, else `null`). |
| `warnings` | Human-readable strings (conflicts, renames, skipped entries, Poser-only notice, sets not at life size). Capped at 200 entries. Warnings about the library itself (entries that differ only by case) are not stored here: an import reports them once per run (`library_warnings` on the report), and `doctor` lists them. |
| `genesis9` | **Addition to the base contract.** What a conversion (`refit`, `characters`, `poser`) made from this product: library-relative source file -> the files written for it (figure, preset, thumbnails, morph, baked maps). Those files are also in `files` and `loadable`. Kept by `scan` and by re-importing the archive, minus files that have vanished. |
| `scale` | **Addition to the base contract.** Sets of the product that are not modelled at life size: `path` (the set's `data/<vendor>/<product>` folder), `factor` (scale the set by this about the origin to bring it to life size; `0.1` for a set ten times too big) and `why`. See "Scale check". |

Multi-part DAZ Install Manager packages (e.g. `IM00086958-01/-02/-03`,
"Genesis 9 Starter Essentials (1 of 3)" ...) are **one product per archive**:
each archive has its own sha256, can be installed on its own, and is tracked
separately. The parts share the same `group` value.

Idempotency: importing the same archive again (same sha256) updates its
product entry in place and copies nothing.

## In Blender

Layfigure Import is also a Blender extension (Blender 4.2 or later). Everything runs from inside Blender:
the Genesis 9 conversions start a background copy of the same Blender, and Layfigure's DSON reader
comes from the installed Layfigure extension. Nothing has to be on PATH, and no sibling folder is needed.

    ./build.sh              # dist/layfigure_import-<version>.zip, then a test Blender with it and Layfigure
    ./build.sh --no-launch  # build and validate only

The repository's Releases have the zip ready-built. To publish a new one, raise `version` in
`layfigure_import/blender_manifest.toml` and `__version__` in `layfigure_import/__init__.py`: the pipeline releases it when that reaches `main`.

Install it with Preferences > Get Extensions > Install from Disk, next to Layfigure. Then:

- **File > Import > DAZ / Poser Bundle**, or drop a `.zip` / `.rar` / `.7z` on the 3D view, imports
  bundles. Refit and character conversion follow for what was imported, as with the command
  line. A dialog then offers to archive the imported files into `<library>/archive/`.
- The **Layfigure Import** tab in the 3D view sidebar has the Genesis 9 conversions (refit, characters,
  Poser items, generated humanoids), Rescan Library and Check Library. Jobs run in the background
  with progress and a Cancel button, and each report goes in the text "Layfigure Import Report".
- **Preferences**: the library to write into (default: Layfigure's first library), extra
  libraries to read from (default: the rest of Layfigure's), and the optional MediaPipe Python
  and face model for the humanoid head morph.

What still comes from outside Blender: `.rar` and `.7z` need 7-Zip, unrar or bsdtar (`.zip` does
not). The humanoid head morph needs MediaPipe, which cannot be installed into Blender's Python
(see `requirements.txt`); without it that step is skipped.

## Usage

```sh
# import (the "import" word is optional)
python -m layfigure_import Product.zip Bundle.rar ./unpacked_folder --library /path/to/LayfigureLibrary
python -m layfigure_import *.zip --library /path/to/LayfigureLibrary --dry-run     # plan only
python -m layfigure_import Product.zip --library /path/to/LayfigureLibrary --overwrite
python -m layfigure_import Product.zip --library /path/to/LayfigureLibrary --json  # machine-readable

# rebuild layfigure_library.json for an existing unpacked library (imports nothing)
python -m layfigure_import scan --library /path/to/library
python -m layfigure_import scan --library /path/to/library --manifest-out /elsewhere/manifest.json

# report sibling folders/files that differ only by case; --fix merges them
python -m layfigure_import doctor --library /path/to/library
python -m layfigure_import doctor --library /path/to/library --fix
```

Import options: `--dry-run`, `--overwrite`, `--json`, `--staging-dir DIR`,
`--max-depth N`, `-v` (list every file), `--no-refit`, `--no-characters`,
`--no-models`, `--model-scale CM`, `--base-library DIR`, `--archive` / `--no-archive`.

After an import, Layfigure Import asks whether to archive the imported bundle files, if it is
run in a terminal. Archiving moves them into `<library>/archive/`; scans skip that folder.
A split RAR (`x.part1.rar`, `x.part2.rar`, ...) moves as a set. A file the archive already
holds byte for byte is removed, and a different file of the same name is stored as
`name (2).zip`. Imported folders are left where they are. `--archive` / `--no-archive`
answer without asking, and with `--json` or without a terminal nothing is moved unless
`--archive` is given. Exit status: 0 all sources fine,
1 at least one source failed (the rest of the batch is still processed) or
`doctor` found collisions, 2 usage/fatal error.

A source literally named `scan`, `doctor`, `import`, `refit`, `characters` or
`poser` must be written as `./scan` etc.

**Loose 3D models.** A bundle that is just a Wavefront `.obj` with its `.mtl`
and texture images, in no library structure, is not DAZ or Poser content and
used to land in `Unsorted/` where nothing could load it. `import` now writes it
as a prop (stdlib only, no Blender):

- `data/<vendor>/<name>/<name>/<name>.dsf` - geometry and node; surfaces from
  `usemtl`, polygon groups from `g`
- `data/<vendor>/<name>/<name>/UV Sets/<vendor>/Base/default.dsf` - the UVs
- `Props/<vendor>/<name>/<name>.duf` - the prop preset, one material per surface:
  colour and colour map, opacity, bump, normal, roughness, metallic and emission
  from the `.mtl` (`Kd`, `d`, `map_Kd`, `map_d`, `map_Bump`, `norm`, `Pr`, `Pm`,
  `map_Pr`, `map_Pm`, `Ke`, `map_Ke`), plus maps lying beside the colour map as
  `<texture>_normal`, `_roughness`, `_metallic`, `_emissive`
- `Runtime/Textures/<vendor>/<name>/` - the textures

`Meshy_AI_Stone_Idol_0906203232_texture.obj` becomes vendor `Meshy`, name
`Stone Idol`; any other file goes under vendor `Models` with its own name. The
two geometry files are gzip-compressed (a generated model of 3 million triangles
is a 324 MB `.obj` and 51 MB of DSON, written in about half a minute using some
3 GB of memory). The `.obj` and `.mtl` themselves are not copied into the library.

An `.obj` has no unit: `--model-scale` gives the centimetres per file unit
(default 100, metres). Y is taken as up. The model is lifted so its lowest point
is on the floor and centred over the origin. `--no-models` keeps the old
behaviour. `.obj` files inside `Runtime/Geometries` belong to Poser content and
are not touched. Not handled: `.fbx` / `.glb` / `.stl` exports, vertex colours,
several objects as separate props (one `.obj` is one prop), and a thumbnail.

**Scale check.** Some sets are modelled at another scale than life size (a unit
mix-up: a fork 1.7 m long, a cabin a person could not sit in). On import the
size of each piece is read from its `.dsf`, and pieces whose real size is known
from their name (cutlery, cups, bottles, plates, chairs, beds, tables, luggage,
screens, books) vote. A set - the content of one `data/<vendor>/<product>/`
folder - is flagged when at least 4 such pieces of 2 kinds are life size only at
one other power of ten and 80 % of all such pieces agree. Nothing is rescaled:
the product gets a `scale` entry and a warning, for the reader to act on.

**Staging.** By default archives are unpacked into
`<library>/.layfigure_import-staging/` (same filesystem, so files are *moved*
into place, and a RAM-backed `/tmp` is not filled); it is removed afterwards.
With `--dry-run` the default is the system temp dir so that nothing is written
to the library; give `--staging-dir` if your temp dir is too small. Folder
sources are read in place and copied, never moved or modified.

**scan** keeps products recorded by earlier imports (dropping files that have
vanished), turns each DAZ Install Manager metadata file in
`Runtime/Support/*.dsx` into a product, and puts everything else into one
`pre-existing` product. With `--manifest-out` nothing is written into the
library.

**doctor** is read-only without `--fix`. With `--fix`, colliding folders are
merged into the spelling holding the most files; identical duplicate files are
removed; files that differ are left in place and reported as unresolved. Run
`scan` afterwards to refresh the manifest paths.

## API

```python
from layfigure_import import import_bundle, import_many, scan_library, find_case_collisions

report = import_bundle("Product.zip", "/path/to/LayfigureLibrary",
                       overwrite=False, dry_run=False)
report.status      # "imported" or "dry-run"
report.product     # the manifest entry (dict)
report.counts      # {"copy": n, "identical": n, "conflict": n, "overwrite": n, "skip": n, "failed": n}
report.actions     # [Action(op, path, detail), ...]
report.warnings

reports = import_many([...], library)   # never raises per source; check report.status / .error
```

`register_converted(library, {source: [files written]})` lists converted files with
the product their source belongs to (the conversions' reports carry that mapping
as `"files"`); it returns the product ids changed and the files whose source no
product lists.

`import_bundle` raises `UnsupportedFormatError` (`.exe`, unknown file types),
`NoExtractorError`, `ExtractionError` (corrupt, encrypted, too large),
`NoContentError` or `ManifestError`, all subclasses of `LayfigureImportError`.
Other helpers: `fix_case_collisions`, `load_manifest`, `write_manifest`,
`load_json` / `read_asset_info` (gzip-or-plain DSON reader), `Limits`.

## Limitations

- **Poser content is not converted on import.** Poser files (`.cr2 .pz2 .pz3
  .pp2 .hr2 .fc2 .hd2 .lt2 .cm2 .mc6 .obj .pmd` and compressed variants such as
  `.crz`) are copied into `Runtime/` unchanged. Layfigure reads DSON only,
  so it cannot load them; a Poser-only product gets a warning saying so.
  Generation-4 clothing and props can be converted afterwards with the `poser`
  command (see below).
- **Windows `.exe` installers** (including self-extracting archives) and
  unknown formats are reported as unsupported; `.tar`/`.gz` are not handled.
- **Password-protected and multi-volume archives** are not supported.
- **Nested archives** are unpacked as separate trees, each analysed on its own;
  an archive sitting *inside* a content folder is not merged at that position.
- **rar/7z with Windows-illegal file names**: for zips, names are sanitised
  during extraction. rar/7z are unpacked by an external tool, which may fail on
  such names if the staging directory is on NTFS mounted with `windows_names`;
  point `--staging-dir` at a permissive filesystem in that case.
- **Content root detection is heuristic.** A folder is only recognised as a
  root by the names of its children. Bundles that start inside a content
  folder (e.g. at `Characters/`) end up in `Unsorted/<product>/` unless
  `asset_info.id` identifies the right place.
- **Folders named `Libraries`, `Geometries` or `Textures`** found beside
  content folders without a `Runtime/` parent are placed under `Runtime/`.
- **No uninstall**, no dependency resolution, no DAZ CMS/metadata database
  import, no validation that the files a `.duf` references are present.
- **Conflicts are per file**: a product whose file was kept back by a conflict
  is recorded with a warning and may be internally inconsistent until you
  re-import with `--overwrite`.
- **Case folding** uses Python's `str.lower()`, which matches NTFS for
  practical DAZ content but not for every Unicode edge case.
- A dry-run still unpacks the archives (into the staging dir) to analyse them.

## Tests

```sh
LAYFIGURE_IMPORT_TEST_TMP=/some/scratch/dir python3 -B -m unittest discover -s tests -v
```

Fixtures are synthetic and built at test time. The `.7z` test needs the `7z`
binary. The `.rar` test uses a hand-written store-only RAR4 file because no
`rar` creator is assumed.

## Tools

Scripts for checking the conversions on real content (usage in each file's docstring; the
Blender ones run as `blender -b --factory-startup --python tools/<script> -- ...`):

- `tools/survey_library.py` (plain Python) - what a library's older wearables and characters
  hold: presets that set dials, the kinds of modifiers they carry, dials that drive hidden
  morphs, files with several figures, character presets per figure. For finding test cases.
- `tools/check_refit.py` (Blender) - a source preset next to what `refit` made of it: every
  modifier kept or gone, the new figures' modifiers, references that do not resolve, and the
  preset's dials applied to both (`--guides`: strand-based hair's guides drawn on Genesis 9).
- `tools/preview_humanoid.py` (Blender) - renders what `humanoid` wrote, rest and bent
  (`--pieces`: a flat colour per piece; `--close`: the shoulders close).
- `tools/humanoid_dev.py` (Blender) - runs `humanoid` keeping the slow fit-and-bind stage in a
  cache, so later runs redo only the stages after it.

## Generated humanoids to Genesis 9 (`humanoid`)

A character from a 3D generator (Meshy and the like) is one fused, textured mesh: body, clothes
and hair in a single surface, no skeleton, no parts. This command takes it apart into Genesis 9
content:

```
python -m layfigure_import humanoid Model.glb [More.obj ...] --library <root>
                                  [--base-library <other root>]... [--out DIR] [--name NAME]
                                  [--faces N] [--no-head-morph] [--overwrite]
                                  [--blender PATH] [--layfigure PATH] [-v] [--json]
```

What gets written, for a model named `Courier`:

- `People/Genesis 9/Characters/<vendor>/Courier.duf` - Genesis 9 with the two morphs below dialled
  in, its skin in the model's skin tone, the model's face painted on its head, and Genesis 9's own
  eyes, mouth, lashes and tear. Load this first, then the pieces.
- `People/Genesis 9/Clothing/<vendor>/Courier/Courier Top.duf`, `... Bottom.duf`, `... Shoes.duf` -
  the clothing, rigged to the Genesis 9 skeleton. Garments that nothing on the surface separates
  stay together (a coat down to the shins and the trousers under it); a model whose clothing does
  not come apart at all gives one `Courier Outfit.duf`.
- `People/Genesis 9/Hair/<vendor>/Courier/Courier Hair.duf` - what is on the head and is not skin
- `data/Daz 3D/Genesis 9/Base/Morphs/Converted/Converted_Head_<vendor>_Courier.dsf` - a head morph
  (group `/Head/Converted`) that gives Genesis 9 the model's face
- `.../Converted_Body_<vendor>_Courier.dsf` - a body morph (group `/Full Body/Converted`): the
  model's build under its clothes, where it is slighter than Genesis 9's
- the pieces' figures, UV sets and own morphs under `data/<vendor>/Courier/`; the colour map and
  the painted head map (`Courier Face.png`) under `Runtime/Textures/<vendor>/Courier/`

**The pieces fit Genesis 9 with or without the morphs.** As written they clear Genesis 9's base
body, which is broader than most generated characters, so they sit fuller than on the model. Each
piece also has a morph of its own under the body morph's id (the hair under the head morph's):
with the morph dialled on the figure, the piece takes the shape the model wears it in instead of
following the figure's surface. Layfigure does this for a fitted item's morph with the id of
the figure's; DAZ Studio's auto-follow links morphs of the same name too, which was not tried.

How it works (`layfigure_import/convert/humanoid_g9.py`): the Genesis 9 body is **posed inside the
model** joint by joint; a lighter copy of the model (seams welded, 200,000 polygons by default, UVs
kept) **takes Genesis 9's skin weights** where it clearly is that part of the body, and the rest is
filled in along the model's own surface; what a hand rests on is **cut loose from the arm**; the
fitted pose is **undone**, which leaves the model in Genesis 9's rest pose; the model is **split**
by the skin colour read from the face (head, hands, clothing) and the clothing into garments where
a crevice or a change of colour separates them; for the **head** the same facial points are found
on both heads, which straightens the model's head and carries Genesis 9's face onto it; and then
the head is **sorted by its shape**: what lies on Genesis 9's head is skin, painted onto Genesis 9's
head map, and what stands off it is hair or headwear.

The head morph and the painted face need MediaPipe, which cannot live in Blender's Python: see
`requirements.txt` for the two set-up commands. Without it the clothing, hair and body morph are
still written and the report says the head morph was skipped.

What works and what does not:

- **Give it one character per model, in a T-pose.** With the arms away from the body nothing is
  fused to anything else, and the result is clean (1.5 minutes). In an A-pose the hands hang
  against the clothes and the generator fuses them. They are cut apart, so nothing is dragged
  along by a hand any more, but the cut is rough: holes and ragged edges in a cloak where the
  hand was, torn loose sleeves, bare patches on the forearms; and it takes two more passes of
  the slowest step (5 minutes a model). Sheets of several posed figures are not handled.
- **Bulky armour hides the body** the fit looks for; slim clothing fits well.
- **On the head, shape decides, not colour alone.** Once Genesis 9 has the model's face, what lies on
  its head is skin (dropped, and painted onto Genesis 9) and what stands off it is hair or headwear:
  hoods, goggles and hats come out whole, as the hair piece. What of a hood or collar joins the
  clothing at the neck goes with the clothing, so a hood is split at the neck between the hair piece
  and the top, and a high collar whose top touches the hair has that top in the hair piece. Hair
  lying against the face edge, and beards, come out ragged where they meet the painted skin.
- **The hands are told from the clothing by colour.** Tan bracers can get holes. A model with no
  colour map keeps its hands in the clothing and gets no hair piece.
- A garment is a patch of the one surface: there is nothing under a jacket's hem or inside a shoe.
- The head morph moves the face by about a centimetre at most. It carries proportions and
  features; the painted face carries the likeness. Painted eyes are not carried (Genesis 9's own
  eyes sit there), and the paint keeps the lighting the generator painted in. Genesis 9's forehead
  can be wider than the model's at the temples and show at the hairline's corners. Genesis 9's
  neck is not shaped to the model's (often thicker): a collar can stand off it.
- Only the colour map is used, not normal or roughness. The model is scaled to Genesis 9's height.
- Checked on five models (one T-pose, four A-pose), by reading the result back through
  Layfigure's DSON reader and posing it (`tools/preview_humanoid.py`); not opened in DAZ Studio.

## Poser generation-4 items (`poser`)

Clothing and props made for Victoria 4, Michael 4, The Kids 4 and their relatives
(Stephanie 4, Aiko 4, The Girl 4, Hiro 4, Freak 4) exist only as Poser files: `.cr2`
figures, `.pp2` props, `.pz2` material poses under `Runtime/Libraries`, `.obj` geometry
under `Runtime/Geometries`. This command turns them into Genesis 9 DSON content:

```
python -m layfigure_import poser --library <root> [--base-library <other root>]...
                               [--out DIR] [--item "/Runtime/Libraries/Character/X/Y.cr2"]...
                               [--overwrite] [--blender PATH] [--layfigure PATH] [--json]
```

`--out` is where the converted files go (default: the library itself); it is read as a
library root too. Without `--item`, every `.cr2`/`.pp2`/`.pz2` under `Runtime/Libraries`
that has no `.duf` of the same name beside it is tried (those with one are DAZ's "Poser
companion files" for content that is already DSON). It is not run automatically by `import`.
The converted files are listed in the manifest with the product the Poser file belongs to.

How it works: Genesis 9 has no clone shape for the generation-4 figures, but Genesis has
(`CloneVictoria4`, `CloneMichael4`, `CloneKids4` in the Genesis Starter Essentials), in the
same T-pose those figures rest in. The item is scaled from Poser units to centimetres
(x 243.84), tied to the nearest point of Genesis in the generation-4 shape and carried along
as that clone is removed; Genesis' skin weights are sampled at the same points. From there
it takes the normal Genesis -> Genesis 9 path of the refit (re-pose, bind to Genesis 9 in
`CloneGenesis` shape, remove the clone, sample Genesis 9's weights). Which family an item
belongs to is not written in the file; it is the clone the item sits on best (closest,
without being inside the body).

What gets written, for `Runtime/Libraries/Character/Powerage/SupremeArmorM4/SuprArmM4_shirt.cr2`
with geometry in `Runtime/Geometries/powerage/SupremeArmorM4/`:

- `data/powerage/SupremeArmorM4/SuprArmM4_shirt/Genesis 9/SuprArmM4_shirt_G9.dsf` - the figure:
  polygon groups from the OBJ `g` lines, material groups from `usemtl`, Genesis 9 bones and skin
- `.../Genesis 9/UV Sets/Poser/Base/default.dsf` - the OBJ's UVs (no flip needed)
- `People/Genesis 9/Clothing/SupremeArmorM4/SuprArmM4_shirt.duf` (+ the Poser thumbnail) - a
  wearable preset with one material per surface: diffuse colour and map, opacity, bump map
- `.pz2` material poses become `preset_material` files in `.../Clothing/<product>/Materials/`,
  filed with the item that has the surfaces they name

Textures stay in `Runtime/Textures`. Props that Poser parents to a body part (helmet on the
head, shoulder pads, a sword in the hand) are not deformed: they are moved, turned and
uniformly scaled the way that body part travels to Genesis 9, weighted to the one matching
Genesis 9 bone, and filed as wearables too. Props without a parent are only scaled and go
to `Props/<product>/` with their data in `data/<vendor>/<product>/<item>/`.

The report gives, per item, the detected family, the distance to the body before (on the
generation-4 shape) and after (on Genesis 9) as mean and 95th percentile, vertex and bone
counts and notes. The code is in `layfigure_import/poser/` (readers, stdlib only) and
`layfigure_import/convert/poser_g9.py` (runs in Blender).

Limits:

- Everything is bound to the nearest skin and takes the body's weights. Close-fitting
  clothing comes out well. Pieces that stand off the body (reported as LOOSE: armour plates,
  belts with ornaments, cloaks) keep their shape at rest but bend with the body when it is
  posed, and skirts follow the legs; the Poser rig (falloff zones, skirt and cloak bones) is
  not carried over.
- Morph targets (fit and style dials) are not carried over.
- Poser shader trees are not translated. Texture maps are kept; surfaces that get their look
  from procedural nodes become one flat colour, which is a guess. Reflection and
  displacement maps are ignored.
- Hair (`.hr2`), geometry embedded in the Poser file (`geomCustom`), files naming several
  geometry files, and newer Poser rigs with weight maps are not handled.
- Output is checked in Layfigure only. It has not been opened in DAZ Studio.

## Genesis 9 refit (`refit`)

Layfigure standardises on Genesis 9. Clothing and hair made for Genesis, Genesis 2,
Genesis 3 or Genesis 8 (female or male) are refitted and re-rigged onto Genesis 9 and
filed under `People/Genesis 9/...`. This runs automatically at the end of an import, on the
imported products' files only (skip with `--no-refit`), and on demand for the whole library:

```
python -m layfigure_import refit --library <root> [--base-library <other root>]...
                               [--preset "/People/Genesis 8 Female/Clothing/X/Y.duf"]...
                               [--overwrite] [--blender PATH] [--layfigure PATH] [--json]
```

How it works: Genesis 9 ships "clone" morphs that push its mesh into the shape of each
older figure. An older item fits that cloned surface, so each of its vertices is tied to
the nearest point on the clone and carried along as the clone is dialled back to zero.
Skin weights are sampled from the Genesis 9 body at the same points, so the item ends up
on the Genesis 9 skeleton. Topology, UVs, material groups and textures are unchanged.

Rest pose: Genesis, Genesis 2 and Genesis 3 rest in a T-pose and Genesis 8 stands
slightly differently, while the clone shapes are in Genesis 9's own pose. Before the
refit each item is therefore re-posed. The joint rotations are calibrated once per
generation from that generation's base figure (`data/DAZ 3D/Genesis 3/Female/...` and so
on): every limb joint is turned until the part of the base mesh it carries lands on the
clone. With the base figure in the library its own body lands within about 0.1-0.4 cm of
the clone on arms, hands and feet. Without it, the item's own bones are aligned by
direction only, which is rougher (around 2 cm at the arms for Genesis 1/2).

What gets written, for `/People/Genesis 8 Female/Clothing/Basic Wear/Basic Wear Tank Top.duf`:

- `data/<vendor>/<product>/<item>/Genesis 9/<item>_G9.dsf` — the refitted, re-rigged figure
- `data/<vendor>/<product>/<item>/Genesis 9/Morphs/...` — the item's own morphs (see below)
- `People/Genesis 9/Clothing/Basic Wear/Basic Wear Tank Top.duf` (+ thumbnail) — the preset
- the material presets and thumbnails beside the source preset, copied to the same
  `People/Genesis 9/...` folder

The source files are left in place, and the new files are listed in the manifest with the
product they were made from (`genesis9`). The report gives, per item, the average gap to the
body before and after, how many vertices sit inside the body before and after, and the
bone counts.

The item's own morphs (style and adjustment dials under `<item>/Morphs/`) are carried
over: the refit keeps the item's vertices, so each morph's deltas still apply, turned the
way the re-pose turns each vertex. Carried: the dials the user sees, hidden morphs the
preset turns on (a fix the outfit is saved with), the hidden morphs those drive, and morphs
saved inside the preset itself. The values a preset sets stay set, whether it addresses
the item's node or its geometry. Left behind, and counted in the report: morphs named like
a morph of the older base figure (they follow that body's own shapes, which Genesis 9 does
not have), correctives of the older figure (`pJCM...` and `JCM...` driven by its joints,
`MCM...` by its character shapes), formulas that move the older skeleton's joints, and HD
detail (`.dhdm`).

The item's settings come along as they are: mesh smoothing, dForce simulation and its
per-surface settings, push modifiers, and strand-based hair's generators, follow and line
tessellation, from the figure file and from the preset.

Requirements: Blender on `PATH` (the geometry work uses its `mathutils`), the
Layfigure folder next to this one (its DSON reader is reused; override with
`--layfigure` or `LAYFIGURE_PATH`), and the Genesis 9 Starter Essentials in the library or in a
`--base-library` (base figure and the `Clones` morphs).

Limits of the refit as it stands:

- Morph deltas are turned, not re-fitted: on close-fitting items they agree with
  re-fitting the morphed item to about 0.003 cm per centimetre of delta; a dial that moves
  a whole piece several centimetres can be off by a few percent of that move.
- Morphs that follow the older figure's body shapes are not carried over; Layfigure
  makes the item follow the figure's shape instead.
- All weights come from the body. Extra bones an item had (skirt handles, hair bones,
  rigid accessory bones) are dropped, so long skirts and long hair will bend with the
  legs and neck rather than hang or swing on their own bones.
- Tight items can show the body poking through (elbows, chest), since Genesis 9's base
  shape differs from the older figures' and nothing pushes the item back out.
- Vertices are matched to the nearest body surface. Loose or layered items far from the
  skin, and anything between the legs or under the arms, can pick the wrong body part.
- Strand-based (dForce) hair is fitted guide point by guide point, like mesh hair: short
  hair and beards sit within a few millimetres, long strands can pick the wrong body part.
  Whether DAZ Studio grows the hairs from the refitted guides was not tried.
- Geografts and items whose base figure cannot be identified are skipped; props and
  environments need no conversion and are left alone.
- Item morphs and preset dials were checked on real Genesis 8 clothing and hair (dials,
  a preset-set fix, follower and corrective morphs, dForce and strand-hair settings). Files
  that hold several figures were only checked on made-up data: none was at hand.
- Output is checked in Layfigure only. It has not been opened in DAZ Studio.
- Characters are not handled here: see `characters` below.

## Characters to Genesis 9 (`characters`)

A character made for Genesis, Genesis 2, Genesis 3 or Genesis 8 becomes a Genesis 9
character. This runs automatically at the end of an import, after the refit, on the imported
products' files only (skip with `--no-characters`), and on demand for the whole library:

```
python -m layfigure_import characters --library <root> [--base-library <other root>]...
                                    [--out DIR] [--character "/People/Genesis 8 Female/Characters/X.duf"]...
                                    [--resolution PX] [--no-bake] [--overwrite]
                                    [--blender PATH] [--layfigure PATH] [-v] [--json]
```

Without `--character`, every character preset under `People/` for an older figure is
converted. Of one character saved for several figures (the same path under
`People/Genesis 3 Female/` and `People/Genesis 8 Female/`) only the newest figure's file
is, and the other is reported as skipped.

How it works: the older figure is brought into Genesis 9's rest pose (the calibrated pose
of the refit), where it coincides with Genesis 9 in that figure's clone shape to about a
millimetre. Every Genesis 9 vertex is tied to the nearest point of the older
body and follows it as the character's shape morphs are applied.

What gets written, for `/People/Genesis 8 Female/Characters/Hero.duf`:

- `data/Daz 3D/Genesis 9/Base/Morphs/Converted/Converted_Genesis_8_Female_Hero.dsf` - the
  shape as one Genesis 9 morph, with joint offsets so the skeleton moves with it
- `Runtime/Textures/Converted/Genesis_8_Female/Hero/` - the skin baked onto Genesis 9's UV
  tiles (Cycles): every channel that has a map on a skin surface, each distinct set of
  maps once; colour channels as sRGB, the rest as data; a surface without a map on a
  channel bakes white, so the value multiplying it stays the surface's own
- `People/Genesis 9/Characters/Converted/Hero (from Genesis 8 Female).duf` (+ thumbnail,
  from `Hero.png` or `Hero.duf.png`) - Genesis 9 with that shape. Each Genesis 9 surface
  gets the whole material (scene entry and library definition) of the older surface most
  of its faces lie on, with the baked maps in place of the old ones. Genesis 9's eyes,
  mouth, eyelashes and tear are merged in with the look DAZ Studio's loader script gives them
  (the base preset loads the body alone). The character's own iris, pupil and sclera are
  baked onto Genesis 9's eye UVs and replace the stock eye colour and normal map.

The report gives, per character, the number of shape morphs summed, the joint offsets, how
well the two bodies matched, what was baked, and what was **not carried over**: HD morph
detail (`.dhdm`), dials the character sets whose morph files are not in the library, dials
that only move or scale bones, geografts, and the items the character file wears.

Requirements are those of the refit, plus the base figure of the character's generation and
the Genesis 9 anatomy (Eyes, Mouth, Eyelashes, Tear; all in the Genesis 9 Starter Essentials).

Limits:

- Checked on a Genesis 8 Female character only. Genesis 1 / 2 / 3 and male characters are
  untested.
- Genesis 9 Tear is a refractive film along the lids: a renderer without refraction draws
  it as a white rim round the eye.
- The mouth (teeth, tongue) is Genesis 9's stock one; lashes are Genesis 9's.
- Subdivision-level (HD) detail and the character's non-shape dials are lost, as reported.
- Output is checked in Layfigure only. It has not been opened in DAZ Studio.
