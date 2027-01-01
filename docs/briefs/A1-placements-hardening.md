# A1: placements hardening

Done: built by Mistral Vibe, reviewed by Claude, merged in PR 12. This file
describes what the code does today. How to run it is in
[`tools/01_extract/README.md`](../../tools/01_extract/README.md).

## What it covers

**Mirrored objects.** `normalize_transform` in `wrp_dump.py` splits each WRP
matrix into three unit axis rows and a scale. If the rows form a mirror
(negative determinant), it negates orientation row 0 and `scale[0]`. The
product `scale[i] * row[i]` stays the same, so the transform is unchanged, but
the orientation is a proper rotation and the mirror is visible as a negative
scale. A record with a zero axis gets the identity rotation and zero scale, and
is counted as degenerate, never as mirrored.

**Scale axis order.** The orientation remap `R_ue = M R M^T` relabels an
object's local axes, so its scale has to follow. `build_ue5_manifest` uses
`config.scale_dayz_to_ue5`, which returns `(sz, sx, sy)`. For example
`[2, 3, 4]` becomes `[4, 2, 3]`. Scale components may be negative.

**Shards.** The full map has about 3 million objects, too many for one JSON
file. `placements --shard-dir` writes one file per 480 m square instead:

- The square comes from the object's **DayZ** position, through
  `config.placement_shard`. The world is a 32 x 32 grid.
- Files are named `shard_<row>_<col>.json`, for example `shard_03_17.json`, and
  exist only for squares that contain objects.
- `shards_index.json` lists every shard with its object count and its UE bounds
  in centimeters, plus totals.
- Objects outside the world are kept in a shard with their real, out-of-range
  index and listed under `out_of_world`. They are never clamped or dropped.
- Shards and index use schema version 2 and are validated before writing
  (`placements.schema.json`, `shards_index.schema.json`).
- The input is streamed and one shard is validated at a time, because memory is
  limited (about 6 GB free on the PC it was written for).
- Unchanged inputs are skipped unless `--force` is given. A folder the tool did
  not create is refused, but `--dry-run` does not check that yet.

The single-file `--output` still works, for sandbox runs.

**Counts.** `wrp-placements` reports `mirrored_objects`, `degenerate_objects`,
`non_uniform_scale_objects` and `out_of_world_objects`. With `--stats-only` it
counts the whole map without writing a dump. `placements` reports only
`non_uniform_scale_objects`, and with `--shard-dir` also
`out_of_world_objects`. Scale counts as non-uniform when its largest and
smallest component differ by more than 0.001.

## Measured on the real map

| | Cherno tile | Full map |
|---|---|---|
| objects | 23,126 | 2,971,218 |
| mirrored | 0 | 0 |
| degenerate (zero scale) | 0 | 28 |
| non-uniform scale | 0 | 0 |
| outside the world | 0 | 0 |
| shards / largest shard | 9 / 6,208 objects | not run |

The full-map column is from the PR 12 run. So no object on the map is mirrored
or stretched today: that code is a safeguard, covered by tests with invented
data only.

## For whoever builds on this

World assembly (slice B4) reads the shards. It has to decide what to do with the
28 zero-scale objects, and should follow the matrix convention in
[`docs/contracts/mesh_axes.md`](../contracts/mesh_axes.md).
