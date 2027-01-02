# Brief A6: island census (what is on the whole map, and how much of it we can already build)

Owner: Mistral Vibe. Reviewer: Antigravity (Claude if its quota is out). Tech lead: Claude.

- Branch: `vibe/island-census-dbc11f`, cut from `main` after this brief is merged (or from the
  brief's branch while its PR is open; retarget to `main` after the merge).
- Read first: `AGENTS.md`, `COLLABORATION.md`, `docs/WORKPLAN.md`, `tools/01_extract/README.md`,
  `tools/01_extract/wrp_dump.py` and `raw_stream.py` (how the external reader is used),
  `tools/02_blender_convert/README.md`, `resolve.py` and `model_list.py` (the A3 model list, the
  manifest and the resolver of unpacked archives).

You cannot run commands or the game tools. Claude runs your tests and the real run and reports
the numbers. Write code that is easy to test with small synthetic inputs.

## Goal

So far only the Cherno tile is converted and placed (23,126 objects, 703 models). The next big
step is to place **every object of the island** (about 2.97 million) in its correct place and
orientation, roads included (roads are placed pieces, models under `dz/structures/roads`).
Before we convert thousands of models, we need to know what is there. This slice adds one
command, `census`, that streams the whole `.wrp` once and writes one small, validated report.
It changes nothing else.

## Command

`uv run python 01_extract/extract.py census ...` (a new subcommand next to `wrp-placements`;
the code lives in `tools/01_extract/census.py`). Arguments:

- `--wrp PATH`, `--reader-path PATH`: the same meaning as in `wrp-placements`.
- `--output FILE`: the report, `census.json`.
- `--models-manifest FILE` (optional): an A3 `models_manifest.json`. Models in it get the
  status it records (`ok`, `failed`, ...); models not in it get `absent`.
- `--unpacked-root DIR` (optional): the folder of unpacked archives. With it, each model is
  tested with the A3 resolver (`UnpackedResolver`) and gets `resolvable` true or false.
- `--cell-size METERS` (default 480, the shard size of slice A1; use the same grid function
  the shards use so the cells are the same cells).
- `--bbox` and `--tile` with the same meaning as elsewhere, to run on a sandbox slice first.
- `--dry-run` (validate the arguments and the inputs, print the plan, write nothing) and
  `--force` (ignore the cache), like every command of this folder.

The census must **stream**: never hold a list of all 3 million objects in memory, never write
a placement per object. The report stays small (under a few MB).

## Report (`tools/schemas/census.schema.json`, validated before it is written)

Stable and sorted; the same inputs give the same bytes (no absolute paths, no timestamps).

1. `summary`: `object_count`, `model_count`, `degenerate_count` (zero-scale or non-finite
   transforms, counted the way `wrp_dump.py` counts them), `mirrored_count` (negative
   determinant), `extent` (min and max X and Z in DayZ meters), `scale` (min and max of the
   three scale components over non-degenerate objects).
2. `groups`: for `vegetation`, `roads`, `rocks`, `structures`, `other`: models and objects.
   Rules, in one small table in the code with tests: a model path (lower case, `/`) under
   `dz/plants` is vegetation; under `dz/rocks` is rocks; a path that starts with
   `dz/structures` (or `dz/structures_bliss`) and has a `roads` folder in it is roads; the
   rest of `dz/structures*` is structures; anything else is other.
3. `categories`: per category, models and objects. A category is the first three path parts
   (`dz/structures/roads`), or the first two when the path has three parts or fewer
   (`dz/rocks`).
4. `models`: one row per distinct model: `model` (normalized like A3), `objects`, `category`,
   `group`, `status` (from the manifest: its value, or `absent`), and `resolvable` (true,
   false, or null when `--unpacked-root` was not given).
5. `unresolved_folders`: for models with `resolvable` false, the count of models and objects
   per category, so we know which archives still have to be unpacked.
6. `cells`: the grid size, the number of non-empty cells, and for all objects and for
   vegetation alone: the maximum, the 50th, 95th and 99th percentile of objects per cell, and
   the 20 busiest cells (cell index and count). Cells are keyed exactly like the A1 shards.
7. `models_per_object_top`: the 20 models with the most objects.

## Tests (no game files, no reader)

Fake the reader with a few synthetic objects (the tests of `wrp_dump` show how). Cover: the
grouping rules, the category rule, a mirrored and a degenerate object, the cell keys against
the A1 shard function, percentile values on a small known set, a manifest with ok, failed and
absent models, the resolver with a tiny fake archive tree, `--bbox`, `--dry-run` writes
nothing, and schema validation failing on a broken report. Run `cd tools && uv run pytest` and
`uv run ruff check .` mentally; Claude runs them.

## Acceptance (Claude runs the real data)

1. `--tile chernogorsk_1km` must report 23,126 objects and 703 models, and with the A3
   manifest 700 `ok` and 3 `failed`.
2. The full run must report 2,971,218 objects (the count of an earlier dump), finish without
   holding the whole object list in memory, and produce a report under a few MB.
3. The report answers: how many distinct models, how many are not yet converted, how many of
   those are unresolvable with the archives unpacked now and in which categories, how many
   objects per cell in the worst cells.

## Do not

- Write per-object output, touch `raw_data/` or `staging/` contents, or change the meaning of
  existing commands and their outputs.
- Change the coordinate rules (`tools/03_coord_transform/config.py`); the census works in
  DayZ meters and only needs the cell function.
- Put game content in tests or in the report (model paths are fine in the report, which stays
  in the ignored `staging/` folder; tests use invented paths).
