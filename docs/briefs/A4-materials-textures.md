# Brief A4: textures and materials (paa and rvmat to PNG and materials.json)

Owner: Mistral Vibe. Reviewer: Claude. Tech lead: Claude.

- Branch: `vibe/materials-textures-dbc11f`, cut from the brief's branch
  `claude/a4-b6-briefs` (stacked on the PR that adds this brief). Record the base
  SHA in the PR.
- Read first: `AGENTS.md` (section 5, Phase 2), `COLLABORATION.md`,
  `docs/WORKPLAN.md`, `docs/spikes/p3d-route.md`, `tools/02_blender_convert/README.md`
  (slice A3, merged: how the models were converted and what its manifest holds),
  `tools/02_blender_convert/resolve.py` (the archive prefix resolver you can reuse).

You cannot run commands, the DayZ tools or the game files. Claude runs your tests
and the real conversion and reports the numbers. So write code that is easy to
test without the tools (take the tool commands as arguments, parse text you can
fake in tests), and put the numbers below in your tests.

## Goal

For the models that slice A3 converted, produce the texture PNGs that Unreal
needs (BaseColor, Normal, and a packed ORM map) and one `materials.json` that says,
for each model material, which files make it and which shader class it came from.
Unreal-side import and material instances are **not** part of this slice (Claude
writes `Content/Python/import_assets.py` after this lands). Offline files only.

## Owned files

- `tools/05_materials/**` (code and a README; new folder)
- `tools/schemas/materials.schema.json`, `tools/schemas/textures_manifest.schema.json`
- `tools/tests/test_materials.py`
- `tools/pyproject.toml`: you may add **one** dependency, `pillow>=10`, to read and
  write PNG. Say so in the PR; Claude regenerates `uv.lock`. Add nothing else.

Do not touch anything else (`tools/01_extract/**`, `tools/02_blender_convert/**`,
`tools/03_coord_transform/**`, `docs/**`, the WORKPLAN).

## Inputs (what the real files look like)

**Model manifest** from slice A3, `models_manifest.json`, one entry per model with
`"material_slots": ["P3D: shed_m01_wall_co.paa :: shed_m01_int_multi.rvmat", ...]`.
The add-on names each slot `P3D: <texture file> :: <rvmat file>`, with **file
names only, no folders**; a duplicate name gets a Blender suffix like `.001` (strip
it). A slot with no material reads `P3D: no material.045` (the number is a Blender
suffix): it has no texture, record it as `no_material`. Three models have no slots.
Use `status == "ok"` entries only.

**Unpacked archives**: the folder `<root>` from slice A3. It holds
`<root>/<pbo>.txt` (first line `prefix=DZ\structures\residential\`) and the files
under `<root>/<pbo>/...`. On the Cherno tile, 26 archives, 8,457 `.paa`, 3,637
`.rvmat` in total. A file's **game path** is its archive prefix plus its path in
the archive, for example `dz\structures\residential\sheds\data\shed_m01_wall_co.paa`.
Reuse `UnpackedResolver` from `tools/02_blender_convert/resolve.py`; do not
duplicate it.

**Finding an `.rvmat` from a slot name.** The slot only has the file name, so
search the unpacked tree by file name (case-insensitive) and pick the candidate
whose folder shares the longest common prefix with the **model's** own folder. On
the Cherno tile: 997 distinct rvmat names are used; 916 are found by name, of which
138 name more than one file; 81 are not found at all. Report both cases per
material (`ambiguous` with the candidates and the one chosen, `missing`); never
fail the run for them. Measured by Claude; your tests must not depend on these
numbers.

**`.rvmat`** files are rapified (binary `raP`). Convert one to text with
`CfgConvert.exe -txt -dst <dst> <src>` (`<DayZ Tools>\Bin\CfgConvert`). The text
holds, among others:

```
PixelShaderID="Multi";
class Stage0 { texture="dz\structures\residential\sheds\data\shed_m01_wall_co.paa"; texGen="0"; };
class Stage1 { texture="dz\structures\residential\sheds\data\shed_m01_roof_co.paa"; texGen="1"; };
class Stage2 { texture="#(argb,8,8,3)color(1,1,1,0,CO)"; texGen="2"; };
class Stage5 { texture="#(argb,8,8,3)color(0.5,0,1,1,DTSMDI)"; texGen="5"; };
```

A stage texture is either a game path to a `.paa`, or a procedural string that
starts with `#(`: `color(r,g,b,a,KIND)` is a flat colour, where `KIND` (`CO`,
`DTSMDI`, `MC`, `NOHQ`, ...) says which map it stands in for. A stage class can
also have no `texture` line. Shader classes used on the Cherno tile (distinct
rvmats found): `Super` 335, `Multi` 310, `TreeAdvTrunk` 129, `TreeAdv` 110,
`NormalMapSpecularMap` 13, `Detail` 5, `NormalMapDetailSpecularDIMap` 3,
`NormalMapSpecularDIMap` 3, `Normal` 2, `CalmWater` 2,
`NormalMapMacroASSpecularDIMap` 2, `Grass` 1.

