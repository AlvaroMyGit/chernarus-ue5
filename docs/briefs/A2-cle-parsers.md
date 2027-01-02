# Brief A2: CLE parsers (for Mistral Vibe)

Read first: `COLLABORATION.md`, `docs/WORKPLAN.md`, `AGENTS.md` sections 1, 3, 4
and 6.

- **Branch:** `vibe/cle-parsers-dbc11f`, stacked on `claude/a2-brief` (PR 14),
  which starts from `main` at `7f7d6b8`.
- **PR title:** `[Vibe] CLE parsers: loot types, building groups, instances`
- **Do not** push, merge, force-push or edit Git config.
- **Game data:** the real XML is not in your checkout, on purpose. It must not
  be uploaded (`AGENTS.md` section 1). Build against the structure below and
  synthetic fixtures. Claude runs the real-data acceptance checks.
- **Fixtures use invented names only** (`TestCrate`, `UsageA`, `Land_TestHut`).
  Do not write DayZ class, item, building or zone names from memory, in code,
  tests or docs.

## Owned files

You may create or edit:

- `tools/04_cle_parser/**` (remove its `.gitkeep`)
- `tools/schemas/loot_types.schema.json`, `loot_groups.schema.json`,
  `loot_instances.schema.json`, `cle_manifest.schema.json`,
  `classname_model_map.schema.json`
- `tools/tests/test_cle_parser.py`

You must not edit `tools/01_extract/**`, `tools/03_coord_transform/**`,
`pyproject.toml`, `uv.lock`, `ChernarusUE5/**` or existing tests. No new
dependencies: use the standard library, pydantic and (tests only) jsonschema.

**Module names:** tests put several tool folders on `sys.path`, and
`01_extract` already owns `common`, `models`, `extract`, `pipeline`, `tiles`,
`transform`. Prefix every module here with `cle_` (`cle_models.py`,
`cle_parse.py`, `cle_verify.py`, `cle_cli.py`). Import `common`, `tiles` and
`raw_stream` from `01_extract` the way `transform.py` imports `config`. Reuse
them; do not copy them.

## Input structure

Default source folder: `raw_data/cle/chernarusplus/`, resolved from the
repository root, not the current directory (same for `staging/cle`).

**Notation:** names in `[...]` are XML **attributes**; `>` is a child element.
For example `<flags count_in_cargo="0" crafted="1" .../>` is one empty element
with six attributes.

```
db/types.xml
  types > type[name]
    nominal lifetime restock min quantmin quantmax cost    one integer each
    flags[count_in_cargo count_in_hoarder count_in_map
          count_in_player crafted deloot]                  each "0" or "1"
    category[name] 0..1   usage[name] 0..n   value[name] 0..n   tag[name] 0..n

cfglimitsdefinition.xml
  lists > categories>category[name], tags>tag[name],
          usageflags>usage[name], valueflags>value[name]
cfglimitsdefinitionuser.xml
  user_lists > usageflags>user[name]>usage[name],
               valueflags>user[name]>value[name]           named aliases

mapgroupproto.xml
  prototype > defaults > default[name, lootmax? enabled? de? width? height?]
  prototype > group[name, lootmax?]
    usage[name] 0..n
    container[name, lootmax?] 1..n
      category[name] 0..n   tag[name] 0..n
      point[pos="x y z", range, height, flags?] 0..n
    dispatch[dechance?] 0..1 > proxy[type, pos="x y z", rpy="a b c", dechance?]

mapgrouppos.xml
  map > group[name, pos="x y z", rpy="a b c", a]
```

Things the real data does that a careless parser gets wrong:

1. **Instance names differ from prototype names in letter case** for 148
   instances. Join case-insensitively and output the prototype's spelling.
   Two prototypes that collide when lowercased are an error.
2. `a` equals `90 - rpy[2]` (mod 360) for every instance. Keep both values raw
   and report how many disagree by more than 0.01 degrees. Do **not** convert
   to a UE rotation; Claude decides that convention.
3. `quantmin`/`quantmax` of `-1` means "not applicable". Keep `-1`.
4. `min > nominal` happens (172 types). Keep the values and count them. Do not
   correct them.
5. 16 containers have no points. Keep them.
6. A missing `lootmax`, `dechance` or point `flags` is `null`, never `0`.
7. Point `flags` is an integer bitmask, not a 0/1 switch (446 points use `32`).
   Accept any non-negative integer.
8. `defaults` attributes are free text: `enabled` is a word such as `yes`, `de`
   is a name. Keep all of them, `lootmax` included, as raw strings and do not
   interpret them. An absent attribute is `null`.
9. `lootmax` on a `group` or `container` is always a non-negative integer.
   Output integers, not floats.
