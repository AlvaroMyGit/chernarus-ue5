# Review of PR 59 (A9/A10 fix: cut the 16 px tile margin) by Mistral Vibe

- **Reviewer:** Mistral Vibe, independent (not the author)
- **Reviewed commit:** `f17e069`
- **Date:** 2027-01-02
- **Mode:** read-only; the patch was embedded in the prompt
- **Posted on GitHub:** not yet (this file is the record in the branch)

## Findings and the author's answers

| Finding | Author's answer |
|---|---|
| 1 High: direct Python calls use the wrong margin default | Fixed in a785cd4 (tile_margin=None means the real margin for real tiles). |
| 2 Medium: manifest contract changed without a schema-version bump | Not changed: the field is optional (absent means 0). Left to the owner, because WORKPLAN.md calls a schema change a contract change. |
| 3 Medium: changing the margin aborts instead of rebuilding | Kept by design, as for the tile size; the message now says to use a new output directory (a785cd4). |
| 4 Low: manifest does not enforce the margin geometry | Fixed in a785cd4. |
| 5 Low: documentation and comments still describe the old sizes | Fixed in a785cd4. |

## Full original text of the review

1. **High - direct Python calls use the wrong margin default.** `tools/06_ground/ground.py`, `run_mosaic`, declares `tile_margin: int = 0`, while `tools/06_ground/ground_cli.py` separately chooses `REAL_TILE_MARGIN` for 512 px tiles. Consequently, `ground.run_mosaic(...)` with its real defaults produces a 16,384 px mosaic and records `tile_margin_px: 0`, rather than the intended 15,360 px and margin 16. The CLI path is correct, but the Python entry point is inconsistent. The tests use synthetic 8 px tiles and do not cover this case.

2. **Medium - the manifest contract changed without the required schema-version bump.** `tools/06_ground/ground.py` retains `schema_version=2 if kind == "mask" else 1`, and `tools/schemas/ground_manifest.schema.json` still allows only versions 1 and 2 while adding `tile_margin_px`. `docs/WORKPLAN.md` explicitly states: “A schema change is a contract change: it needs a version bump and a note in the PR.” This applies even to an optional field, especially because existing consumers may reject additional properties. Additionally, `_write_manifest` always emits the new field through `model_dump`; an older satellite manifest without it is therefore rewritten with a different payload despite the nearby “byte-compatible” comment.

3. **Medium - changing the margin aborts instead of invalidating and rebuilding.** In `tools/06_ground/ground.py`, `_cache_hit` has no margin parameter, and `run_mosaic` rejects an existing manifest when `previous.tile_margin_px != tile_margin` with `ValueError("existing ground manifest describes different inputs")`. This runs before caching and is not bypassed by `--force`. Thus an existing output directory cannot be updated with a different margin. The cached PNGs are full, uncropped conversions, so they are valid for reuse with a new crop; the current code refuses the rerun rather than rebuilding the mosaic. No test covers changing the margin on an existing output.

4. **Low - the manifest and JSON Schema do not enforce the margin invariant enforced at runtime.** `GroundManifest` uses `tile_margin_px: int = Field(default=0, ge=0)`, and the schema uses only `"minimum": 0`. However, `_validate_dimensions` requires `tile_size - 2 * tile_margin >= 2`. A manifest with, for example, `tile_size_px=8` and `tile_margin_px=4` can pass both contract validators even though no valid mosaic can be built. The contract validation should enforce the same geometric constraint.

5. **Low - documentation and comments still describe the old mosaic dimensions.** `tools/06_ground/README.md` names `ground_mask_16384.png`, `ground_mask_8192.png`, and `ground_mask_4096.png`, and describes a 16,384 px RGBA image of about 1.07 GB and an RGB image of about 805 MB. The new real outputs are 15,360, 7,680, and 3,840 px. `ground.py`’s `_check_full_mosaic` comments likewise still say “268 million pixels” and repeat the old memory figures.

**Verified statically**

- Both satellite and mask builders use `kept = tile_size - 2 * tile_margin`, crop with `(margin, margin, width - margin, height - margin)`, and paste at `(column * kept, row * kept)`.
- With symmetric margins, orienting the full tile before cropping is equivalent to cropping before orienting. The current `_orient_edges` transformations, including `flip-vh`, preserve the seam calculations.
- The mask path preserves RGBA through orientation, cropping, and pasting. Downsampling splits the channels and applies BOX resizing independently, avoiding alpha premultiplication.
- Runtime margin validation rejects negative, Boolean, and non-integer values, leaves fewer than two kept pixels, and produces a mosaic smaller than four pixels.
- `test_tile_margin_is_cut_so_neighbouring_tiles_continue_each_other` performs an exact array comparison and would catch crop or placement errors. The mask tests meaningfully check channel preservation, but do not exercise a nonzero margin.

**Could not verify**

- Reads of `agy_review/review_diff_59.patch` and the `a checkout` checkout were denied, so I could not inspect the exact patch/base diff or the B10/master-material UV implementation. Findings are against the latest readable `a checkout` snapshot.
- I did not run pytest or the real island pipeline because this was a read-only review. The reported seam scores, real output files, memory use, and downstream Unreal behavior remain unverified.
