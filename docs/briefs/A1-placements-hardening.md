# Brief A1: placements hardening (for Mistral Vibe)

Read first: `COLLABORATION.md`, `docs/WORKPLAN.md`, `AGENTS.md` sections 3, 4 and 6.

- **Branch:** `vibe/placements-hardening-dbc11f`, cut from `main` after the
  brief PR merges. Record the base SHA in your PR.
- **PR title:** `[Vibe] Placements hardening: mirrors, scale axes, shards`
- **Commit author:** your own identity, passed per commit with
  `git -c user.name=... -c user.email=...`. Do not edit Git config.
- **Do not** merge your own PR, force-push, or touch `raw_data/` or `staging/`
  contents beyond writing new output files.
- **Auto-fix:** off.

## Owned files

You may edit: `tools/01_extract/**`, `tools/schemas/placements.schema.json`,
`tools/tests/**`.

You must not edit: `tools/03_coord_transform/config.py` (mine; the helpers you
need are already there), `pyproject.toml`, `uv.lock`, anything under
`ChernarusUE5/`. If you think one of those needs a change, say so in the PR.

## Why

Three defects found in review. The Cherno tile (23,126 objects) has none of
them, so existing tests and real runs hide them. The full map may.

1. **Mirrored objects lose their mirror.** `normalize_transform` in
   `wrp_dump.py` divides each row by its length, which is always positive. A
   WRP matrix with negative determinant becomes an improper rotation with no
   flag. Downstream code treats it as a rotation and the building renders
   unmirrored.
2. **Non-uniform scale is not permuted.** `build_ue5_manifest` in
   `pipeline.py` copies `scale` unchanged, but orientation is remapped with
   `R_ue = M R M^T`, which relabels local axes. Scale must follow.
3. **One JSON for ~3 million objects.** Cherno alone is 13.6 MB. The full map
   cannot be one file.

## Tasks

### 1. Mirror handling (`wrp_dump.normalize_transform`)

After normalizing the three rows, compute `det` of the resulting 3x3.
If `det < 0`: negate orientation row 0 **and** negate `scale[0]`. The product
`scale_i * row_i` is unchanged, so the transform is exactly the same, but the
orientation is now a proper rotation (det +1) and the mirror lives in a
negative scale. Do not choose any other axis. Degenerate handling is unchanged.

- Add `mirrored_objects` to the `wrp-placements` report next to
  `degenerate_objects`.
- Make sure `RawPlacement`, the pydantic models and the JSON schema accept a
  negative scale component (no `minimum`).
- Tests: a mirrored matrix gives det +1 and `scale[0] < 0`; rebuilding
  `scale[i] * row[i]` equals the input rows; an identity or pure-rotation
  matrix is untouched; a degenerate matrix stays degenerate and is not
  counted as mirrored.

### 2. Scale axis order (`pipeline.build_ue5_manifest`)

Replace `scale=obj.scale` with `config.scale_dayz_to_ue5(*obj.scale)`. It
already exists in `config.py` and returns `(sz, sx, sy)`. Import it the same
way `transform.py` imports `config`. Do not hardcode the permutation.

- Tests: scale `[2, 3, 4]` becomes `[4, 2, 3]`; `[-1, 1, 1]` becomes
  `[1, -1, 1]`; uniform scale is unchanged.
- Also add to the `placements` report: `non_uniform_scale_objects` (count where
  `max(scale) - min(scale) > 1e-3`).

### 3. Sharded output

Add a `--shard-dir DIR` option to the `placements` command (keep the existing
single-file `--output` working for sandbox use). In shard mode:

- Group objects with `config.placement_shard(x_east_m, z_north_m)` using the
  **DayZ** position in meters (`obj.position[0]`, `obj.position[2]`).
  Shard size is `config.PLACEMENT_SHARD_SIZE_M` (480 m, a 32 x 32 grid). Never
  hardcode 480.
- One file per non-empty shard: `shard_<row>_<col>.json`, zero-padded to two
  digits (`shard_03_17.json`), same object format as today plus the
  `shard: {row, col, size_m}` field.
- Write `shards_index.json` listing every shard: file name, row, col, object
  count, and UE bounds in centimeters (`x_min,x_max,y_min,y_max`, X north).
  Include totals and `schema_version`.
- Objects whose index is outside `0..config.PLACEMENT_SHARD_COUNT-1` must not be
  clamped or dropped silently. Write them to their real (out-of-range) shard
  file and list them under `out_of_world` in the index and report.
- Bump the placements schema: add `schema_version` (`2`) and the optional
  `shard` object. Write a second schema for `shards_index.json`. Validate every
  shard and the index before writing, the same way single files are validated.
- Keep it streaming-friendly: do not hold all 3 million objects in the output
  model at once if you can group while reading. Memory on this machine is
  limited (about 6 GB free in practice).
- Honor `--dry-run` (report counts and shard totals, write nothing), the cache,
  `--force`, and refuse to overwrite a foreign directory (same rule as the
  `landscape` command).
- Tests with synthetic data: grouping, file naming, index totals equal the
  object count, out-of-world case, dry run writes nothing, re-run is cached.

## Acceptance checks

1. `cd tools && uv run pytest -q` passes (currently 43 tests).
2. Existing single-file behavior and tests are unchanged.
3. Run on the Cherno tile with shards and report in the PR: object count in,
   count out, number of shards, largest shard size, and that the sum of shard
   counts equals the object count. Always `--dry-run` first.
4. **Read-only full-map statistic.** Run `wrp-placements` on the full
   `raw_data/chernarusplus.wrp` with `--dry-run` or a stats-only path (your
   choice, but it must not write a 3-million-object file) and report in the PR:
   total objects, `mirrored_objects`, `degenerate_objects`,
   `non_uniform_scale_objects`, and how many objects fall outside the world.
   This is the number I need to decide whether mirrors matter for M1.
   If you cannot do this without writing the full dump, stop and ask.

## Stop and ask when

- Any count is not what you expect, for example the shard totals do not add up.
- You need a change in `config.py` or any file you do not own.
- The full-map statistic needs more than a few minutes or more than a few GB.

## PR template

Use `.github/PULL_REQUEST_TEMPLATE.md`. Include the head SHA as of handoff, the
base SHA, test output, the Cherno numbers from check 3 and the full-map numbers
from check 4. I review it against the contract and the human approver merges.