**`.paa`** to PNG: `ImageToPAA.exe <src.paa> <dst.png>` (`<DayZ Tools>\Bin\ImageToPAA`),
gives an 8-bit RGBA PNG. The tool's exit code is unreliable (`Start-Process` returned
none): judge success by the output file existing and being a valid PNG, as the
spike notes say. Texture file name suffixes, from the game's conventions:
`_co` / `_ca` colour (`_ca` has meaningful alpha), `_nohq` / `_no` normal,
`_smdi` specular/gloss/detail, `_as` ambient shadow (AO), `_mc` macro, `_mask`.

## Deliverables

### 1. `texture_index.py` and the `survey` command

`python tools/05_materials/materials_cli.py survey --models <models_manifest.json>
--unpacked-root <root> --output <survey.json> [--dry-run]`.

Reads the model manifest, resolves every slot's rvmat as above, converts each
distinct rvmat to text (through the command you are given with `--cfgconvert-cmd`),
parses it (deliverable 2), and writes `survey.json`: for every distinct rvmat, its
game path, shader class, stages (index, kind: `texture` | `procedural` | `empty`,
the game path or the procedural `KIND` and colour), ambiguity and missing notes,
and the models that use it. Plus counts: rvmats total, by shader class, textures
total and by suffix, missing, ambiguous. This file is what Claude reads to decide
how each shader class is mapped; do not guess the mapping inside this command.

### 2. `rvmat_parse.py`

