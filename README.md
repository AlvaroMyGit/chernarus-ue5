# Chernarus UE5

Tools that read map, terrain and loot data from **your own copy of DayZ**, and Unreal Engine 5 code that rebuilds the 15 km x 15 km Chernarus map and DayZ-inspired survival mechanics from it. Target engine: UE 5.4.

> **No game content here.** This repository shares tools only. You need your own game files, and everything made from them stays on your machine, in folders that Git ignores. Never commit, upload or redistribute DayZ files or anything converted from them. This project is not affiliated with or endorsed by Bohemia Interactive.

## What works today

| Part | State |
|---|---|
| Object placements from the map file (`.wrp`) to UE5 coordinates, in 480 m shards | works; every object of the Chernogorsk tile is placed and checked in UE 5.4, the full map is counted only |
| Terrain: the whole island as one World Partition Landscape | works, checked in UE 5.4 (7.5 m vertices, 2080 x 2080, every vertex read back exactly) |
| Models (`.p3d`) to FBX | works, 700 of 703 Chernogorsk models (headless Blender, needs the DayZ Object Builder add-on) |
| Textures and materials (`.paa`, `.rvmat`) to PNG and a `materials.json` | works on the Chernogorsk tile: base colour, normal and packed ORM maps |
| The world in UE5: one instanced-mesh actor per placement shard | works for the Chernogorsk tile, with real meshes |
| An import plan for Unreal (`import_plan.json`): textures, material instances and mesh slots | in review (PR 28); covers 92% of the Chernogorsk tile's mesh slots, the rest need a model-side fix |
| Master materials, textures and material instances in UE5 | the three master materials work; importing the textures and instances from the plan passes on a 40-material slice but is not merged yet; importing the meshes is next |
| Loot economy files to validated JSON | works |
| Loot spawning, inventory, movement, survival | not built yet |

What you do not get yet: textures on the terrain, roads, water, and the objects of the rest of the island placed into the full-map level. [docs/WORKPLAN.md](docs/WORKPLAN.md) has the detailed status and the to-do list.

## Structure

- `tools/` — offline Python pipeline (uv, Python 3.11+)
  - [01_extract](tools/01_extract/README.md) — placements, terrain and Landscape export
  - [02_blender_convert](tools/02_blender_convert/README.md) — `.p3d` to FBX
  - `03_coord_transform` — the only place for axes, scales and height encodings
  - [04_cle_parser](tools/04_cle_parser/README.md) — loot economy files
  - [05_materials](tools/05_materials/README.md) — `.paa` and `.rvmat` to PNG and `materials.json` (the Unreal import plan is in PR 28, not merged yet)
- `ChernarusUE5/` — UE5 C++ project; editor scripts in `Content/Python/`
- `docs/` — work plan, briefs, contracts (`mesh_axes.md`, `ue_asset_paths.md`) and test results
- `raw_data/` — your own game files (ignored by Git)
- `staging/` — everything converted from them (ignored by Git)

## Getting started

The tests need neither game files nor Unreal Engine:

```bash
cd tools
uv sync
uv run pytest
```

Then follow the README of the tool you want to run. Try every command on one 1 km x 1 km tile, and with `--dry-run`, before a full-map run. Running the whole pipeline needs your own DayZ install plus DayZ Tools, Blender and UE 5.4; `docs/spikes/p3d-route.md` describes the model route.

To build the Unreal project, generate the project files and compile the `ChernarusUE5Editor` target (`Win64 Development`) with UE 5.4. The project file names engine version `5.4`; if your Epic Games Launcher install is not associated with it, Unreal offers to convert the project into a copy. Instead right-click the `.uproject`, choose *Switch Unreal Engine version* and pick 5.4 (this edits the file on your machine; do not commit that change).

The editor scripts in `ChernarusUE5/Content/Python/` each start with a usage note:

- `build_full_terrain.py` — the whole island as a World Partition level (`/Game/Maps/Chernarus_Full`)
- `import_landscape.py` — a sandbox-tile Landscape with an exact read-back check
- `assemble_world.py` — placement shards as instanced meshes
- `import_assets.py` — the three master materials. Importing textures and material instances from an import plan (`--plan`, `--png-root`, `--limit`, `--dry-run`) is in PR 32 and not merged yet.

## Working on this project

Three agents work here: Claude, Mistral Vibe and Antigravity. [AGENTS.md](AGENTS.md) has the architecture and coding rules, and [COLLABORATION.md](COLLABORATION.md) the roles, branches and reviews.

## License

The code is under the [MIT license](LICENSE). The license does not cover DayZ or any other Bohemia Interactive content.
