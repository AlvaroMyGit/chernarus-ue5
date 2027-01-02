# Brief A9: the island ground colour (satellite tiles to one mosaic)

Owner: Mistral Vibe. Reviewer: Claude (Antigravity on request). Tech lead: Claude.

- Branch: `vibe/ground-color-dbc11f`, cut from this brief's branch (`claude/a9-ground-brief`).
  Retarget to `main` when the brief PR is merged.
- Read first: `AGENTS.md`, `COLLABORATION.md`, `docs/WORKPLAN.md`, `tools/05_materials/paa_convert.py`
  and `tools/05_materials/material_common.py` (how a `.paa` is converted with an external
  `ImageToPAA` command, how the output path is checked, how a resumable cache works), and
  `tools/tests/test_materials.py` (how the converter is faked in tests).

You cannot run commands or the game tools. Claude runs your tests and the real run and reports the
numbers. Write code that is easy to test with small synthetic inputs.

## Goal

The Landscape of the island has no ground texture: it is a pale, flat colour. The game paints its
ground from **1,024 satellite colour tiles**, `s_III_JJJ_lco.paa` (III and JJJ from 000 to 031, a
32 by 32 grid), each 512 by 512 pixels and each covering 480 m by 480 m, so the whole island is
16,384 by 16,384 pixels at about 0.94 m per pixel. They are in the game's
`worlds_chernarusplus_data` package, already unpacked by Claude into a gitignored folder
(`<unpacked>/worlds_chernarusplus_data/layers`). This slice turns the 1,024 tiles into **one
north-up mosaic PNG** (plus two smaller copies for quick tests) and a manifest. Claude builds the
Unreal material from it (slice B10). Step 2 (later, not this slice) does the same for the 1,024
blend masks `m_III_JJJ_lca.paa` and the ground layer textures.

## What is already known (measured by Claude, do not re-derive)

- Tile `s_III_JJJ`: **III is the east index, counted from the west edge (0) to the east edge (31).
  JJJ is counted from the NORTH edge (0) to the south edge (31).** Taken from the ground material
  names (`p_12-27` is the 60 m cell column 96..103 and row 32..39 counted from the south, which is
  tile 12, 31 - 4), so tile `(I, J)` goes at pixel column `I * 512`, pixel row `J * 512` of a
  north-up image.
- Unknown: whether the pixels inside a tile are stored north-up or flipped, and whether the game
  stores them sRGB. The first is decided by the seam check below, the second is Claude's job.
- `ImageToPAA.exe <in.paa> <out.png>` converts a tile to a 512 x 512 RGBA PNG with a constant
  alpha of 255 (checked on one tile). Use the existing external command template mechanism of
  A4 (`--imagetopaa-cmd`), do not call the tool directly.

## Command

New folder `tools/06_ground/`, entry point `ground_cli.py`, one subcommand for now:

`ground_cli.py mosaic --layers-dir DIR --out-dir DIR --imagetopaa-cmd CMD [--kind satellite]
[--orientation auto|none|flip-v|flip-h|flip-vh] [--jobs N] [--force] [--dry-run]
[--max-seam-ratio X]`

1. **Discover** the tiles of the kind (`satellite` = `s_III_JJJ_lco.paa`; leave the kind a parameter
   with `mask` = `m_III_JJJ_lca.paa` as the only other value, wired but not the acceptance of this
   slice). Require the complete 32 x 32 set: any missing or duplicate tile is an error that names
   it. Names are matched case-insensitively. Files that do not fit the pattern are ignored.
2. **Convert** every tile to a PNG in `<out-dir>/tiles/` with the external command, in parallel
   (`--jobs`, default 4), with the same resumable cache as A4 (source size and sha256 decide a
   reuse; a PNG that is not a valid 512 x 512 image is converted again). Use the output path check
   of `material_common.safe_output_path`. A tile that fails to convert is recorded and the run
   fails at the end with the list (a mosaic with a hole is never written).