A small parser for the text form (class blocks with `key=value;` and
`key[]={...};`, nested classes, `//` comments, quoted strings with `\` inside,
and `#(...)` procedural strings). Returns shader IDs and the ordered stage list.
Tested on synthetic text that copies the structure above; unknown keys are kept,
never an error. An rvmat with no `PixelShaderID` is reported, not fatal.

### 3. `paa_convert.py`

Converts each distinct `.paa` that a parsed stage names to
`<out>/source_png/<lowercased game path without extension>.png`, through the
command you are given with `--imagetopaa-cmd`. Cache key: source size + SHA-256 +
tool version (as in A3); chunking is not needed, but run the conversions in a
bounded pool (`--jobs`, default 4). A missing source or an invalid output is a
per-file `failed` with a short message (no absolute paths), not a crash.

### 4. `pack_maps.py` and the `convert` command

Pure image functions (Pillow and numpy) plus the command
`materials_cli.py convert --survey <survey.json> --mapping <mapping.json> ...`.

`mapping.json` is a file Claude writes after reading the survey; it says, per
shader class, which stage is the colour map, which is the normal map, which is the
specular/gloss map, and what to do when a stage is procedural or missing. Your code
reads it, validates it (pydantic), and applies it. **Do not hardcode a shader
mapping.** The defaults in the code are limited to the suffix rules below.

Map outputs, PNG, under `<out>/textures/<lowercased game path>`:

- BaseColor (`<name>_bc.png`): the `_co` / `_ca` image unchanged (sRGB), alpha kept
  when the source has non-constant alpha, dropped otherwise.
- Normal (`<name>_n.png`): the `_nohq` image as a tangent-space RGB normal map in
  the **DirectX** convention, with Z rebuilt from X and Y. The channel layout of
  `_nohq` is **not verified**: implement the decode as one small function with the
  channel choices as named constants and a `--flip-green` option, and state the
  assumption in the README. Claude checks it in the editor and sets the constants.
- ORM (`<name>_orm.png`): from the `_smdi` image, R = ambient occlusion,
  G = roughness (inverted gloss), B = metallic (AGENTS.md section 5). The channel
  meaning of `_smdi` is also **not verified**: one function, named constants,
  README states the assumption. If a material has no `_smdi`, write no ORM and
  record `orm: null`; Unreal uses constants then.
- A procedural `color(r,g,b,a,KIND)` stage becomes a constant in
  `materials.json` (`{"constant": [r,g,b,a]}`), not a PNG.

### 5. `materials.json` and `textures_manifest.json`

`materials.json` (schema `materials.schema.json`, `schema_version` 1): one entry per
distinct rvmat, keyed by its chosen game path, with: `shader` (class name),
`base_color`, `normal`, `orm` (each `{"png": "<relative path>"}` or
`{"constant": [...]}` or null), `alpha` (`opaque` | `cutout` | `blend`, from the
shader class in `mapping.json`), `two_sided` (from the mapping), `notes` (list of
short strings: ambiguous, missing, unmapped shader, procedural stage, ...), and
`models` (the models that use it). Plus a top-level `no_material` list of the
models that have slots without a material.

`textures_manifest.json`: every source `.paa` with `status` (`ok` | `failed` |
`missing`), message, the PNG path, size and SHA-256 of the source, tool version,
and the output map (`bc` | `n` | `orm` | `other`) it fed.

Both are validated before writing (pydantic and the shipped JSON Schema). Paths in
them are relative, lower case, with `/`.

## Rules for every command

- `--dry-run` prints what would run (commands, counts) and writes nothing.
- `--only MODEL_OR_RVMAT ...` and `--limit N` restrict the work. They write to
  the output you choose, so do not overwrite a full run's manifest with a partial
  one: refuse if the output folder already has a manifest with more entries and the
  flag `--force` is not given.
- The output folder rules of slice A3 apply (refuse an unrecognised non-empty
  folder, never inside the unpacked root, own marker file).
- `--max-failure-ratio` (default 0.05) over textures; exit code 1 above it.
- No absolute paths, no user names in any output file.
- Nothing from the game is ever written into the repository.

## Acceptance checks

Your tests (synthetic, no tools, no game files) must cover:

1. `rvmat_parse`: the sample above gives `Multi`, ten or more stages with the right
   kinds (`texture`, `procedural` with `KIND` and colour, `empty`); nested classes;
   a comment; a missing `PixelShaderID`.
2. Slot names: suffix `.001` stripped; `no material.045` is `no_material`;
   a slot with a texture but no rvmat part is handled.
3. rvmat lookup: the folder-prefix tie-break picks the nearest candidate; missing
   and ambiguous are reported; case-insensitive.
4. The cache: a hit, a changed source, a changed tool version, `--force`.
5. `pack_maps`: on tiny synthetic images, the normal decode and the ORM packing give
   the documented channels, for both values of `--flip-green`; alpha dropped when
   constant and kept otherwise.
6. `mapping.json`: a missing key, an unknown shader class in the survey, and a
   stage index out of range are reported in `notes`, not raised.
7. `materials.json` and `textures_manifest.json` validate against the shipped
   schemas; the survey output of a tiny fake tree has the expected counts.
8. Windows path separators, mixed case, and a fake command that fails, prints
   nothing, or writes an invalid PNG.

Claude's real-data checks (not yours): `survey` on the Cherno tile gives 997
distinct rvmats and the shader counts above; `convert` with the mapping Claude
writes reaches at least 95% `ok` textures; `shed_m1` has base colour
`shed_m01_wall_co` and `shed_m01_roof_co` and the right normal maps; a spot check
of three materials in the editor.

## Not in this slice

- Unreal import, material instances, the master materials (Claude).
- Terrain textures and the satellite map (not a `.paa` of a model).
- Detail/macro blending, animated UVs, decals, vertex colours: record them in
  `notes`, do not emulate them.
- `.rvmat` flags beyond what `mapping.json` names.

## Hand-off

Open the PR with the template, tag it `[Vibe]`, list the assumptions about `_nohq`
and `_smdi` under "Known limitations", and say which tests cover each acceptance
item. Do not commit generated PNGs, JSON from real runs, or anything from the
game.

---

# Round 2 (added by Claude after the real Cherno run)

Round 1 works on real data: 921 materials, 2,341 textures, 2,308 converted. The run
showed one thing the brief got wrong, and it is central. **For most shaders the colour
texture is not in the rvmat. It is the texture on the model's own material slot**
(`P3D: <texture>.paa :: <rvmat>`, the part before `::`). Measured: `Super` stage 7 is
`dz/data/data/env_land_co.paa`, a shared environment colour lookup, not the albedo; 495
of the 504 materials that came out with no base colour have a slot texture; only
`Multi` carries its own colours (stages 0 to 3, which match the slot texture). Also, 29
rvmats are used with several different slot textures, so a material is identified by
**(slot texture, rvmat)**, not by the rvmat alone.

Owned files are the same as round 1. Do not touch anything else. You still cannot run
commands; Claude runs the tests and the real run.

## 1. Slot textures in the survey

- For each model slot with a `.paa` texture name, resolve the file name to a game path
  exactly as rvmats are resolved: case-insensitive, nearest folder to the model wins,
  ambiguity and missing reported, never fatal. Add a `.paa` filename index next to the
  `.rvmat` one in `ArchiveIndex` (one walk of the archives for both).
- A slot texture that is a generated colour (`#(argb,8,8,3)color(r,g,b,a,co)`, already
  parsed into `MaterialSlot.procedural`) becomes a constant `[r,g,b,a]`.
- A slot with an empty texture part has no slot colour.
- `survey.json`: each rvmat entry gets `slots`: a list of
  `{"texture": "<game path>" | null, "constant": [r,g,b,a] | null, "slot_names": [...], "models": [...]}`
  (`slot_names` are the original A3 slot strings without the Blender `.001` suffix, so
  Unreal can find the material from the imported mesh). Add `missing_slot_textures`
  (name, models) like `missing_rvmats`, and counts.

## 2. Mapping: a slot source

- A role may be `{"source": "slot"}`: take the colour from the slot texture (or its
  constant). It is valid for `base_color` only. Keep `stage`/`kind` as they are.
- **A shader block that has no `missing` key inherits the mapping's `default.missing`**
  (today it silently becomes `"null"`, so the default never applies to the shaders
  that are listed). A `missing` key inside a shader still overrides the role it names.
- `mapping.json` is Claude's file; do not edit it. Test with a small synthetic one.

## 3. `materials.json`: one entry per (slot texture, rvmat)

- Key: `"<texture game path>|<rvmat game path>"`, or `"const:r,g,b,a|<rvmat>"` for a
  generated colour, or `"-|<rvmat>"` when the slot has no texture. Lower case, `/`.
  Bump `schema_version` to 2 and update the schema.
- Each entry keeps today's fields (`shader`, `base_color`, `normal`, `orm`, `alpha`,
  `two_sided`, `notes`, `models`) and adds `rvmat` (game path), `slot_texture`
  (game path or null) and `slot_names` (list).
