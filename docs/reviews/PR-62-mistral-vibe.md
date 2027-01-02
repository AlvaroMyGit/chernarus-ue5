# Review of PR 62 (docs: ground mask contract) by Mistral Vibe

- **Reviewer:** Mistral Vibe, independent (not the author)
- **Reviewed commit:** `a3c3502`
- **Date:** 2027-01-02
- **Mode:** read-only; the patch was embedded in the prompt
- **Posted on GitHub:** not yet (this file is the record in the branch)

## Findings and the author's answers

| Finding | Author's answer |
|---|---|
| 1 The central mapping is asserted beyond the evidence | Partly fixed in 248e9ed: status is now 'measured and consistent, not proven'; added the evidence that R+G+B sums to 1 where position 0 is empty. |
| 2 Alpha evidence wording contradicts the percentages; a selected slot may be empty | Fixed in 248e9ed (wording matches the percentages; a slot may be empty and then gets no weight). |
| 3 How to use it is not a complete algorithm | Fixed in 248e9ed (fractions of 1, renormalise, empty-slot rule, alpha between labels). |
| 4 The editor instruction uses the wrong mosaic size (16,384 px) | Not taken: after the tile margin cut (PR 59) the mask mosaic is 15,360 px; the reviewer read the old figure. The text now says 15,360 px across. |
| 5 Evidence is narrower than the contract (position-0-filled cells) | Partly fixed in 248e9ed: position-0-empty cells are mentioned with one checked pattern; a full check is still open. |
| 6 Next falsification tests | Noted: full-resolution masks, joint distributions, a synthetic DXT calibration and controlled masks in the editor are the next checks (B10 step 2). |

## Full original text of the review

1. **The central channel mapping is asserted beyond the evidence.** The bullets show that empty positions can correspond to zero channels, but do not establish that nonzero R/G/B values are linear weights, that position 0 is exactly `1 - (R + G + B)`, or that alpha is a three-value label. They do not exclude a nonlinear/other encoding, smooth alpha blending, or material/mask-tile confounding. Because the measurements use compressed and downscaled images, source-mask semantics cannot be separated from DXT/resampling artifacts by the presented evidence. The later caveat about an extra layer replacing position 3 also undermines the unqualified “exactly one” statement.

2. **The alpha evidence contains literal contradictions and overclaims exclusivity.**
   - In `111010`, 51% + 40% leaves 9% unaccounted for by the named labels.
   - In `111001`, 65% + 25% + 2% leaves 8%.
   - In `111011`, 35% + 28% + 21% leaves 16%.
   
   Those remainders can agree with the later “8 to 16% other alpha values” statement, but they contradict the unqualified wording “only takes the values” and especially “only 255 and 0” while alpha 128 is reported at 2%. Thus “128 can only mean position 4 and 0 can only mean position 5” is too strong; at most, the clean label pixels support an association.
   
   Also, `111010` and `111011` have position 3 empty, yet alpha 255 is reported. Under the proposed table, that selects an empty slot. The document should say that one slot is selected but may be empty, and explain the fallback explicitly.

3. **“How to use it” is not a complete, consistent algorithm.** It does not say whether R/G/B are bytes or normalized values; if they are bytes, the formulas need division by 255. The empty-slot rule to give B to position 0 is an exception to the table’s position-0 formula and needs to be stated explicitly. Clamping position 0 at zero does not renormalize the other weights when their sum exceeds one. Finally, the recommendation to “blend between two labels” cannot be implemented by the singular `p3_slot` rule; no blending rule for intermediate alpha is given.

4. **The editor instruction uses the wrong mosaic size.** The patch says to use the “full 15,360 px mosaic.” The A9/A10 pipeline defines 32 × 32 tiles of 512 pixels, producing `ground_mask_16384.png` at 16,384 × 16,384 pixels. The value 15,360 is the world extent in metres, not the image width in pixels.

5. **The evidence scope is narrower than the universal contract.** The analysis is explicitly restricted to cells with position 0 filled, and the displayed multi-layer patterns all have positions 0, 1, and 2 filled. No shown evidence covers position-0-empty cells or every pattern. The mapping should be marked as a candidate/limited measurement until those cases and the editor behavior are checked.

6. **Next falsification tests:** inspect the full-resolution, pre-downscale masks for every pattern, including position-0-empty cases and away from tile/cell margins; analyze the joint distribution of material pattern, R, G, B, and alpha rather than marginal percentages; run synthetic known masks through the DXT/box-resampling path to calibrate artifacts; and render controlled masks in the editor with distinct layer textures and independently varied channel values, including empty selected slots and intermediate alpha.

**Verified from repository context**
- The pattern notation is correct: `111010` means positions 0, 1, 2, and 4; `111011` means 0, 1, 2, 4, and 5, with position 3 empty.
- The cell schema pads missing layer entries to six positions with `null`.
- The full A10 mask is 16,384 pixels across; mask downsampling filters channels independently.
- No local paths, email addresses, personal names, or proprietary payloads appear in the patch; the agent-owner label follows repository convention.

**Could not verify**
- All real-data counts, percentages, exact-zero claims, the 264/255 observation, R², cosine measurements, and the proposed compression/resampling explanation.
- Actual editor behavior and whether the proposed fallback and blending rules match the game.
- No real-data or editor tests were run during this read-only review.
