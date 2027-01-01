# 04_cle_parser: loot economy files

Turns DayZ's loot economy XML (the "central loot economy", CLE) into validated
JSON, and checks the loot positions against the objects placed on the map. It
reads your own game files. The XML and the JSON both stay in ignored folders.

Exact rules and output fields: [`docs/briefs/A2-cle-parsers.md`](../../docs/briefs/A2-cle-parsers.md).

## Input

These five files come with the Chernarus mission of your own DayZ Server
installation. Put them in `raw_data/cle/chernarusplus/`, keeping the `db` folder:

```
db/types.xml
cfglimitsdefinition.xml
cfglimitsdefinitionuser.xml
mapgroupproto.xml
mapgrouppos.xml
```

## Commands

Run from `tools/`:

```bash
# Try it first: reads and checks everything, writes nothing
uv run python 04_cle_parser/cle_cli.py parse --tile chernogorsk_1km --dry-run

# Write the JSON files to staging/cle
uv run python 04_cle_parser/cle_cli.py parse --tile chernogorsk_1km

# Check that the loot positions sit on real objects, and learn which model
# each loot group belongs to. Needs the raw dump from 01_extract, for the same
# area as the parse command.
uv run python 04_cle_parser/cle_cli.py verify-instances \
  --instances ../staging/cle/loot_instances.json \
  --placements ../raw_data/raw_chernogorsk_placements.json \
  --output ../staging/cle/classname_model_map.json
```

The defaults (`raw_data/cle/chernarusplus` and `staging/cle`) are found from the
repository root. Paths you type are relative to the folder you are in.

`--tile` and `--bbox minX minZ maxX maxZ` limit the loot positions only. Types
and groups are always complete. Without either, the whole map is written.
`--sandbox` labels the output `1km_sandbox`, and `--tiles-file` uses another tile
list.

The raw dump is step 1 in [`01_extract`](../01_extract/README.md). It must cover
the same area as `parse`: loot for the whole map checked against the Cherno dump
fails, because most objects are missing.

## Output

| File | Content |
|---|---|
| `loot_types.json` | one row per item type, ready for a UE DataTable |
| `loot_groups.json` | loot points per building, for our own UE loader |
| `loot_instances.json` | where each building's loot group stands |
| `cle_manifest.json` | input hashes, limits, defaults and statistics |
| `classname_model_map.json` | loot group to model path, from `verify-instances` |

All values stay in DayZ units: meters, degrees and DayZ axes. In
`loot_groups.json`, `null` means the file gave no value, which is not the same
as `0`.

## Good to know

- `parse` skips unchanged inputs; `--force` runs anyway. `verify-instances` has
  no cache.
- `parse` refuses a folder it did not create. In its own folder it replaces only
  its own files.
- `verify-instances` never overwrites an input, or a file that is not a model
  map.
- Exit codes: `0` fine; `1` `verify-instances` matched too few positions, or had
  none to check; `2` bad input. Errors name the file and the record.
- `--min-match` is a fraction from `0` to `1`. The default is `0.95`.