- When the base-colour role is `{"source": "slot"}`: the entry's `base_color` is the
  converted slot texture PNG (`..._bc.png`) or the constant. Slot textures are added to
  the set of textures that `convert` converts and record their `output_map` (`bc`).
- Everything else (normal, ORM, notes, alpha) is computed per rvmat as today and shared
  by the entries of that rvmat.

## 4. ORM constants must use the same packing as images

Today a procedural `SMDI` stage such as `color(0.5,0,1,1,DTSMDI)` becomes the ORM constant
`[0.5, 0.0, 1.0, 1.0]`, i.e. the raw colour, while a real `_smdi` image goes through
`pack_orm` (gloss inverted, channels placed by the named constants). Make the constant go
through the same function so both paths agree, and test it with both values of
`SMDI_GLOSS_INVERTED`.

## 5. Acceptance checks (synthetic, in `test_materials.py`)

1. Slot texture resolution: nearest folder wins, missing and ambiguous reported,
   generated colour becomes a constant, empty texture part gives none.
2. `source: slot`: colour comes from the slot texture; a constant slot colour is emitted
   as `{"constant": ...}`; a slot with no texture falls to the `missing` policy.
3. Two slots with different textures on one rvmat give two entries with different keys
   and the same `normal`/`orm`; `slot_names` are kept.
4. A shader block without `missing` inherits `default.missing`; with `missing` it
   overrides only the role it names.
5. ORM constant equals `pack_orm` of a 1x1 image with the same colour, for both gloss
   settings.
6. `materials.json` v2 and the survey validate against the shipped schemas.

## Not in round 2

Multi-layer blending for `Multi`, detail/macro maps, wind masks for foliage, vehicles'
generated colours beyond the constant above, and the unverified channel layouts of
`_nohq` and `_smdi` (Claude checks those in the editor).
