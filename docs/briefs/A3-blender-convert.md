# Brief A3: batch model conversion (p3d to FBX)

Owner: Mistral Vibe. Reviewer: Claude. Tech lead: Claude.

- Branch: `vibe/blender-convert-dbc11f`, cut from the brief's branch
  `claude/a3-c2-briefs` (stacked on the PR that adds this brief). Record the
  base SHA in the PR.
- Read first: `AGENTS.md`, `COLLABORATION.md`, `docs/WORKPLAN.md`,
  `docs/spikes/p3d-route.md`, `docs/contracts/mesh_axes.md`,
  `docs/spikes/b2/convert_p3d_spike.py` (the working single-model version).

You cannot run commands, Blender, or the game files. Claude runs your tests and
the real conversion and reports the numbers. So write code that is easy to test
without Blender, and put the numbers below in your tests.

## Goal

Turn the models that the Cherno tile uses into FBX files that satisfy the mesh
axis contract, with a manifest that says what came out of each one. Textures and
materials are **not** part of this slice (A4). Geometry, UVs and material slot
names only.

## Owned files

- `tools/02_blender_convert/**` (code and a README)
- `tools/schemas/models_list.schema.json`, `tools/schemas/models_manifest.schema.json`
- `tools/tests/test_blender_convert.py`

Do not touch anything else. In particular not `tools/pyproject.toml` (this slice
needs no new dependency; if you think it does, stop and say so in the PR),
`tools/01_extract/**`, `tools/03_coord_transform/**`, `docs/**`, or the WORKPLAN.

## Inputs (what the real files look like)

**Shard folder** (output of slice A1), e.g. for the Cherno tile, 9 shards:

- `shards_index.json`: `{"schema_version": 2, "tile": "chernogorsk_1km",
  "objects_in": 23126, "objects_out": 23126, "shard_count": 9, "shards": [...],
  "out_of_world": [], "out_of_world_objects": 0}`. Each entry of `shards` is
  `{"file": "shard_04_12.json", "row": 4, "col": 12, "object_count": 1725,
  "bounds_ue_cm": {"x_min": ..., "x_max": ..., "y_min": ..., "y_max": ...}}`.
- `shard_RR_CC.json`: `{"schema_version": 2, "tile": ..., "shard": {"row": 5,
  "col": 13, "size_m": 480.0}, "objects": [...]}`. Each object has `id`,
  `type` (a model path such as `dz\plants\tree\t_piceaabies_3f.p3d`, lower case,
  backslashes), `position`, `orientation_ue5`, `scale`.

**Measured on the real Cherno tile** (use these as test expectations):