10. Two kinds of repeated name are legal: `default` entries (several share one
    name; each is a separate entry) and a `category` listed twice in one
    container. Keep both as written, in file order, and count the surplus
    container categories as `repeated_container_categories`. Every other
    duplicate name **within the same parent** is an error, ignoring letter case
    (this includes two types). The one exception is `mapgrouppos.xml`: many
    `<group name="...">` entries under `<map>` share a name, because each is
    one placed instance. Keep them all, in file order. The same usage or value may appear under several
    `user` aliases, and several proxies may share a `type`.
11. `dechance` is not limited to 1: the largest real value is `1.3`.
12. Except for `quantmin`/`quantmax` of `-1`, these are never negative:
    `nominal`, `lifetime`, `restock`, `min`, `quantmin`, `quantmax`, `cost`,
    `range`, `height`, `dechance`. A negative value is an error. Positions and
    angles may be negative.
13. Numbers are plain decimals with an optional sign and exponent. Python's
    `float()` and `int()` also accept forms such as `1_5`; reject those.

Anything else unexpected (missing required element, non-integer, wrong vector
length, non-finite number, a type flag other than `0`/`1`, duplicate name) is an
error. Never skip a record silently.

**An error must let a person find the record.** Name the file, the record and
the field, and include the bad value:

- types: the type name, for example
  `types.xml: type 'TestCrate': nominal: expected an integer, got 'five'`;
- groups: the group, then the container name and the zero-based point or proxy
  index;
- instances: the zero-based file index (the `mapgroup_` number) and the name;
- a record with no usable name: its zero-based index among its siblings.

## Outputs

Everything stays in **DayZ units** (meters, degrees, raw axes). The first two
are top-level JSON arrays with a `Name` key. Field names are a contract with the
C++ row structs.

Only `loot_types.json` is meant for the built-in UE DataTable importer.
`loot_groups.json` will be read by our own loader in slice B5, for two reasons:

- `null` and `0` mean different things and the real file has both (16
  containers have `lootmax="0"`, 217 have none). A plain `int32` cannot hold
  that difference.
- `Position` and `Rpy` are arrays of three raw DayZ numbers, `[x, y, z]` and
  `[a, b, c]`, not UE vectors or rotators.

- `loot_types.json`, one row per type: `Name`, `Nominal`, `Min`, `Lifetime`,
  `Restock`, `QuantMin`, `QuantMax`, `Cost`, `bCountInCargo`,
  `bCountInHoarder`, `bCountInMap`, `bCountInPlayer`, `bCrafted`, `bDeloot`
  (booleans), `Category` (string, empty if none), `Usages`, `Values`, `Tags`
  (string arrays in file order).
- `loot_groups.json`, one row per prototype: `Name`, `LootMax`, `Usages`,
  `Containers` [`Name`, `LootMax`, `Categories`, `Tags`, `Points`
  [`Position`, `Range`, `Height`, `Flags`]], `DispatchDeChance`, `Proxies`
  [`Type`, `Position`, `Rpy`, `DeChance`].
- `loot_instances.json`: `{schema_version: 1, tile, instances: [{id, group,
  position, rpy, a}]}`. `id` is `mapgroup_<zero-based file index>`, assigned
  before filtering so it is stable across tiles.
- `cle_manifest.json`: `schema_version: 1`, tile, bbox, SHA-256 of every input,
  file name and row count of every output, the limits and their user aliases,
  the raw `defaults` entries, and the statistics listed below.
  `cle_manifest.schema.json` is the reference for its exact field names.
- `classname_model_map.json` (from `verify-instances`): one flat object,
  `{group name: model path}`, without unmatched groups.

Validate every output with pydantic before writing, and ship a matching JSON
schema. The schemas set `additionalProperties: false`, except that
`classname_model_map.schema.json` has group names as keys: use
`patternProperties` with string values and `additionalProperties: false`.

## Commands

`tools/04_cle_parser/cle_cli.py`:

### `parse`

`--source-dir`, `--output-dir` (default `staging/cle`), `--tile`, `--bbox`,
`--sandbox`, `--tiles-file`, `--dry-run`, `--force`.

- The bbox filters **instances only**, as `minX minZ maxX maxZ` on `pos[0]` and
  `pos[2]`. Use `tiles.resolve_tile`, and the same edge rule as
  `pipeline.in_bbox`. An inverted or non-finite bbox is an error.
- `resolve_tile` adds `_ue5` when neither `--tile` nor `--sandbox` is given.
  That is wrong here, because the output is in DayZ units. In that case the tile
  label is the source folder name, plus `_bbox` when `--bbox` is given.
- Parse and validate all files before writing any.
- Cache on the hashes of all inputs plus the tile, bbox and schema version. A
  cached run must also check that its outputs exist and are unchanged, by hash.
  `--force` ignores the cache. `--dry-run` writes nothing, not even the cache or
  folder, but fails wherever the real run would refuse the folder.
- The cache file is `.cle_cache.json`, inside the output folder. Write it as a
  marker before the first output.
