# Brief A7: the island model list, and the checks before the island conversion

Owner: Mistral Vibe. Reviewer: Claude (Antigravity on request). Tech lead: Claude.

- Branch: `vibe/island-list-dbc11f`, cut from the A6 census branch (`vibe/island-census-dbc11f`,
  PR 43) and this brief, because it extends `census.py`. Retarget to `main` when PR 43 is merged.
- Read first: `AGENTS.md`, `COLLABORATION.md`, `docs/WORKPLAN.md`, `docs/briefs/A6-island-census.md`,
  `tools/01_extract/census.py` and its tests, `tools/02_blender_convert/model_list.py` (the A3
  models list and its schema `tools/schemas/models_list.schema.json`),
  `docs/contracts/ue_asset_paths.md`, and `mesh_asset_path()` in
  `ChernarusUE5/Content/Python/assemble_world.py`.

You cannot run commands or the game tools. Claude runs your tests and the real run and reports
the numbers. Write code that is easy to test with small synthetic inputs.

## Goal

The census (A6) found that the whole island has 2,352 distinct models and 2,971,218 objects;
700 models are converted (the Cherno tile, 88% of all objects, because trees dominate) and
1,638 more can be built from the archives already unpacked. To convert them we do not want a
dump of 3 million placements just to learn the model names. This slice lets the census write the
**A3 models list directly**, and adds the checks that would otherwise only fail hours into the
conversion.

## Changes (all in `extract.py census` and `census.py`)

1. `--models-list FILE`: also write an A3 models list (`ModelsList`, schema
   `models_list.schema.json`, validated with the same model class as `blender_cli list`; reuse
   it, do not copy it). One row per distinct model: `model` in the form the existing A3 lists
   use (DayZ backslashes, lower case; the A3 code compares with `model_key`, which ignores case
   and separators) and `object_count`. Sorted by model path. Same inputs give the same bytes.
2. Filters for that list, combinable, all applied to the list only (the report still covers
   everything): `--list-group NAME` (repeatable: vegetation, roads, rocks, structures, other),
   `--list-status STATUS` (repeatable: `ok`, `failed`, `absent`, the value of the A3 manifest
   status; needs `--models-manifest`; `--list-status absent --list-status failed` is the
   "still to convert" list), `--list-resolvable-only` (drop models that do not resolve in
   `--unpacked-root`; needs it), and `--list-limit N` (the N models with the most objects, ties
   by path; for a sample run). A filter combination that selects no model writes an empty list
   (`model_count` 0) and says so in the printed summary.
3. Two new report fields in `census.json` (bump the report's `schema_version` and update
   `census.schema.json`; the old tests must still pass with the new version):
   - `asset_path_collisions`: groups of two or more models whose Unreal asset path is the same
     after the rules of `mesh_asset_path()` (load `assemble_world.py` the way
     `tools/tests/test_import_plan.py` does, and use that function; do not copy the rule). Each
     group lists its models. A model that has no valid name (`mesh_asset_path` returns `None`)
     goes to `invalid_asset_names`, a list of models.
   - `other_objects`: the models of group `other` with their category and object count (they
     are 252 models; we want to see whether something in there belongs on the map). Only the
     ones with `objects` of 1 or more, sorted by objects descending then path.

## Tests

Synthetic only, invented paths. Cover: the list is valid against the A3 schema and against the
model class; every filter alone and combined; `--list-status` without a manifest fails with a
clear message, as does `--list-resolvable-only` without `--unpacked-root`; an empty selection
writes an empty list; `--list-limit` order and ties; byte-identical output on a second run;
`--dry-run` writes nothing (neither the report nor the list); a collision pair, an invalid name
and a clean set for `asset_path_collisions` and `invalid_asset_names`; `other_objects`
ordering; the new report version validates and a report with the old version is refused with a
clear message.

## Acceptance (Claude runs the real data)

1. Cherno tile: `--models-list` with no filter gives 703 rows and 23,126 objects, the same as
   `blender_cli list` on the Cherno shards (compare the two files).
2. Whole island: with the A3 manifest and the unpacked archives, the "still to convert" list
   (`absent` and `failed`, resolvable only) has about 1,638 models, and the full list 2,352.
3. `asset_path_collisions` and `invalid_asset_names` are read and explained before any
   conversion starts.

## What happens after (for everyone to know, not part of this slice)

Claude runs the conversion in this order, each step on a small sample before the rest, and
stops to ask when failures pass a few percent: (1) A3 `convert` on the "still to convert" list,
roads and structures first, then rocks, then vegetation, then the rest (the A3 cache makes the
already converted models free); (2) A4 `survey` and `convert` on the new manifest; (3) A5
`import_plan`; (4) B8 import in the editor. Failures and gaps come back to Mistral as rounds of
A7, the way A4 worked. The handling of trees (they are 87% of the objects, and one spruce is used
456,000 times) is designed separately (A8, Claude) before the vegetation is imported.

## Do not

- Write per-object output, touch `raw_data/` or `staging/` contents, or change the meaning of
  anything the census already reports (the version bump is for the new fields only).
- Change the A3 code or its list format.