| Fact | Value |
|---|---|
| objects | 23,126 |
| distinct `type` values, compared with letter case ignored | 703 (same 703 when case is kept) |
| models used by exactly one object | 140 |
| most used | `dz\plants\tree\t_piceaabies_3f.p3d`, 911 objects |
| models under `dz\structures\` | 551 (14,061 objects) |
| models under `dz\plants\` | 126 (8,536 objects) |
| models under `dz\structures_bliss\` | 11 (432 objects) |
| models under `dz\rocks\` | 8 (64 objects) |
| models under `dz\water\` | 7 (33 objects) |

**Unpacked archives.** Claude unpacks the `.pbo` files with BankRev into one
folder. Measured layout, after unpacking all 26 archives the Cherno tile needs into one
folder `<root>` (archive `structures_residential.pbo` as the example):

    <root>/structures_residential.txt
    <root>/structures_residential/sheds/shed_m1.p3d
    <root>/structures_residential/config.bin

(`-f <root>` given to BankRev for every archive). The resolver must find the
`.txt` files at any depth, because other layouts also occur.

The `.txt` holds the archive header. Its first line is the prefix:

    prefix=DZ\structures\residential\
    product=dayz
    version=128303

So the file for `dz\structures\residential\sheds\shed_m1.p3d` is the prefix's
folder plus `sheds\shed_m1.p3d`. Other archives may be laid out differently;
write the resolver to need only "a `.txt` with a `prefix=` line, and a folder
with the same name as that `.txt` next to it". Compare prefixes and paths with
letter case ignored, and treat `\` and `/` alike. Use the longest matching
prefix. A model whose prefix is not found is reported as `missing`, not as an
error that stops the run.

## Deliverables

### 1. `model_list.py` and the `list` command

`blender_cli.py list --shard-dir DIR --output models_list.json [--dry-run]`

Reads the index and every shard it names, and writes the distinct model paths
with the number of objects that use each, sorted by path. Validate with pydantic
before writing and ship `models_list.schema.json`. Refuse a `schema_version`
other than 2, a shard named by the index that does not exist, and an object
count that differs from the index. One error line on stderr and exit code 2,
never a traceback. Write atomically and leave other files in the output folder
alone. The result must be identical on a second run.

### 2. `resolve.py`

Builds the prefix map from an unpacked root and resolves a model path to a file
as described above. Pure Python, no Blender.

### 3. `convert_blender.py` (runs inside Blender)

Started as `blender --background --factory-startup --python convert_blender.py
-- <arguments>`. Follow `docs/spikes/b2/convert_p3d_spike.py`, and keep its
rules:

- delete the startup scene's objects first (it has a cube);
- enable the add-on with `bpy.ops.preferences.addon_enable(module="DZObjectBuilder")`
  (never `register()`), import with `bpy.ops.dzob.import_p3d(filepath=...,
  first_lod_only=True)`;
- export only objects of type `MESH` whose name does not start with `proxy`;
  count the proxies and keep their names in the manifest (as strings);
- **undo the add-on's bounding-centre shift** (new rule, see "Model origin" in
  `docs/contracts/mesh_axes.md`): read the model's bounding centre `c` with
  `from DZObjectBuilder.io.data_p3d_odol import ODOL_File` and
  `with open(path, "rb") as f: c = ODOL_File.read(f).bounding_center` (after the
  add-on is enabled). `c` is in the DayZ frame (x east, y up, z north). The add-on
  has added `c` to every vertex, so subtract it again: in Blender's frame
  `b = (px, pz, py)` subtract `(c.x, c.z, c.y)` from every vertex of every
  exported mesh. Do this **before** the rotation below. If `c` cannot be read,
  record the model as `failed`, never convert it without the shift;
- bake the rotation `Rotation(-pi/2, 4, "Z")` into each mesh's data, then export
  FBX with default axes and `global_scale = 1.0`. The contract gives the chain:
  the add-on stores `b = (px, pz, py)`, the bake gives `b' = (by, -bx, bz)`, and
  the default FBX export and UE import give `ue = (b'x, -b'y, b'z) = (pz, px,
  py)` metres, which UE shows times 100 as centimetres;
- one Blender process converts a chunk of models and resets the scene between
  them (delete all objects and purge orphan meshes), so that a crash costs one
  chunk, not the run;
- a model that fails to import, has no mesh, or raises: record it as `failed`
  with a short message and go on;