- Refuse to write into a non-empty folder that this tool did not create.
  A folder with this tool's cache file is its own: changed, missing or
  half-written outputs and an older schema version are a cache miss, so the
  next run rebuilds them. An interrupted run must never need manual cleanup.
- Other files in an owned folder, such as `classname_model_map.json`, do not
  block a run. Never change or delete them.
- Print a JSON report with the statistics. All of them describe the whole map,
  before the bbox filter, except instances out: types, groups, containers,
  points, proxies, defaults, instances in and out, `types_min_above_nominal`,
  `containers_without_points`, `case_corrected_instances`,
  `instances_without_group`,
  `unused_groups`, `heading_mismatches` (the shortest difference around the
  circle, so 359.995 and 0.005 agree), `repeated_container_categories`,
  `undefined_limits` and `proxy_types_not_in_types`. The last two are sorted
  lists of names; the others are counts.
- `undefined_limits` holds names used in `types.xml` or `mapgroupproto.xml` that
  neither limits file defines. A `user` alias name counts as defined. Compare
  limits and proxy types with exact letter case.
- Every bad input, including a malformed tiles file or an unknown XML encoding,
  prints one error line and exits with code 2, never a traceback.

### `verify-instances`

`--instances loot_instances.json`, `--placements RAW.json` (the raw dump from
`wrp-placements`, in DayZ meters), `--output classname_model_map.json`,
`--radius` (default `0.05`), `--min-match` (default `0.95`), `--dry-run`.

Checks that loot instances sit on real WRP objects and learns which model each
group name belongs to:

1. Stream placements with `RawManifestReader`. Index the **instances** in a
   horizontal (X, Z) grid, not the placements; there can be 3 million of them.
2. For each instance, collect the distinct models within the radius: horizontal
   (X, Z) distance, edge included. Each instance gives one vote to each of those
   models for its group, however many objects of that model are nearby.
   Model paths that differ only in letter case are one model; output the
   spelling that comes first in the placements file.
3. A group's model is the one with the most votes. Break ties by smaller mean
   distance over all nearby objects of that model, then by name.
4. An instance is verified when its group's model is among its candidates.

Report instances, verified, match ratio, unmatched groups, ties, groups with a
single instance (weak evidence), and min/median/max of `placement Y - instance
Y` for verified pairs. Report the vertical offset; do not filter on it. Below
`--min-match`, or with zero instances, print the report, exit with code 1 and do
not write the map. `--radius` must be above 0 and `--min-match` between 0 and 1.

**Never overwrite an input.** Before reading anything, and also with
`--dry-run`, refuse an `--output` that is the same file as `--instances` or
`--placements` (compare resolved paths, and use `samefile` so links count). Also
refuse any existing file that is not a model map, meaning a flat JSON object
with only string values. Exit with code 2 and leave the file as it was.

This command has no cache and no `--force`: it is one short pass, and its
placements input may be very large.

## Tests

Small synthetic XML in `tmp_path`. Cover: each numbered point above, each error
case (check that the message identifies the record), bbox filtering with stable
ids, tile labels, dry run writes nothing, cache hit, `--force`, cache miss after
an input or output changes and after an older schema version, foreign folder
refused (also with `--dry-run`), an extra file in an owned folder left alone,
heading differences across 0/360, and JSON schema validation of all outputs.

For `verify-instances`: a full match, a neighbour object inside the radius that
loses the vote, several objects of one model giving one vote, model paths in
mixed letter case, ties by distance and by name, an unmatched group, a vertical
offset that is reported but not filtered, zero instances, a failure below the
threshold, dry run writes nothing, and each refused `--output`.

## Acceptance (Claude runs these)

1. `cd tools && uv run pytest -q` passes; the existing 54 tests are unchanged.
2. Counts on the real files (DayZ client build 27408730):

| Statistic | Expected |
|---|---|
| types / `types_min_above_nominal` | 2,389 / 172 |
| groups / containers / points / proxies | 436 / 831 / 11,094 / 265 |
| `containers_without_points` | 16 |
| instances, whole map | 11,679 |
| instances, `chernogorsk_1km` | 629 |
| `case_corrected_instances` | 148 |
| `instances_without_group` / `unused_groups` | 0 / 167 |
| `heading_mismatches` | 0 |
| `repeated_container_categories` / `defaults` entries | 1 / 10 |
| `undefined_limits` / `proxy_types_not_in_types` | 0 / 0 |

3. `verify-instances` on the Cherno tile: 629 of 629 verified, 126 groups, 37
   with a single instance, vertical offset 0. An independent check got this at
   every radius from 0.01 m to 1 m; at 0.5 m two instances also picked up a
   neighbouring model, which is why the default is 0.05 m.

## Stop and ask when

You need a file you do not own, a dependency, or a change to the output fields.
