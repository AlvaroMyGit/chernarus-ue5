# Brief A10: the ground layers (layer textures, the layer table per cell, the blend mask mosaic)

Owner: Mistral Vibe. Reviewer: Claude (Antigravity on request). Tech lead: Claude.

- Branch: `vibe/ground-layers-dbc11f`, cut from the A9 branch (`vibe/ground-color-dbc11f`, PR 50) and
  this brief, because it reuses `tools/06_ground`. Retarget to `main` when PR 50 is merged.
- Read first: `AGENTS.md`, `COLLABORATION.md`, `docs/WORKPLAN.md`, `docs/briefs/A9-ground-color.md`,
  `tools/06_ground/` (the A9 code and README), `tools/05_materials/texture_index.py` and
  `tools/05_materials/rvmat_parse.py` (how a binary `.rvmat` is turned into text with `CfgConvert` and
  parsed), `tools/05_materials/paa_convert.py`, and `tools/tests/test_ground.py`.

You cannot run commands or the game tools. Claude runs your tests and the real run and reports the
numbers. Write code that is easy to test with small synthetic inputs.

## Goal

A9 gave the island its ground **colour** (the satellite mosaic). Close up that is a blurry photo, so the
game also blends **ground layer textures** (grass, dirt, gravel, forest floor...) on top, controlled by a
per-tile **blend mask**. This slice turns all three inputs into plain, documented data. Claude decides
what the channels mean and builds the Unreal material from it (slice B10); you do not interpret the
mask channels, you only carry them through faithfully and record the layer table.

## What is already known (measured by Claude, do not re-derive)

- The unpacked inputs (Claude has done this, gitignored, under `staging/ground_unpacked/`):
  - `worlds_chernarusplus_data/.../layers/`: 1,024 masks `m_III_JJJ_lca.paa` (512 x 512 each, same grid
    and orientation as the A9 satellite tiles `s_III_JJJ_lco.paa`, 480 m per tile) and 7,192 binary
    `p_III-JJJ_<l..>.rvmat` ground materials, one per 60 m cell.
  - `surfaces/surfaces/data/terrain/`: the layer textures, `cp_<name>_ca.paa` (colour) and
    `cp_<name>_nopx.paa` (normal), plus one `cp_<name>.rvmat` per layer.
- The terrain manifest of the island is `staging/full_terrain/terrain_manifest.json` (key `materials`:
  7,193 strings, index 0 is the empty string, the others are `dz\worlds\chernarusplus\data\layers\p_....rvmat`)
  and `material_index.npy`, a 256 x 256 `uint16` grid `[row = north metres / 60, col = east metres / 60]`
  with **row 0 at the south edge** (the manifest says `south_up`). Tile `(I, J)` of A9 (`I` east index,
  `J` counted from the north edge) covers cell columns `8 I .. 8 I + 7` and cell rows
  `255 - 8 J - 7 .. 255 - 8 J` (south-up row numbers).
- A ground material name is `p_CCC-RRR_<a>_<b>_<c>_<d>_<e>_<f>` with up to six entries (measured on the island: 6,480 of the 7,192 names have six, none more), each `lNN`
  (NN from 00 to 14) or `n` (no layer); a few names have fewer entries. In the decoded text, Stage 0 is the
  satellite tile, Stage 1 the mask tile, Stage 2 a dummy, and then the layers come as pairs of stages
  (3/4, 5/6, 7/8, 9/10, 11/12, 13/14): the even one of a pair is the normal map (`..._nopx.paa`), the odd one the
  colour map (`..._ca.paa`), or an empty `texture=""` for `n`. The same `lNN` should always mean the same
  texture pair; the tool must **check** that and report any conflict. Each layer pair also has a `uvTransform`
  (`aside`, `up`, `pos`) that gives the tiling; carry it into the manifest.
- The mask tiles are RGBA with a real alpha channel. Claude has not yet decided which channel belongs to
  which layer position (the obvious guess does not hold); that is why the mask must be carried through
  unchanged, all four channels, and the position table must be complete.

