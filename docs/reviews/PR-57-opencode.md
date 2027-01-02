# Review of PR 57 (B10 step 1: apply_ground_color.py) by OpenCode (opencode/big-pickle, read-only plan agent)

- **Reviewer:** OpenCode (opencode/big-pickle, read-only plan agent), independent (not the author)
- **Reviewed commit:** `72b9072`
- **Date:** 2027-01-02
- **Mode:** read-only; the patch was embedded in the prompt
- **Posted on GitHub:** not yet (this file is the record in the branch)

## Findings and the author's answers

| Finding | Author's answer |
|---|---|
| 1 Overwrites assets and every landscape of the loaded level | By design and documented; not changed. |
| 2 Replacement is not atomic | Partly fixed in c3d794c (size check before the delete); rest as for Mistral finding 1. |
| 3 Compile errors do not fail the run | Open (see Mistral finding 2). |
| 4 Delete-and-recreate breaks external references | By design for now (nothing else references these assets yet); revisit if something does. |
| 5 Only loaded landscape proxies are updated | Open. The real run assigned 82 of 82 proxies (always loaded); no expected-count check yet. |
| 6 UV mapping does not validate landscape bounds against the extent | Open. Checked visually and against the documented origin instead. |
| 7 PNG validation is partial | Partly fixed in c3d794c (width and power-of-two before the delete). |
| 8 Material identity comparison relies on object identity | No change: it worked in the real run. |

## Full original text of the review

1. **High — unsafe on a project with other content: it overwrites assets and every Landscape in the loaded level (not just the intended one).** `apply_ground_color.py:102-104,153-155` delete any existing asset at the target texture/material path; `214-215,229-232` always write the texture/material assets (even with `--no-save`, which only skips saving the level per the doc at `16-18`); `218-223` assigns the new material to *every* `LandscapeProxy` returned by `get_all_level_actors()`. On a level/project containing other landscapes or assets at the same paths (the defaults are generic: `/Game/Maps/Ground/...`, lines `38-39`), this silently replaces their material/assets. There is no dry-run/confirmation scope beyond the single level argument.

2. **High — “replace safely” is not atomic: old assets are deleted before the replacement is validated, so failures can leave the project in a broken state.** The texture is deleted at `103-104` before import (`116-121`) and before the power-of-two/size/VT checks (`123-137`); the material is deleted at `154-155` before creation/compile/save (`156-199`). Any exception after deletion but before a successful save (import failure, non-power-of-two, VT flag not kept, material creation/compile issue) leaves the old asset gone and the new one missing or unsaved. `--no-save` also leaves an inconsistent state: texture/material are saved on disk, but the level’s actor assignments are not saved.

3. **Medium — material compile/graph errors do not fail the run, weakening the `RESULT PASS/FAIL` contract.** `197-198` logs `get_statistics(material)` but never inspects it; the script then saves, assigns, and returns success (`199-236`). A material that fails to compile (or compiles with errors) would still produce `B10: RESULT PASS` as long as no Python exception was raised. The stated contract is only “last log line is RESULT PASS or RESULT FAIL” (`28,238-243`), which is satisfied mechanically, but a PASS here does not prove the material is usable.

4. **Medium — delete-and-recreate breaks external references.** Both texture (`103-104`) and material (`154-155`) are removed with `delete_loaded_asset` and then recreated/imported as new assets. Any other levels/assets referencing the old objects (other than the currently loaded level’s LandscapeProxies reassigned at `218-221`) can lose their reference/fixup. Reusing/overwriting in place would be safer where the UE API allows it.

5. **Medium — Landscape update only covers currently loaded `LandscapeProxy` actors.** `204-206` queries `get_all_level_actors()` and `218-227` assigns/verifies only that set. In a World Partition level, unloaded streaming proxies would be missed silently; the script would still PASS if all *loaded* proxies were updated. This is probably fine for the stated “always-loaded” proxies, but it is an assumption the script does not verify (e.g., by expected proxy count).

6. **Low — UV mapping assumes origin-at-zero and no X/Y landscape offset; wrong `extent`/placement is only clamped, not detected.** The mapping `U = worldY / extent_cm`, `V = 1 - worldX / extent_cm` (`161-183`) matches the stated/AGENTS contract (`UE X = north = Z_DayZ*100`, `UE Y = east = X_DayZ*100`, world 0..15360 m per `config.py` `WORLD_SIZE_M=15360.0`, Z-only offset). But the script does not validate the landscape’s actual bounds/transform against `extent_m`; a shifted landscape or wrong `--extent-m` produces a silently misaligned (edge-clamped, due to `TA_CLAMP` at `134-135`) result.

