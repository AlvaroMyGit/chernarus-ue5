# Ground colour mosaic

`ground_cli.py` converts a complete tile grid with the external `ImageToPAA`
command and writes one north-up RGB mosaic, two box-resampled copies, and a
validated manifest. Tile column `I` is east and row `J` starts at the north
edge. The real satellite grid is 32 x 32 tiles of 512 pixels, covering 480 m
per tile (15,360 m in total).

```bash
uv run python 06_ground/ground_cli.py mosaic \
  --layers-dir PATH --out-dir PATH --imagetopaa-cmd CMD \
  --kind satellite --orientation auto --jobs 4
```

Use `--dry-run` to validate discovery and print the conversion plan without
creating output. `--force` ignores valid cached tiles. The cache uses source
size and SHA-256; a missing, broken, or wrong-sized PNG is converted again.
Conversion failures are listed in the manifest and return a nonzero status;
no new mosaic is assembled with missing tiles.

`auto` scores `none`, `flip-v`, `flip-h`, and `flip-vh` on a fixed sample of
64 tiles (or all tiles in a smaller synthetic grid). The manifest records all
four scores, the full-mosaic score, and the ten worst seams. A score above
`--max-seam-ratio` fails the run. The orientation statement in the manifest is
`north-up; column index = east; row 0 = north`.

The real outputs are `ground_color_16384.png`, `ground_color_8192.png`, and
`ground_color_4096.png`. Output filenames follow the actual dimensions when
`--tile-size` and `--grid-size` are used for synthetic tests. The large image
is assembled tile by tile; only edge measurements are retained between
passes. The full-size PNG readback deliberately raises Pillow's image-pixel
limit for that file and restores it afterwards.

The manifest contains no timestamps or absolute paths. Existing output
folders are checked for foreign files and symlinks before replacement. The
`mask` kind is wired for the later blend-mask slice, but only satellite ground
colour is accepted by this slice's real-data workflow.
