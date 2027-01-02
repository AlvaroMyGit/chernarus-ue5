# Contract: the ground mask (which channel paints which layer)

Status: **measured**, not yet checked in the editor (B10 step 2 will do that).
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

In words: positions 0, 1 and 2 are mixed by their own weights, and exactly one of positions 3, 4 or 5 takes the
third slot at each pixel, chosen by alpha (which is a label, not a smooth weight).

## Evidence (all from the data, none from colours)

Cells with position 0 filled, grouped by which positions are filled ("111010" means positions 0, 1, 2 and 4):

- **R, G, B are exactly 0** when their position is empty: with only position 0 filled all three are 0 and A is
  255 (14,846 cells; every pixel). Position 1 empty gives R = 0, position 2 empty gives G = 0.
- **Alpha is 255 in 99.4 % of pixels of cells that have no position 4 or 5** (pattern 111100), and 100 % in the
  cells with only position 0.
- **Alpha only takes the values 255 and 128 in cells where position 4 is filled and position 5 is not**
  (pattern 111010: 51 % / 40 % of pixels, alpha 0 is 0.00 %), and **only 255 and 0 where position 5 is filled
  and position 4 is not** (pattern 111001: 65 % / 25 %, alpha 128 is 2 %, which is resampling between 255 and
  0). With both filled (111011) all three values occur (35 % / 28 % / 21 %). So 128 can only mean position 4
  and 0 can only mean position 5.
- **B is 0 wherever alpha is 255 and position 3 is empty**, and about 50 to 80 where alpha is 128 or 0 in the
  same cells. So blue is not tied to position 3: it carries the third slot's weight.
- About 8 to 16 % of pixels in those cells have other alpha values; they lie between the three labels and
  come from the 4 m per pixel box downscale and the DXT compression used for this analysis. Use the full
  15,360 px mosaic in the editor and snap alpha to the nearest label, or blend between two labels.

## What did not confirm it (so do not lean on colours)

Mixing the layers' average colours cannot reproduce the satellite picture, even with free weights for all 15
layers (R squared 0.55), so the satellite is a weak check. A direct colour test of the alpha labels gave no
signal (mean cosine of -0.11 for label 128 and +0.10 for label 0). The structure above does not depend on
colours. Verify in the editor with the real layer textures before relying on the tie-breaking details
(clamping, whether an extra layer fully replaces position 3 at its pixels).

## How to use it

`weight[p0] = 1 - R - G - B`, `weight[p1] = R`, `weight[p2] = G`, and for the third slot
`p3_slot = p3 if A is near 255, p4 if near 128, p5 if near 0` with `weight[p3_slot] = B`. Empty positions keep weight 0; if a chosen
slot is empty, give its weight to position 0. The per-cell layer ids come from `cell_layers.json`; the
tiling of each layer comes from `ground_layers.json`.
