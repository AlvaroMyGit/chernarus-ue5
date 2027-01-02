# 05_materials: rvmat survey and PAA/PBR conversion

This directory contains the offline A4 material pipeline. It reads the A3
`models_manifest.json`, uses the A3 `UnpackedResolver`, and never imports Unreal
or writes into the repository's raw/staging data directories by default.

## Before the first run

Most model textures are not in the per-area archives. Unpack these into the same folder as the
other archives (BankRev, as for slice A3) before running `survey`: `structures_data.pbo`,
`structures_data_bliss.pbo` and `data_bliss.pbo`. About 30 shared environment, destruct and detail
textures live in `data.pbo`; until that is unpacked they are reported as failed (about 1% of the
Cherno tile) and their materials fall back to the mapping's `missing` colours.

## Commands

Run from `tools/` with the project Python environment:

```bash
uv run python 05_materials/materials_cli.py survey \
  --models ../staging/models/models_manifest.json \
  --unpacked-root ../raw_data/unpacked \
  --output ../staging/materials/survey.json \
  --cfgconvert-cmd 'CfgConvert.exe'

uv run python 05_materials/materials_cli.py convert \
  --survey ../staging/materials/survey.json \
  --mapping ../staging/materials/mapping.json \
  --unpacked-root ../raw_data/unpacked \
  --out-dir ../staging/materials \
  --imagetopaa-cmd 'ImageToPAA.exe' --jobs 4
```

The actual executable command can include arguments and quoted Windows paths.
`survey` runs `CfgConvert -txt -dst DST SRC` for each distinct chosen rvmat.
`convert` runs `ImageToPAA SRC DST` for each distinct selected texture stage or
slot colour. Both commands accept `--dry-run`, `--only MODEL_OR_RVMAT ...`,
`--limit N`, and `--force`. Both commands accept `--max-failure-ratio` (default
0.05). `convert` also accepts `--flip-green`; its exit code is 1 when the
failed-plus-missing texture ratio exceeds that value. Survey uses the same
option for CfgConvert failures.
A dry run prints the real commands and counts and writes nothing. For `survey`,
a model filter selects the whole model, while an rvmat filter selects only its
matching slots. Partial runs are refused when they would drop an existing rvmat
or model identity; `--force` explicitly bypasses that guard. `--limit` also
limits associated `no_material` metadata.

The output directory cannot be the unpacked root or one of its descendants. A
non-empty directory must contain the A4 marker or an owned manifest, and foreign
files, folders, and symlinks are refused. JSON and PNG outputs are written
atomically. The marker and all manifest paths are relative; manifests use lower
case paths with `/` separators.

## Survey contract

`survey.json` has schema version 1 and contains:

- `rvmats`: one row per distinct chosen rvmat game path, with its shader ID,
  ordered stages, models, ambiguity candidates, notes, and CfgConvert cache
  fingerprints. A stage is `texture`, `procedural`, or `empty`; procedural color
  stages retain `procedural_kind` and the four `colour` values.
- `slots`: each rvmat row also has one record per distinct slot colour identity.
  A record contains `texture` (a game path or null), `constant` (four normalized
  channels or null), the original A3 `slot_names` with Blender numeric suffixes
  removed, and the `models` using that identity. Empty and unresolved slot
  textures share the null/null identity.
- `missing_rvmats`: distinct slot rvmat filenames that could not be found, with
  their models and a `missing rvmat` note. These have no chosen game path and
  therefore do not become keys in `materials.json`.
- `missing_slot_textures`: distinct slot PAA filenames that could not be found,
  with their models and a `missing slot texture` note. Ambiguous slot lookups
  choose the nearest candidate and are reported in the rvmat row's notes.
- `slot_issues`: malformed slots, unsupported generated slot colours, and slots
  with a texture but no rvmat part.
- `no_material`: models with a `P3D: no material.NNN` slot.
- `empty_slots`: models with no material slots, kept visible even though they
  contribute no rvmat rows.
- `counts`: chosen rvmat total, shader counts, distinct rvmat-stage texture
  total and suffix counts, missing rvmat names, ambiguous chosen rvmat rows,
  distinct resolved slot textures, missing slot texture names, and affected
  rows with ambiguous slot textures. The existing `textures` and `by_suffix`
  counts remain stage-based; slot textures have their own count.