## Three commands in `tools/06_ground/ground_cli.py` (add subcommands, keep `mosaic` unchanged)

1. `layers`: `--unpacked-surfaces DIR --layers-dir DIR --out-dir DIR --imagetopaa-cmd CMD --cfgconvert-cmd CMD`.
   - Decode every `p_*.rvmat` (use the same `CfgConvert` route as A4, with a cache; 7,192 files), collect
     for every `lNN` its colour and normal texture path and its tiling, and convert the needed
     `cp_*_ca.paa` and `cp_*_nopx.paa` to PNG (same resumable cache as A9).
   - Write `ground_layers.json`, validated by a schema `tools/schemas/ground_layers.schema.json` and a
     pydantic model: per layer id: colour file, normal file, size in pixels, sha256, tiling (the three
     uvTransform vectors), the surface name (`cp_grass`...), and how many materials use it. Plus a list of
     conflicts (an id that maps to two different texture pairs) and of missing files. A conflict or a
     missing file makes the run fail at the end, after everything else is written.
2. `cells`: `--terrain-manifest FILE --material-index FILE --out-dir DIR [--layers-json FILE]`.
   - For each of the 256 x 256 cells write its material name and its six layer ids (`null` for `n` or a
     missing position), in a compact JSON: `cell_layers.json` with a header (grid size, cell size 60 m,
     orientation statement "row 0 = south edge, column 0 = west edge"), a table of distinct materials
     (name, six ids) and the 256 x 256 grid of indices into that table (row-major, south-up, as in the
     source). Cells whose index is 0 (the empty string) or whose material name does not parse are listed,
     not hidden. Validate with a schema `tools/schemas/cell_layers.schema.json`.
   - Also write `cell_layers.png`: a 256 x 256 16-bit greyscale image of the material-table index per
     cell, north-up (row 0 = north), so Claude can look at it.
3. `mosaic --kind mask`: make the existing A9 `mosaic` work for masks. Differences from satellite: the PNG
   tiles are RGBA and stay RGBA (keep the alpha), the outputs are `ground_mask_16384.png`, `_8192.png` and
   `_4096.png` in RGBA, the orientation is **given** (`--orientation` must be one of the fixed values, not
   `auto`; the seam check is not applied, masks are not smooth across tiles) and recorded, and the
   manifest says `kind: mask` and that the channels are unmodified. Downscaling keeps all four channels
   (a box filter on each channel, premultiplication off). The 16,384 x 16,384 RGBA image is 1.07 GB: the
   memory note of A9 applies and must be kept.

## Tests

Synthetic only (invented names, generated images and tiny rvmat text files; do not put any game text in
the tests). Fake `CfgConvert` and `ImageToPAA` the way the A4 and A9 tests do. Cover: layer table with two
materials that agree, with a conflict (fails at the end, files still written), with a missing texture;
the uvTransform tiling is carried; `cells` orientation (a cell at a known south-up row lands in the
right tile of the A9 grid, and the PNG is north-up), `n` and missing entries, an empty and an unparsable
material name are listed; `mosaic --kind mask` keeps the alpha channel and all four channels exactly
(build tiles with distinct values per channel and compare pixels after the mosaic and after the downscale),
refuses `auto`, is byte-identical on a second run, `--dry-run` writes nothing. Keep the suite fast.

## Acceptance (Claude runs the real data)

1. `layers`: every material of the island decodes; the layer table has at most 15 ids (`l00` to `l14`) and
   no conflict; every needed texture converts. The numbers (ids, textures, sizes) are reported.
2. `cells`: the grid matches `material_index.npy` cell for cell (Claude compares), the distinct material
   count is as expected (7,192 or fewer), and the PNG looks like Chernarus.
3. `mosaic --kind mask`: 1,024 tiles, 16,384 px, RGBA; Claude compares a tile and a cell against the source.
4. Nothing from the game is committed (`staging/` is ignored).

## Do not

- Decide which mask channel belongs to which layer, or build any blend. That is B10.
- Touch `tools/05_materials` (import what you need; if something must change, say so in the PR).
- Commit game files or PNGs made from them.
