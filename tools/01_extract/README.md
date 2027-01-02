# 01_extract: placements, terrain and Landscape export

CLI wrappers for the offline extraction pipeline. Binary `.pbo` / `.wrp`
payloads remain external inputs. The `unpack` and `heightmap` commands build
commands for external tools (e.g. Mikero's Tools); `wrp-placements` and
reader-based `heightmap` exports delegate OPRW parsing to the MIT-licensed
`dayz-wrp-reader` project and write only structured data. Binary payloads are
never printed into LLM context.

## Commands

Run everything from `tools/`, with `uv`. The data folders are one level up, so
their paths start with `../`:

You need two things besides this repository:

- `chernarusplus.wrp`, the map file, unpacked from your own DayZ installation
  into `raw_data/`;
- a checkout of [dayz-wrp-reader](https://github.com/DevilinJake/dayz-wrp-reader)
  (MIT), which reads that file. It is not part of this repository. Replace
  `/path/to/dayz-wrp-reader` below with its folder.

The commands are written for bash. `cmd.exe` does not understand the single
quotes or the `\` at the line ends.

```bash
# 1. Dump the object placements of the Cherno tile from the map file (OPRW v32)
uv run python 01_extract/extract.py wrp-placements \
  --wrp ../raw_data/chernarusplus.wrp \
  --output ../raw_data/raw_chernogorsk_placements.json \
  --reader-path /path/to/dayz-wrp-reader \
  --bbox 5760.63 2219.69 6760.63 3219.69

# 2. Convert that dump to a validated UE5 manifest (DayZ m -> UE5 cm).
#    Add --dry-run to any command to preview it without writing.
uv run python 01_extract/extract.py placements \
  --input ../raw_data/raw_chernogorsk_placements.json \
  --output ../staging/chernogorsk_placements.json \
  --tile chernogorsk_1km

# 3. Export the heightmap and index maps of the same tile
uv run python 01_extract/extract.py heightmap \
  --wrp ../raw_data/chernarusplus.wrp \
  --output ../staging/chernogorsk_terrain \
  --reader-path /path/to/dayz-wrp-reader \
  --tile chernogorsk_1km

# A manual area instead of a named tile
uv run python 01_extract/extract.py placements \
  --input ../raw_data/raw_chernogorsk_placements.json \
  --output ../staging/placements.json \
  --bbox 6000 2500 6500 3000 --sandbox

# Compute a 1 km x 1 km bbox around a measured landmark
uv run python 01_extract/extract.py tile-bbox --center 6260.63 2719.69

# Unpack a .pbo archive with an external tool
uv run python 01_extract/extract.py unpack \
  --pbo ../raw_data/example.pbo --output ../raw_data/example \
  --extractor-cmd 'PboExtract {input} {output}' --dry-run

# Export a heightmap with an external tool instead of the reader
uv run python 01_extract/extract.py heightmap \
  --wrp ../raw_data/example.wrp --output ../staging/example \
  --extractor-cmd '<wrp-tool> {input} {output}' --dry-run
```

External tools are started through `--extractor-cmd`, a command template with
`{input}` and `{output}`. Without it, `unpack` looks for Mikero's `pboExtract`.
`BankRev` from DayZ Tools takes the output first (this combination has not been
run yet):

```bash
uv run python 01_extract/extract.py unpack \
  --pbo ../raw_data/example.pbo --output ../raw_data/example \
  --extractor-cmd '"C:/path/to/DayZ Tools/Bin/PboUtils/BankRev.exe" -f {output} {input}'
```

Use forward slashes and inner quotes as shown: backslashes in an unquoted path
are lost. For now, a dry run with an external tool does not show the full
command it would run.

## Island census

`census` makes one streaming pass over a WRP and writes one small JSON report;
it never writes per-object placements. Use the same reader and spatial options
as `wrp-placements`:

```bash
uv run python 01_extract/extract.py census \
  --wrp PATH --reader-path PATH --output census.json \
  --models-manifest PATH --unpacked-root DIR --tile NAME
```

The optional manifest supplies each model's conversion status; models not in it
are `absent`. With `--unpacked-root`, the A3 resolver also records whether each
model resolves. `--cell-size` defaults to the 480 m A1 shard size, and `--bbox`
or `--tile` can restrict a sandbox run. The report contains summary transform
statistics, model/group/category counts, unresolved categories, cell percentiles
and busiest cells, and the most frequent models. It is validated before writing
and contains no absolute paths or timestamps. `--dry-run` validates the inputs
and prints the plan without writing; `--force` bypasses the output cache.

`--models-list FILE` additionally writes the A3 `ModelsList` format, with one
row per distinct model and deterministic path ordering. The list-only filters
can be combined and repeated where applicable:

- `--list-group NAME` selects `vegetation`, `roads`, `rocks`, `structures` or
  `other`; repeat it for several groups.
- `--list-status STATUS` selects `ok`, `failed` or `absent` and requires
  `--models-manifest`; repeat it for several statuses.
- `--list-resolvable-only` requires `--unpacked-root` and keeps only models the
  A3 resolver can find there.
- `--list-limit N` keeps the N selected models with the most objects, breaking
  ties by path. The written rows remain sorted by model path.

These filters do not change the report, which still covers every model in the
selected spatial slice. An empty selection writes a valid empty list and sets
`models_list_empty` in the printed summary. The version 2 report also includes
`asset_path_collisions`, `invalid_asset_names` and `other_objects` for checking
Unreal mesh paths before conversion.

## Flags

- `--bbox minX minZ maxX maxZ` — spatial filter in DayZ meters (X east, Z north).
  `wrp-placements` applies it while streaming the dump; `placements` applies it
  during conversion; reader-based `heightmap` crops all overlapping grid cells.
  For a sandbox run, use the measured tile bbox in each applicable step.
- `--reader-path PATH` — path to a `dayz-wrp-reader` checkout for `wrp-placements`
  or reader-based `heightmap`. Without it, the reader must be importable on
  `PYTHONPATH`; reader-based terrain options in the CLI require the explicit flag.
- `--sandbox` — label the output tile `1km_sandbox`; requires `--bbox` or `--tile`
  (also supported by reader-based `heightmap`).
- `--tile NAME` — use a named preset from `sandbox_tiles.json` (label and bbox)
  for placements or reader-based terrain export.
- `--tiles-file PATH` — override the bundled tile presets file
- `--dry-run` — print the plan, write nothing
- `--force` — ignore the hash/mtime cache
- `--shard-dir DIR` — `placements` writes version 2 UE5 shard JSON files and
  `shards_index.json` instead of one `--output` file. Shard assignment uses the
  original DayZ position and the configured 480 m grid.
- `--stats-only` — `wrp-placements` collects counts without writing a JSON dump;
  it can be combined with `--dry-run` for a read-only full-map statistic.

### Tile presets

`sandbox_tiles.json` defines named 1 km × 1 km slices. A tile's `bbox` stays
`null` until it has been measured against known landmarks — the CLI then
requires an explicit `--bbox` rather than guessing coordinates. An explicit
`--bbox` always overrides the preset's stored bbox. Measure and fill in presets
before full-map runs (see "Before full-map runs" below).

Both bundled presets are measured: `chernogorsk_1km` is centered on the
Cherno firehouse (DayZ X 6260.63, Z 2719.69) and `elektrozavodsk_1km` on the
Elektro firehouse (DayZ X 10266.56, Z 2175.00). Use `tile-bbox --center X Z`
to derive a bbox for any other landmark; paste the printed `bbox` into
`sandbox_tiles.json`.

Outputs are cached in `.extract_cache.json` next to the output: unchanged
sources (mtime+size, falling back to SHA-256) are skipped so batch runs are
idempotent and resumable.

## Terrain and splatmap output

Reader-based `heightmap` writes these files into the output directory:

- `heightmap.npy` — float32 elevations in meters, south-up `[row=z/cell, col=x/cell]`.
- `heightmap.png` — 16-bit, north-up grayscale **preview** (not for UE import).
  It uses the fixed global encoding from `03_coord_transform/config.py`
  (`elevation_m = png_min_m + value * png_scale_m`, currently -512 m and 1/64 m),
  so it no longer depends on the crop and tiles share one scale. Elevations
  outside ±512 m raise instead of clipping. Exports made before this change
  (manifest `schema_version` 1) need `--force` to refresh.
- `surface_index.*`, `material_index.*`, `geography.*`, and `sound_map.*` — NPY
  source grids plus lossless 16-bit, north-up index/mask PNGs.
- `terrain_manifest.json` — validated pydantic metadata, including requested and
  actual crop bounds, grid shapes, source hash, material names, and orientation.

The index maps describe WRP surface/material/geography data; they are not the
satellite `.paa` textures themselves. Satellite texture extraction/conversion is
a Phase 2 task. NPY grids remain south-up so their row/column indices match the
WRP; PNGs are flipped north-up for image consumers.

## UE5 Landscape export

`landscape` turns a `heightmap` export into a native-resolution window that UE5
can import without resampling. It reads only `heightmap.npy` and
`terrain_manifest.json` (no WRP reader needed):

```bash
# 1. Export a crop big enough for a 253x253-vertex window (1890 m at 7.5 m cells).
#    If the crop is too small, `landscape` prints the exact bbox to use.
uv run python 01_extract/extract.py heightmap \
  --wrp ../raw_data/chernarusplus.wrp --output ../staging/chernogorsk_terrain \
  --reader-path /path/to/dayz-wrp-reader --bbox 5317.5 1777.5 7215 3675 --sandbox --force

# 2. Window centered on the Cherno firehouse preset (or --center X Z)
uv run python 01_extract/extract.py landscape \
  --terrain-dir ../staging/chernogorsk_terrain \
  --output ../staging/chernogorsk_landscape --tile chernogorsk_1km --size 253
```

Outputs: `landscape_heightmap.r16` (little-endian uint16) and `.png`, plus
`landscape_manifest.json` (validated by `LandscapeManifest`) with the actor
location, scale and expected center position for in-editor checks.

- **Orientation:** the image is the transpose of the NPY, so image row = east
  (+Y_UE) and column = north (+X_UE). No flip needed on import.
- **Encoding:** `z_cm = (value - 32768) / 128 * ZScale`, with ZScale fixed at
  `LANDSCAPE_Z_SCALE` (250, encoding `ue-landscape-z250-mid32768-v2`: -640 m to +640 m, 1.95 cm steps). Sea level is value 32768, so the actor Z equals
  `LANDSCAPE_ORIGIN_OFFSET_Z`.
- **Size:** `--size` must be a valid Landscape vertex count (127, 253, 505,
  1009, 2017, 2080, 4033). **Whole map:** export the terrain without `--bbox`, then pass
  `--full-map` (no `--size`, `--center` or `--tile`): the 2048 x 2048 samples become a
  2080 vertex Landscape (33 components) at the native 7.5 m, with the last row and
  column repeated on the north and east edges. In the editor, `Content/Python/build_full_terrain.py`
  turns that folder into a saved World Partition level.
- **Placement:** the actor location comes from the window's absolute DayZ origin
  (the crop snaps to the 7.5 m grid, so the preset bbox is not used). XY scale is
  `cell_size_m * 100` (750).
- **Sample position:** samples sit on grid nodes: `[r, c]` is at `x = c * cell`,
  `z = r * cell`. Checked against the game's own data on the Cherno tile: the
  heights of 7,774 placed plants fit the terrain with a median spread of 4 cm
  this way, and of 23 cm or more when the grid is shifted by a quarter of a cell
  or more. `Content/Python/import_landscape.py` checks the import in the editor.

## Raw placements format

The `placements` input is the structured JSON dump of a `.wrp` (produced by
`wrp-placements` or your external WRP extractor):

```json
{
  "tile": "raw_elektrozavodsk",
  "objects": [
    {
      "id": "obj_0001",
      "type": "land_coastal_tower",
      "position": [100.0, 5.0, 200.0],
      "orientation_dayz": [1, 0, 0, 0, 1, 0, 0, 0, 1],
      "scale": [1.0, 1.0, 1.0]
    }
  ]
}
```

- `position`: DayZ meters `[x_east, y_elevation, z_north]`
- `orientation_dayz`: row-major 3x3 rotation matrix (defaults to identity). The
  dumper normalizes each WRP axis row and stores its length in `scale`; a
  degenerate zero-axis record uses identity rotation and zero scale.

The output manifest uses UE5 centimeters and a basis-remapped orientation
matrix (`R_ue = M * R_dayz * M^T`); positions come from
`tools/03_coord_transform/config.py`. Output is validated by pydantic models
and conforms to `tools/schemas/placements.schema.json`.

## Sharded placements and read-only statistics

```bash
# Preview shard counts without creating the output directory.
uv run python 01_extract/extract.py placements \
  --input ../raw_data/raw_chernogorsk_placements.json \
  --shard-dir ../staging/chernogorsk_shards --tile chernogorsk_1km --dry-run

# Write validated UE5 shards and their index.
uv run python 01_extract/extract.py placements \
  --input ../raw_data/raw_chernogorsk_placements.json \
  --shard-dir ../staging/chernogorsk_shards --tile chernogorsk_1km

# Full-map counts, with no placements JSON or cache output.
uv run python 01_extract/extract.py wrp-placements \
  --wrp ../raw_data/chernarusplus.wrp --stats-only --dry-run \
  --reader-path /path/to/dayz-wrp-reader
```

Each `shard_<row>_<col>.json` has `schema_version: 2`, optional shard metadata
(`row`, `col`, `size_m`), and the usual UE5 `objects` array. `shards_index.json`
has its own version 2 schema, per-shard object counts and UE5 XY bounds, totals,
and an `out_of_world` list plus `out_of_world_objects` count. Out-of-range shard
indices are retained rather than clamped. Shard mode streams the raw input and
validates one shard at a time; `--dry-run` computes the same totals without
writing files.

A negative determinant is normalized by negating orientation row 0 and
`scale[0]`, preserving the original transform while retaining the mirror in the
scale. UE5 scale components use `config.scale_dayz_to_ue5` and may be negative.

## Before full-map runs

1. Verify transforms against known landmarks in the 1 km × 1 km sandbox tile.
2. Build UE rotations from the matrix rows as `docs/contracts/mesh_axes.md`
   describes. Never negate Euler angles by hand.
3. Keep all test runs behind `--sandbox` / `--bbox` / `--dry-run`.