3. **Orientation.** The four candidates are the tile as it is, flipped vertically, flipped
   horizontally, both. `auto` picks the one whose **seams are best** (below) measured on the
   internal seams of 64 tiles chosen with a fixed seed; the other values force one. The chosen
   value and the score of each candidate go into the manifest. It is an error when even the best
   candidate is worse than `--max-seam-ratio` (default 1.6).
4. **Seam check.** For two tiles that touch, compare the row (or column) of pixels on each side of
   the border with each other: `seam` is their mean absolute difference over RGB, and `inner` the
   mean absolute difference between the last two rows (or columns) inside one tile. The score of a
   candidate is the mean of `seam / max(inner, 1)` over the seams checked. A correct stitch gives
   a ratio near 1; a wrong orientation gives a much larger one. Report the score for the full
   mosaic too (all 2 x 32 x 31 seams) and the 10 worst seams with their tile names.
5. **Mosaic.** Build the north-up image and write, under `<out-dir>`:
   - `ground_color_16384.png` (RGB, 16,384 x 16,384),
   - `ground_color_8192.png` and `ground_color_4096.png` (RGB, resampled with a box or Lanczos
     filter, say which),
   - `ground_manifest.json`, validated by a new `tools/schemas/ground_manifest.schema.json` and a
     pydantic model, with: schema version, kind, tile size in pixels (512), tile grid (32 x 32),
     metres per tile (480), world extent in metres (15,360), the orientation chosen and its seam
     scores, the orientation statement ("north-up; column index = east; row 0 = north"), the
     tool version, per output its size in pixels, bytes and sha256, and per tile its source file,
     size, sha256 and status (`ok` or `failed`).
   Write every file atomically (temporary file, then replace), refuse to overwrite a file that is
   not one of ours, and make the same inputs give the same manifest bytes (no timestamps).
6. **Memory.** The 16,384 px image is 805 MB as RGB. Build it with a peak under about 3 GB:
   paste tile by tile into one `Image.new("RGB", ...)`, or write it strip by strip; never hold the
   1,024 decoded tiles. Pillow refuses images above about 178 million pixels when it *opens* them
   (`Image.MAX_IMAGE_PIXELS`); this tool only creates and saves the big image, and any code that
   reopens it (a validity check, the downscale) must raise the limit deliberately, for that one
   file, and say so in a comment.
7. `--dry-run` discovers and validates the tile set, prints the plan and what it would write, and
   writes nothing.

## Tests

Synthetic only, invented names and generated images; fake the external converter the way the A4
tests do (a small script or function that writes a PNG). Cover: a full tiny grid (use a
parameter for the tile size and grid so tests can use 4 x 4 tiles of 8 x 8 pixels; the real
constants stay 32 x 32 x 512), tile placement (a tile with a known colour lands at the right
column and row), a missing and a duplicate tile, a failed conversion fails the run and writes no
mosaic, the cache reuses a converted tile and reconverts a broken one, each of the four
orientations (build tiles that are flipped on purpose from a smooth synthetic picture, and check
that `auto` picks the right one and that a random-noise set makes the seam check refuse), the
seam ratio on a smooth picture (near 1) and on a shuffled one (large), the downscaled outputs
have the right size, the manifest validates and is byte-identical on a second run, `--dry-run`
writes nothing, the output path check refuses an escape, and an unrelated existing file is not
overwritten. Keep the suite fast (no real-size images).

## Acceptance (Claude runs the real data)

1. All 1,024 tiles convert; the full-mosaic seam score is near 1 (the worst seams are listed and
   looked at); the orientation chosen is the one a look at the result confirms (the coast of the
   mosaic must match the coast of the heightmap; Claude overlays the two).
2. `ground_color_16384.png` is 16,384 x 16,384, the manifest validates, a second run is a cache
   hit with identical output.
3. Peak memory and time are reported. Nothing from the game (the tiles, the PNGs, the manifest of
   a real run) is committed: `staging/` is ignored.

## Do not

- Commit any game file or any PNG made from one.
- Touch `tools/05_materials` or the A3 code (import what you need; if something needs a change,
  say so in the PR and Claude decides).
- Decode the blend masks, the ground layer materials (`p_*.rvmat`) or the layer textures. That is
  step 2.
