# Ground colour, layers and blend masks

`ground_cli.py` has three offline commands. Use a separate output directory for
each command; in particular, satellite and mask both use `ground_manifest.json`.
All paths in JSON manifests are relative game or output paths; no timestamps or
workstation paths are written.

## Layer textures and material usage

```bash
uv run python 06_ground/ground_cli.py layers \
  --unpacked-surfaces PATH --layers-dir PATH --out-dir PATH \
  --imagetopaa-cmd CMD --cfgconvert-cmd CMD --jobs 4
```

The command discovers every `p_*.rvmat` below `--layers-dir`, decodes it with
`CfgConvert`, and reads stages 3/4, 5/6, 7/8, 9/10 and 11/12 as normal/colour
pairs. It writes `ground_layers.json`, validated by
`tools/schemas/ground_layers.schema.json`. Each `lNN` entry contains the colour
and normal source and PNG paths, pixel dimensions, SHA-256 hashes, the three
`uvTransform` vectors (`aside`, `up`, `pos`), the surface name and the number of
materials using that id. Different texture pairs or tiling for one id are
reported as conflicts. Missing sources, decode failures and failed conversions
are reported in `missing_files`; conflicts or missing files make the command
return a nonzero status only after the manifest and cache have been written.

Decoded text and converted textures use a resumable cache keyed by source size
and SHA-256. `--force` ignores valid cache entries. `--dry-run` validates the
inputs and prints the `CfgConvert` plan without creating output. The internal
cache is `.ground_layers_cache.json` and decoded text lives below
`.ground_layers_work/` in the output directory.

## Cell material table

```bash
uv run python 06_ground/ground_cli.py cells \
  --terrain-manifest PATH --material-index PATH --out-dir PATH \
  [--layers-json PATH]
```

`cell_layers.json` contains a deterministic table of distinct parseable
materials, five layer positions per material (`null` for `n` or a missing
position), and the row-major 256 x 256 material-table index grid. Its header
records 60 m cells and the exact orientation `row 0 = south edge, column 0 =
west edge`; the A9 tile grid and cells-per-tile values are recorded too. Empty,
unparsable and out-of-range source indices are listed per cell as issues and
use `-1` in the JSON grid rather than being silently omitted. If
`--layers-json` is supplied, references to ids absent from that table are also
listed as `unknown_layer` issues.

`cell_layers.png` is a 256 x 256 16-bit greyscale preview. It is north-up (PNG
row 0 is north), while the JSON grid remains south-up. Invalid cells use 65535.
The schema is `tools/schemas/cell_layers.schema.json`. Small `--grid-size`,
`--a9-tile-grid` and `--cells-per-tile` overrides are available for synthetic
tests. `--dry-run` writes nothing.

## Satellite colour and RGBA masks

```bash
uv run python 06_ground/ground_cli.py mosaic \
  --layers-dir PATH --out-dir PATH --imagetopaa-cmd CMD \
  --kind satellite --orientation auto --jobs 4
```

Satellite tiles remain RGB. `auto` scores `none`, `flip-v`, `flip-h` and
`flip-vh` on a fixed sample of 64 tiles (or all tiles in a smaller synthetic
grid). The manifest records all four scores, the full-mosaic score and the ten
worst seams. A score above `--max-seam-ratio` fails the run. The orientation
statement is `north-up; column index = east; row 0 = north`.

For masks, use a separate output directory and an explicit fixed orientation:

```bash
uv run python 06_ground/ground_cli.py mosaic \
  --layers-dir PATH --out-dir PATH --imagetopaa-cmd CMD \
  --kind mask --orientation none --jobs 4
```

Mask tiles must convert to RGBA PNGs. `auto` is refused, and masks do not get a
seam check because their channels are not assumed to be smooth across tiles.
The outputs are `ground_mask_15360.png`, `ground_mask_7680.png` and
`ground_mask_3840.png`, all RGBA (see the tile margin below). Box downscaling filters each channel
independently, with no premultiplication. The manifest has `kind: mask`,
`channels: rgba_unmodified`, the requested orientation and no seam scores; it
uses schema version 2. Satellite manifests retain version 1 and their existing
RGB behavior. Both kinds use `ground_manifest.json`, validated by
`tools/schemas/ground_manifest.schema.json`.

The real satellite grid is 32 x 32 tiles of 512 pixels, covering 480 m per tile
(15,360 m in total). The real mask grid has the same dimensions. The large
image is assembled tile by tile; only edge measurements are retained between
satellite passes. The full-size PNG readback deliberately raises Pillow's
image-pixel limit for that file and restores it afterwards. The RGBA 15,360 px
image is about 944 MB (the RGB image is about 708 MB), so the same memory
budget applies and the decoded tiles are never all held at once.

Every real tile repeats a 16 px margin of each neighbour on all four sides, so only its central 480 px
are its own 480 m. `mosaic` cuts `--tile-margin` pixels (default 16 for 512 px tiles, otherwise 0) from
every side before stitching; the mosaic is therefore 15,360 px (1 px per metre) and the manifest records
`tile_margin_px`. `resample --input ... --output ... --size 8192` makes the power-of-two copy Unreal needs.
Changing the margin (or the tile size) on an existing output directory is refused: use a new directory.

Output filenames follow the actual dimensions when `--tile-size` and
`--grid-size` are used for synthetic tests. `--dry-run` validates discovery and
prints the conversion plan without creating output. `--force` ignores valid
cached tiles. Conversion failures are listed in the manifest and return a
nonzero status; no new mosaic is assembled with missing or invalid tiles.
Existing output folders are checked for foreign files and symlinks before
replacement.
