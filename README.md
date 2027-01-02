# Chernarus UE5

Tools that read map, terrain and loot data from **your own copy of DayZ**, and Unreal Engine 5 code that rebuilds the 15 km x 15 km Chernarus map and DayZ-inspired survival mechanics from it. Target engine: UE 5.4.

> **No game content here.** This repository shares tools only. You need your own game files, and everything made from them stays on your machine, in folders that Git ignores. Never commit, upload or redistribute DayZ files or anything converted from them. This project is not affiliated with or endorsed by Bohemia Interactive.

## What works today

| Part | State |
|---|---|
| Object placements from the map file (`.wrp`) to UE5 coordinates | works on sandbox tiles; on the full map only the counts have been run |
| Terrain export and UE5 Landscape import | works for a sandbox tile, checked in UE 5.4 |
| Loot economy files to validated JSON | works |
| Models and textures | route proven on one model, batch converter not built yet |
| Building the world in UE5 from the placements | not built yet |
| Loot spawning, inventory, movement, survival | not built yet |

[docs/WORKPLAN.md](docs/WORKPLAN.md) has the detailed status and the to-do list.

## Structure

- `tools/` — offline Python pipeline (uv, Python 3.11+)
  - [01_extract](tools/01_extract/README.md) — placements, terrain and Landscape export
  - [04_cle_parser](tools/04_cle_parser/README.md) — loot economy files
- `ChernarusUE5/` — UE5 C++ project
- `docs/` — work plan, briefs, contracts and test results
- `raw_data/` — your own game files (ignored by Git)
- `staging/` — everything converted from them (ignored by Git)

## Getting started

The tests need neither game files nor Unreal Engine:

```bash
cd tools
uv sync
uv run pytest
```

Then follow the README of the tool you want to run. Try every command on one 1 km x 1 km tile, and with `--dry-run`, before a full-map run.

To build the Unreal project, generate the project files and compile the `ChernarusUE5Editor` target (`Win64 Development`) with UE 5.4. `ChernarusUE5/Content/Python/import_landscape.py` then imports the terrain; its first lines explain how to run it.

## Working on this project

Three agents work here: Claude, Mistral Vibe and Antigravity. [AGENTS.md](AGENTS.md) has the architecture and coding rules, and [COLLABORATION.md](COLLABORATION.md) the roles, branches and reviews.

## License

The code is under the [MIT license](LICENSE). The license does not cover DayZ or any other Bohemia Interactive content.