Lookup is case-insensitive for both rvmats and PAA files. If several files have
the requested filename, the candidate whose folder has the longest path-component
prefix with the model's folder is chosen, with lexical order breaking ties. Every
multi-candidate lookup remains marked `ambiguous`, including the chosen path and
candidates. Missing files and missing shader IDs are notes, not run-fatal errors.
Unknown parser keys remain in the parser's returned values.

CfgConvert cache hits require the same source size, source SHA-256, pipeline
`TOOL_VERSION`, and cached text file. The pipeline version is changed when the
converter behavior changes; no unsupported version query is made to the external
executable. The survey failure ratio covers attempted CfgConvert conversions;
missing and ambiguous rvmat or slot lookups remain non-fatal and do not contribute
to it. The A3 resolver is subclassed for extension-agnostic `.rvmat` and `.paa`
lookup; the A3 files themselves are unchanged.

## Mapping contract

`mapping.json` is validated with pydantic and has schema version 1. Shader names
are matched case-insensitively. A role can be a stage number, `{"stage": N}`,
`{"kind": "KIND"}` for a procedural stage, or `{"source": "slot"}` for BaseColor.
The complete shape is:

```json
{
  "schema_version": 1,
  "default": {"alpha": "opaque", "two_sided": false},
  "shaders": {
    "ExampleShader": {
      "base_color": {"source": "slot"},
      "normal": {"stage": 1},
      "specular": {"kind": "DTSMDI"},
      "alpha": "cutout",
      "two_sided": true,
      "procedural": {
        "base_color": "constant",
        "normal": "skip",
        "specular": "constant"
      },
      "missing": {
        "base_color": "null",
        "normal": {"constant": [0.5, 0.5, 1.0, 1.0]},
        "specular": "null"
      }
    }
  }
}
```

`base_color`, `normal`, and `specular` select the three roles. `alpha` is
`opaque`, `cutout`, or `blend`; `two_sided` is a boolean. A procedural policy of
`constant` emits `{"constant": [r,g,b,a]}` rather than a PNG; `skip` emits null.
A missing policy accepts JSON `null`, the string `"null"`, or a constant object.
An explicitly null role disables that map. An absent role key uses only the
suffix defaults (`_co`/`_ca`, `_nohq`/`_no`, and `_smdi`) and adds a note. Unknown
shader classes use the optional default mapping or those suffix defaults and are
noted. An out-of-range stage index or an unknown procedural kind is also a note,
not an exception.

A shader with no `missing` key inherits `default.missing`. If a shader has a
partial `missing` object, only the roles explicitly present in that object
override the default; the other roles inherit it. An explicit JSON null remains
an override. `source: "slot"` is valid only for `base_color`: it uses the slot
PAA's converted BaseColor PNG, or its generated constant, and uses the BaseColor
missing policy when the slot has no colour.

Unmapped texture and procedural stages are recorded in `notes`; detail, macro,
animated UV, decal, and vertex-color behavior is not emulated.

## Image outputs and unverified assumptions

`source_png/` contains each converted source at its lower-case game path without
`.paa`, plus `.png`. `textures/` contains `<game path without .paa>_bc.png`,
`_n.png`, and `_orm.png` as applicable. BaseColor preserves RGB and keeps alpha
only when alpha is non-constant. If no `_smdi` stage is selected, ORM is null
unless the mapping's missing policy supplies a constant.

The following channel layouts are **assumptions, not verified against real
assets**. They are isolated in named constants in `pack_maps.py` so the tech lead
can change them after an editor check:

- Normal: X comes from source channel 0 (R), Y from channel 1 (G), and source Z
  channel 2 is ignored. `NORMAL_Y_SIGN` is initially +1. The output is a
  tangent-space DirectX normal with Z rebuilt from X and Y; `--flip-green` negates
  Y. The source channel layout and green orientation are unverified.
- Specular/gloss: source channel 0 (R) is assumed to be AO, channel 1 (G) gloss,
  and channel 2 (B) metallic. `SMDI_GLOSS_INVERTED` is true, so ORM G is inverted
  gloss. The source specular channel is not represented in ORM. This SMDI channel
  interpretation is also unverified.

