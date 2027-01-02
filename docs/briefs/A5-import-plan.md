# Brief A5: the Unreal import plan (offline, one validated JSON)

Owner: Mistral Vibe. Reviewer: Antigravity (Claude if its quota is out). Tech lead: Claude.

- Branch: `vibe/import-plan-dbc11f`, cut from `main` after this brief is merged.
- Read first: `AGENTS.md`, `COLLABORATION.md`, `docs/WORKPLAN.md`,
  `docs/contracts/ue_asset_paths.md` (where meshes must live in Unreal),
  `docs/contracts/mesh_axes.md`, `tools/05_materials/README.md` and `pack_maps.py`
  (slice A4: what `materials.json` v2 and `textures_manifest.json` hold),
  `tools/02_blender_convert/README.md` (the A3 models manifest).

You cannot run commands or the game tools. Claude runs your tests and the real run and
reports the numbers. Write code that is easy to test with small synthetic inputs.

## Goal

Slice B8 (Claude) writes `Content/Python/import_assets.py`, which runs inside the
Unreal editor and turns the offline files into assets: textures, material instances,
static meshes with the right material on every slot. The rule of this project is that
everything handed to Unreal is validated JSON first (AGENTS.md section 3). This slice
builds that JSON: **`import_plan.json`**, a complete, Unreal-free description of what
to create. Unreal then only executes it, and every decision can be tested here.

## Inputs (all already produced, paths are arguments)

- A3 `models_manifest.json`: per model `model` (DayZ path), `status`, `fbx` (relative
  path), `material_slots` (strings `P3D: <texture> :: <rvmat>`, or `no material`), in the
  **order of the mesh's material slots**.