- one FBX per model under `<out>/fbx/`, named from the model path: lower case,
  `\` to `/`, `.p3d` to `.fbx`, so `dz\structures\residential\sheds\shed_m1.p3d`
  becomes `fbx/dz/structures/residential/sheds/shed_m1.fbx`. No two models may
  map to one file.

Keep `bpy` imports inside functions or behind `if __name__ == "__main__"`, so
the helper functions can be imported and tested without Blender. Put the math
(the bake, the bounds, the naming) in helpers that do not need `bpy`.

### 4. `blender_cli.py convert`

`blender_cli.py convert --models models_list.json --unpacked-root DIR --out-dir
DIR --blender-cmd PATH --addon-scripts DIR [--chunk-size 50] [--limit N]
[--only MODEL_PATH ...] [--force] [--dry-run] [--max-failure-ratio 0.05]`

- Starts Blender once per chunk as a subprocess with the environment variable
  `BLENDER_USER_SCRIPTS` set to `--addon-scripts`. If a chunk's process dies,
  mark the models of that chunk that have no result as `failed` (message
  "blender exited with code N") and continue with the next chunk.
- `--dry-run` resolves every model, prints the counts (to convert, cached,
  missing) and the Blender command it would run, starts nothing, writes nothing.
  It must show the real command (the existing `01_extract` dry run hides it; do
  not copy that).
- Cache: skip a model when its FBX exists and the manifest entry's key matches.
  The key is the source file's size and SHA-256, plus this tool's own version
  string. `--force` converts again. A changed source or tool version is a miss.
- Refuse an `--out-dir` that holds files this tool did not write, except
  `.gitkeep`, and refuse one that is the unpacked root or inside it. Never write
  outside `--out-dir`. No absolute paths, user names or machine names in the
  manifest: store paths relative to the out dir or the unpacked root.
- Exit 0 when the failure ratio is at most `--max-failure-ratio`, exit 1 when it
  is above (the manifest and the summary are still written), exit 2 for a usage
  or input error with one error line.

### 5. `models_manifest.json` and its schema

Written to `<out-dir>/models_manifest.json`, validated by pydantic and shipped
as `models_manifest.schema.json`. One entry per model of the list, in list
order:

`model` (the path), `status` (`ok`, `failed`, `missing`), `fbx` (relative path
or null), `message` (null when ok), `lod` (name of the imported object group or
level, as the add-on reports it), `objects_exported`, `proxies_skipped` (count)
and `proxy_names` (list of strings), `vertex_count`, `triangle_count`,
`bounding_center_dayz` (`[x, y, z]`, metres, as read from the file), `bounds_ue_cm`
(`{"min": [x, y, z], "max": [x, y, z]}` of the **baked, centre-subtracted** vertices
times 100, in UE axes), `material_slots` (list of names), `source_size`,
`source_sha256`, `tool_version`. Top level: `schema_version` (1), counts of
each status, `blender_version`, `addon_version` if known, and the list.

## Acceptance checks

Tests you write (Claude runs them):

1. The naming rule: the `shed_m1` example above, case folding, a collision is an
   error.
2. The axis chain: for a few vertices `v_dayz` and a non-zero centre `c`, the
   centre subtraction, your baked rotation and then the documented FBX step give
   `100 * M * (v_dayz - c)` with
   `M = [[0,0,1],[1,0,0],[0,1,0]]`. Include a non-symmetric vertex so that a
   mirror or a swap fails.
3. `list` on a synthetic shard folder: counts, sorting, idempotent second run,
   each refusal above.
4. The resolver with two archives, mixed case, `/` and `\`, longest prefix, a
   missing model.
5. The cache: hit, miss on a changed source, miss on a changed tool version,
   `--force`.
6. `--dry-run` writes nothing and prints the Blender command.
7. Output-folder refusals and relative paths in the manifest.
8. A chunk whose Blender process exits non-zero (use a fake command that exits
   with an error) marks its models `failed` and the next chunk still runs.
9. Manifest and list validate against the shipped JSON schemas.

Real-data checks, run by Claude on the Cherno tile after your PR:

| Check | Expected |
|---|---|
| `list` | 703 models, 23,126 objects, folder counts as in the table above |
| `shed_m1` (`dz\structures\residential\sheds\shed_m1.p3d`) | 509 vertices; `bounding_center_dayz` (-0.194, 1.174, -0.348); bounds in UE cm X -140..170, Y -192..191, Z -199..238 (the values without the centre rule were X -175..135, Y -211..172, Z -82..355, and are wrong) |
| `t_piceaabies_3f` (`dz\plants\tree\t_piceaabies_3f.p3d`) | 8,082 vertices; `bounding_center_dayz` y about 12.24; centre-subtracted Z about -1461..+1447 cm |
| `city_firestation` (`dz\structures\residential\firedep\city_firestation.p3d`) | 33,277 vertices, 193 proxies skipped, `bounding_center_dayz` (0, 0, 0) |
| terrain check, 80 most-used models | Claude runs it: for models with `abs(c_y) > 1 m`, at least 27 of 32 have a median lowest point within 1.5 m of the ground (or the roots explanation above) |
| all 703 | at least 95 percent `ok`; every failure has a message |

If a real number differs, Claude stops and reports it to the human.

## Not in this slice

Materials and textures, collision and shadow LODs (keep only the visual LOD the
add-on imports first), proxies as separate models, UE import, and any change to
the mesh-axis contract. If the contract looks wrong to you, say so in the PR;
do not work around it in code.

## Hand-off

The PR uses `.github/PULL_REQUEST_TEMPLATE.md`, the title starts with `[Vibe]`,
it names the base PR and head SHA, and it lists what you could not verify. Do
not commit or push: Claude does that under your name.