7. **Low — source PNG validation is partial.** `png_width()` (`87-93`) reads only the IHDR width and confirms the PNG signature; it does not check height/squareness or header integrity beyond 24 bytes. A non-square/odd source is mostly caught later by the imported-asset size check (`127-129`), but that happens after deleting the old texture (see finding 2). A malformed/short file would raise a less specific error.

8. **Low — post-assignment verification relies on Python object identity.** `225` compares `a.get_editor_property("landscape_material") != material`. This is likely fine in UE Python, but if the API returns a different wrapper object for the same asset the check could false-fail; comparing asset paths would be more robust. I could not confirm wrapper-identity semantics for UE 5.4 Python.

## Verified

- **UV/axis contract is consistent with the project’s documented mapping.** `config.py` defines `X_UE = Z_north*100` (north), `Y_UE = X_east*100` (east), `WORLD_SIZE_M=15360.0`, Z-only offset (`config.py:40-75`). The script’s graph uses `WorldPosition` X as north and Y as east, computes `U = Y/extent` (east) and `V = 1 - X/extent` (north at image top) (`162-183`), which maps UE (north=max, east=0) to UV (0,0) = top-left (north-west) and UE (north=0, east=max) to UV (1,1) = bottom-right — matching “mosaic has north at the top and west at the left” (`12,23-25`).
- **ComponentMask default-channel fix is present.** Both masks explicitly set every `rgba` channel (`164-168`), so X extracts R only and Y extracts G only, addressing the noted “kept R and G by default” failure mode.
- **Material graph wiring matches the intended formula.** WorldPosition -> X/Y masks -> divides by `extent_cm` (`extent_m*100`, line `161`) -> `OneMinus` for V -> `AppendVector(U,V)` -> texture sample `UVs`; sample `RGB` -> `BaseColor`; constant `0.92` -> `Roughness` (`173-195`). No metallic node is connected (defaults to non-metallic, as documented).
- **Virtual-texture-relevant settings are present.** Texture sample uses `SAMPLERTYPE_VIRTUAL_COLOR` (`188`), texture is marked `virtual_texture_streaming=True` (`130`), and the script fails if the flag does not stick (`136-137`). Texture address is clamped (`134-135`), sRGB enabled (`131`), compression default (`132`).
- **Power-of-two guard exists** for VT/mips (`123-126`), and imported size is checked against the source PNG width (`127-129`).
- **Numbered-tile import collision is handled.** The mosaic is copied into a fresh temp dir under a neutral name (`groundcolor.png`) before import (`105-110`), matching the stated engine behavior.
- **Temp-dir cleanup is handled.** `mkdtemp` + `finally: shutil.rmtree(..., ignore_errors=True)` (`105,115-118`).
- **RESULT contract shape is present.** Exceptions are caught, logged as `B10: ...` error, then `B10: RESULT PASS/FAIL` is logged; failure exits with `SystemExit(1)` (`236-243`).
- **Hygiene:** no local user paths, personal names, or emails found in the patch; paths are generic (`/Game/Maps/Ground/*`, example command placeholders).

## Could not verify (no UE runtime / no execution)

- Actual UE 5.4 Python API behavior: `MaterialExpressionComponentMask` property names (`r/g/b/a`), `connect_material_expressions`/`connect_material_property` pin names, `get_statistics` return shape, `blueprint_get_size_x/y`, `delete_loaded_asset` semantics, and `import_asset_tasks` behavior.
- That the material actually compiles in UE 5.4 (the log-only statistics check means this was not enforced by the script).
- That `SAMPLERTYPE_VIRTUAL_COLOR` is the exact required sampler type for this texture/VT mode in UE 5.4, and that no material-level VT setting is required.
- That `landscape_material` is the correct writable property for both `Landscape` and `LandscapeStreamingProxy` in UE 5.4, and that assignment persists as expected across WP proxies.
- Runtime result on the real Chernarus level (alignment visually correct, proxies all loaded, VT streaming/resolution correct, save/load round trip).
- That deleting/recreating assets at the same path preserves or breaks references in the way described above in this specific UE version (risk reasoned from API usage, not observed).
- The mosaic producer’s pixel convention beyond the docstring (north-up, west-left) and that its pixels correspond exactly to 0..15360 m with no half-pixel/edge inset; the script assumes full-extent coverage.
