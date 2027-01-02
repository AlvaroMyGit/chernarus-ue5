# 02_blender_convert: batch p3d to FBX

This directory contains the geometry-only A3 converter. It reads placement
shards, resolves models in BankRev-style unpacked archives, and runs headless
Blender with the DayZ Object Builder add-on. It does not convert textures,
collision/shadow LODs, or proxies into separate models.

## Commands

Run from `tools/` with the project Python environment:

```bash
uv run python 02_blender_convert/blender_cli.py list \
  --shard-dir ../staging/placements --output ../staging/models_list.json
```

The list command validates both the index and every shard named by it. Its JSON
output has `schema_version`, `object_count`, `model_count`, and a `models` array
of `{model, object_count}` rows sorted by model path. `--dry-run` performs the
same validation without writing.

Conversion uses a separate Blender process for each chunk:

```bash
uv run python 02_blender_convert/blender_cli.py convert \
  --models ../staging/models_list.json \
  --unpacked-root ../raw_data/unpacked \
  --out-dir ../staging/models \
  --blender-cmd blender \
  --addon-scripts ../external/dzob/blender_scripts \
  --chunk-size 50 --dry-run
```

Remove `--dry-run` for a real run. `--only MODEL_PATH ...` restricts the run to
named models, `--limit N` restricts the selected prefix, and `--force` ignores
valid cache entries. The manifest contains the selected rows in input-list
order; filters therefore produce a filtered manifest rather than inventing
statuses for unselected models. Unselected rows are not retained in that
manifest, so a later unfiltered run can reconvert them.

The output directory may contain only `.gitkeep` and files owned by this tool:
`models_manifest.json`, `conversion_summary.json`, the marker
`.blender_convert.json`, FBX files below `fbx/`, and chunk JSON below
`.blender_convert_work/`. A foreign file is refused, including during a dry
run. The output cannot be the unpacked root or one of its descendants. Chunk
files contain relative source and FBX paths; the manifest never contains an
absolute source or output path.

## Conversion and cache contract

The Blender script enables `DZObjectBuilder` with
`bpy.ops.preferences.addon_enable(module="DZObjectBuilder")`, imports with
`first_lod_only=True`, deletes the startup scene, and resets the scene between
models. It exports only mesh objects whose names do not start with `proxy`.
The -90 degree Z rotation is baked into mesh data before the default FBX export
with `global_scale = 1.0`.

FBX names are lower-case, use `/` separators, and replace `.p3d` with `.fbx`
below `fbx/`. Case/separator collisions and file/directory collisions are
errors. A cache hit requires an existing FBX and a manifest entry whose source
size, source SHA-256, and `TOOL_VERSION` all match. Changed source content or a
tool-version change is a miss. Missing sources become `missing` rows; import,
mesh, export, and chunk failures become `failed` rows with messages and do not
stop later models or chunks. If Blender exits nonzero after writing valid
per-model results, those results are retained; only models with no result get
the `blender exited with code N` failure.

`models_manifest.json` has schema version 1 and one row per selected model.
`conversion_summary.json` contains the run counts and exit decision. The
failure ratio is `(failed + missing) / selected models`; exit code 1 is used
when it exceeds `--max-failure-ratio`, while the manifest and summary are still
written. Input/usage errors return 2 with one stderr line.

The pure helpers in `convert_blender.py` and `paths.py` do not import Blender,
so axis math, naming, resolver behavior, caching, and subprocess recovery can
be tested without Blender or game files.

## Model origin

A binarized p3d stores its vertices minus the model's bounding centre, and the
Object Builder add-on adds that centre back on import. Placement positions refer
to the centred frame, so the converter subtracts the centre again (before the axis
rotation) and records it as `bounding_center_dayz` in the manifest. A model whose
centre cannot be read is marked `failed`, and so is one whose first LOD has no
vertices (three tents on the Cherno tile). See `docs/contracts/mesh_axes.md`.

Measured on the Cherno tile: 700 of 703 models convert; 88% of all placed objects
have their lowest point within 2 m of the terrain (67% without the centre rule).