Procedural and missing-policy ORM constants use the same `pack_orm` function as
images. Their RGB values are quantized through a 1x1 RGB image and returned as
normalized 8-bit-equivalent channels; the fourth value is the original alpha.
This keeps constant and image ORM packing consistent when gloss inversion or the
named channel choices change.

`textures_manifest.json` has one row per selected distinct source PAA. Its
`output_map` is the stable primary role (`bc`, then `n`, then `orm`, then
`other`), while `output_maps` records every role that source fed. Slot colour
sources therefore record `bc`. This preserves sources shared by multiple
materials without duplicate source rows. Failed rows, including absent sources,
have no PNG path and carry short messages without absolute paths. The schema also
permits `missing` for externally produced manifests; this converter emits
`failed` for an absent PAA source.

## Slot-only materials

A slot with a resolvable texture or generated CO/CA colour but no usable rvmat becomes a
merged record in the survey's top-level `slot_only` list. "No usable rvmat" means a
missing file, `default.rvmat` in any letter case, or an empty rvmat part. A found rvmat
keeps the normal rvmat path. An unresolved slot texture stays only in
`missing_slot_textures` and produces no slot-only record. Slot-only rows also retain
`ambiguous`, `candidates`, and `notes` when the texture lookup is ambiguous.

Each slot-only record produces one `materials.json` entry keyed by `<texture>|-` or
`const:r,g,b,a|-`. Its `rvmat` is null, its shader is `none`, its normal is the flat
constant `[0.5, 0.5, 1.0, 1.0]`, and its ORM is null. Records with the same slot colour
identity share one entry and merge their original slot names and models. The slot
texture is converted once even when several records or rvmat materials use it.

Alpha comes from the converted source PNG: a minimum alpha below 250 is `cutout` and
sets `two_sided`, except that a file name containing `glass` uses `blend`. A constant
with alpha below 1 uses `blend`. A missing PNG, including a dry run, uses `opaque`.
The survey `counts` and both convert summaries report `slot_only` (record count) and
`slot_only_constants` (constant-record count).

## Materials manifest

`materials.json` has schema version 2 and one entry per `(slot colour, rvmat)`
identity, plus one entry per slot-only identity. The rvmat-backed key is
`<texture game path>|<rvmat game path>`,
`const:r,g,b,a|<rvmat game path>` for a generated slot colour, or
`-|<rvmat game path>` when the slot has no resolved colour. Slot-only keys use the
same slot-colour formatting with an empty rvmat part. Every entry retains
`shader`, `base_color`, `normal`, `orm`, `alpha`, `two_sided`, `notes`, and
`models`, and adds `rvmat`, `slot_texture`, and `slot_names`. Normal, ORM, and
rvmat-level notes are shared by entries with the same rvmat; BaseColor and the
slot metadata are specific to the entry. Alpha follows the shader mapping except
for an rvmat-backed constant slot colour: alpha below 1.0 selects `blend` with
`two_sided` false, alpha 1.0 selects `opaque`, and the BaseColor constant retains
its alpha.

Both output manifests are validated by pydantic and by the shipped JSON Schema
before atomic writing. The survey is validated by its pydantic contract before
writing. Existing v1 materials manifests are read only to protect partial-run
checks and are replaced by v2 on a full conversion. Unreal material instances
and master materials are a separate follow-up.

## Unreal import plan

From this directory, build the offline plan consumed by the Unreal importer:

```bash
python import_plan.py \
  --models-manifest M \
  --materials-dir A4OUT \
  --output FILE
```

`--only MODEL ...` restricts the selected models and their materials;
`--max-problem-ratio R` sets the problem threshold (default `0.02`), and
`--dry-run` validates without writing. The versioned JSON contains sorted
`textures`, `materials`, and `meshes` lists plus `summary.problems`. Missing
PNGs/FBX files, unmatched or ambiguous slots, and asset-path collisions are
reported without absolute paths; an excessive problem ratio exits with code 1 (as in the A3 and A4 commands).
Mesh asset paths use the function in `assemble_world.py`, and the output is
validated by `tools/schemas/import_plan.schema.json` before atomic writing.