- A4 `materials.json` v2: one entry per (slot texture, rvmat), key
  `<texture game path>|<rvmat game path>` (or `const:...|...`, or `-|...`), with
  `shader`, `alpha` (`opaque` | `cutout` | `blend`), `two_sided`, `base_color`, `normal`,
  `orm` (each `{"png": <path relative to the A4 output folder>}` or
  `{"constant": [r,g,b,a]}` or null), `slot_names` (original slot strings without
  Blender's `.001`) and `models` (the models that use it). Its `no_material` lists
  models with a slot that has no material.
- A4 `textures_manifest.json`: which PNGs exist and their kind.

## Output: `import_plan.json` (+ `tools/schemas/import_plan.schema.json`)

Three lists and a summary, all sorted and stable (same inputs give byte-identical
output; no absolute paths, no timestamps):

1. `textures`: one per distinct PNG used by a material. Fields: `png` (relative to the
   A4 folder), `asset_path`, `kind` (`bc` | `n` | `orm`), `srgb` (true for `bc` only),
   `compression` (`default` for `bc`, `normalmap` for `n`, `masks` for `orm`).
   `asset_path` is `/Game/Textures/<the PNG's path below textures/, lower case, no
   extension>`; the same character rule as meshes in `ue_asset_paths.md` (space to `_`,
   then ASCII letters, digits, `_`, `-` only). Two PNGs on one asset path is an error.
2. `materials`: one per `materials.json` entry. Fields: `key`, `asset_path`
   (`/Game/Materials/Instances/MI_<name>`, where `<name>` is the rvmat's file name
   without extension, sanitised, plus `_` and the first 8 hex digits of the SHA-1 of the
   key, at most 60 characters in all, unique), `master` (`M_Chernarus_Opaque` for
   `opaque`, `M_Chernarus_Cutout` for `cutout`, `M_Chernarus_Blend` for `blend`),
   `two_sided`, `shader`, and one entry per role `base_color`, `normal`, `orm`:
   `{"texture": <asset_path>}`, `{"constant": [r,g,b,a]}` or `{"default": true}` when the
   role is null (Unreal's master material then uses its own default).
3. `meshes`: one per model with `status: ok`. Fields: `model`, `fbx` (relative path),
   `asset_path` (exactly what `mesh_asset_path()` in
   `ChernarusUE5/Content/Python/assemble_world.py` returns; load the script in the tests
   the way `tools/tests/test_assemble_world.py` does, and **use that function** rather
   than a second copy), `slots`: a list, **in slot order**, with one entry per string of
   `material_slots`: the material `key`, or `null` for `no material`.
4. `summary`: counts, plus `problems`: a list of short strings (no absolute paths) for
   every model slot that matched no material entry, every two PNGs on one asset path,
   every missing PNG, every model whose FBX is missing. Problems never crash the run;
   `--max-problem-ratio` (default 0.02) turns too many into exit code 3, as in A3/A4.

## Measured facts you must respect

- **Slots are matched by index, never by name.** Measured in Unreal 5.4: an FBX
  exported from A3 arrives with slot names that lose the texture part. `shed_m1`'s two
  slots (`P3D: shed_m01_wall_co.paa :: shed_m01_int_multi.rvmat` and the roof one)
  become `shed_m01_int_multi_rvmat` and `shed_m01_int_multi_rvmat_ncl1_1`. So slot `i`
  of the mesh is `material_slots[i]` of the manifest, and nothing else can identify it.
- To find the material for a slot string on a model: the `materials.json` entry whose
  `models` contains the model and whose `slot_names` contains the string (strip any
  `.001`-style suffix on both sides). None found is a problem; more than one is also a
  problem (report both keys; use the first in sorted order).
- The 3 failed tents have no FBX; they get no mesh entry (and `assemble_world.py`
  already uses a placeholder for them).
- The real tile has 700 meshes, 1,031 materials, 1,282 distinct PNGs (579 `bc`,
  434 `n`, 269 `orm` packed maps exist; only the PNGs that materials refer to belong
  in the plan). A slot can point to 95 models' worth of `no material`.
- Alpha: only `cutout` (112) and `blend` (2) exist; glass is currently `opaque`. That
  is a known gap for a later slice, not yours.

## Owned files

`tools/05_materials/import_plan.py` (library and `main()`, run as a script from its
own folder like `materials_cli.py`), `tools/schemas/import_plan.schema.json`, a short
section in `tools/05_materials/README.md`, `tools/tests/test_import_plan.py`. Touch
nothing else. Do not edit `mapping.json`. Do not commit.

CLI: `python import_plan.py --models-manifest M --materials-dir A4OUT --output FILE
[--only MODEL ...] [--max-problem-ratio R] [--dry-run]`; `--output` refuses to
overwrite a folder it does not recognise (as A3/A4 do). Reuse `convert_common` and
`material_common` helpers; do not copy them.

## Acceptance checks (synthetic inputs, in `test_import_plan.py`)

1. A model with two slots gives `slots` in manifest order, even when `materials.json`
   lists the entries in another order.
2. A `no material` slot is `null`; a slot that matches nothing is `null` plus a problem;
   an ambiguous slot reports both keys.
3. Asset paths: texture and material names follow the rules (spaces, odd characters,
   length cap, hash suffix, collision error); mesh paths equal `mesh_asset_path()`.
4. Roles: png, constant and null become `texture`, `constant`, `default`; `master`
   follows `alpha`; `two_sided` is kept.
5. Only PNGs used by a material appear in `textures`; `kind`, `srgb` and `compression`
   agree with the map suffix.
6. Output is deterministic (run twice, compare bytes) and validates against the schema;
   a missing PNG or FBX is a problem, not a crash.
7. The CLI runs as a script from its own folder, `--dry-run` writes nothing.

## What Claude does with it (slice B8, not yours)

Builds the three master materials in code, imports the textures with the given
settings, creates the material instances, imports the FBX files with automated options
(no material or texture import from the FBX), assigns each slot by index and reads a
sample back. Then `assemble_world.py` places the objects as before.
