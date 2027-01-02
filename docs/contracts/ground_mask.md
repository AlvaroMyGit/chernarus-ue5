# Contract: the ground mask (which channel paints which layer)

Status: **measured and consistent, not proven**: it rests on statistics of compressed, downscaled masks (DXT, box
reduction) and has not been checked in the editor (B10 step 2 does that). Treat it as the working model.
Owner: Claude. Data: the mask mosaic of A10 cut of its tile margin (PR 59) and the cell table of A10
(`cell_layers.json`: for each 60 m cell, its terrain material and the material's six layer positions).

## What a terrain material has

Every ground material (`TerrainX` shader, 7,192 of them) lists **six layer positions** 0 to 5; each holds a layer id
(`l00` to `l14`) or is empty. One RGBA mask picture (stage 1 of the material) says, per pixel, how the layers
are mixed. Four channels for six positions, so some channels do double duty.

## The mapping

| Mask value | Meaning |
|---|---|
| **R** | weight of position 1 |
| **G** | weight of position 2 |
| **B** | weight of the *third slot*; which layer that is depends on **A** (below) |
| **A** | selector for the third slot: **255** means position 3, **128** means position 4, **0** means position 5 |
| remainder | position 0 gets `1 - (R + G + B)` (clamp at 0; R+G+B is up to 264 or so of 255 because of DXT compression noise) |

In words: positions 0, 1 and 2 are mixed by their own weights, and one of positions 3, 4 or 5 takes the third
slot at each pixel, chosen by alpha (which behaves like a label, not a smooth weight). The chosen position may be
empty in that cell (for example alpha 255 selects position 3 in cells that have none); B is then 0 in the data, and
if it were not, its weight goes to position 0. R, G and B are read as fractions of 1 (bytes divided by 255).

## Evidence (all from the data, none from colours)

Cells with position 0 filled, grouped by which positions are filled ("111010" means positions 0, 1, 2 and 4):

- **R, G, B are exactly 0** when their position is empty: with only position 0 filled all three are 0 and A is
  255 (14,846 cells; every pixel). Position 1 empty gives R = 0, position 2 empty gives G = 0.
- **R, G and B add up to about 1 when position 0 is empty**: in the 1,994 cells of pattern 011000 the means are
  R 0.73, G 0.27, B 0.00 (sum 1.00), so the weights are fractions that sum to 1 and position 0 is the
  rest. (4,013 cells, 6 %, have position 0 empty; this pattern is the one checked.)
- **Alpha is 255 in 99.4 % of pixels of cells that have no position 4 or 5** (pattern 111100), and 100 % in the
  cells with only position 0.
- **Alpha is almost entirely 255 and 128 in cells where position 4 is filled and position 5 is not** (pattern
  111010: 51 % / 40 % of pixels, alpha 0 is 0.00 %, the other 9 % lie between the labels), and **almost
  entirely 255 and 0 where position 5 is filled and position 4 is not** (pattern 111001: 65 % / 25 %, alpha 128
  is 2 %, plausibly resampling between 255 and 0, the other 8 % between labels). With both filled (111011) all
  three values occur (35 % / 28 % / 21 %, 16 % between). The simplest reading is that 128 belongs to
  position 4 and 0 to position 5. Only a full-resolution, uncompressed check or the editor can exclude a
  different encoding.
- **B is 0 wherever alpha is 255 and position 3 is empty**, and about 50 to 80 where alpha is 128 or 0 in the
  same cells. So blue is not tied to position 3: it carries the third slot's weight.
- About 8 to 16 % of pixels in those cells have other alpha values; they lie between the three labels and
  probably come from the 4 m per pixel box downscale and the DXT compression used for this analysis (not
  tested; see the next section). The mask mosaic is 15,360 px across, 1 px per metre. Use it at full size
  (or a power-of-two copy of it) in the editor and snap alpha to the nearest label, or blend between two labels.

## What did not confirm it (so do not lean on colours)

Mixing the layers' average colours cannot reproduce the satellite picture, even with free weights for all 15
layers (R squared 0.55), so the satellite is a weak check. A direct colour test of the alpha labels gave no
signal (mean cosine of -0.11 for label 128 and +0.10 for label 0). The structure above does not depend on
colours. Verify in the editor with the real layer textures before relying on the tie-breaking details
(clamping, whether an extra layer fully replaces position 3 at its pixels).

## How to use it

With R, G, B and A as fractions of 1: `weight[p1] = R`, `weight[p2] = G`, and for the third slot
`slot = p3 if A is near 1.0, p4 if near 0.5, p5 if near 0` with `weight[slot] = B`. Then `weight[p0] = 1 - R - G - B`,
clamped at 0. Empty positions have weight 0 and hand it to position 0 (this also covers a chosen slot that is
empty). Finally divide all weights by their sum so they add up to 1 (this absorbs compression noise and the
clamp). For alpha between two labels, blend the two slot choices by distance to the nearest labels, or snap; the
first material just snaps. The per-cell layer ids come from `cell_layers.json`; the
tiling of each layer comes from `ground_layers.json`.
