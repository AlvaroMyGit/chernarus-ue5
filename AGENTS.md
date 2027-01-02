# AGENTS.md — Project Chernarus UE5

> **For every agent (Claude, Mistral Vibe, Antigravity):** this file holds the architecture and coding rules. Before changing anything, also read [`COLLABORATION.md`](COLLABORATION.md) (roles, branches, reviews, how each CLI behaves) and [`docs/WORKPLAN.md`](docs/WORKPLAN.md) (who owns which files). Those two are **not** loaded automatically.

## 1. Project Overview & Legal Guardrails

This repository holds a data pipeline and Unreal Engine 5 source code (C++ and Python). Together they rebuild the **$15{,}360\text{ m} \times 15{,}360\text{ m}$ Chernarus map** (about $236\text{ km}^2$) and **DayZ-inspired survival mechanics** in UE 5.4, from game files that the user already owns.

* **Scope:** Only the tools are shared, for people to use with their own game files. Nothing taken or converted from DayZ is ever shared: no Bohemia Interactive files (`.pbo`, `.wrp`, `.p3d`, `.paa`, `.rvmat`, game `.xml`), and no meshes, textures, heightmaps, loot tables or maps made from them. They stay in ignored folders and must never be committed, uploaded, or redistributed.
* **License:** the code is under the MIT license (`LICENSE`). It does not cover any DayZ content.
* **Core Philosophy:** Treat this project as an automated data pipeline first, and a C++ multiplayer survival simulation second. Never rely on manual Editor placement for world assets or loot points, and keep core multiplayer systems in C++ rather than fragile Blueprint spaghetti.

## 2. Directory & Architecture Layout

Keep the offline tools, the agent configuration and the Unreal Engine project separate. Folders marked *(planned)* are empty today.

```
/
├── AGENTS.md                     # Architecture and coding rules, read by all agents
├── COLLABORATION.md              # Roles, branches, reviews, handoffs
├── LICENSE                       # MIT, for the code only
├── docs/                         # WORKPLAN.md, briefs/, contracts/ (mesh_axes.md, ue_asset_paths.md, network_trust.md), spikes/
├── .vibe/                        # Project-level Mistral Vibe settings
├── tools/                        # Offline Python pipeline (uv project, run from here)
│   ├── 01_extract/               # WRP placements, terrain and Landscape export, PBO unpack wrapper
│   ├── 02_blender_convert/       # .p3d -> .fbx in headless Blender, plus the models manifest (slice A3)
│   ├── 03_coord_transform/       # config.py: the only place for axes, scales and encodings
│   ├── 04_cle_parser/            # Loot economy XML -> validated JSON
│   ├── 05_materials/             # .rvmat/.paa -> materials.json and PNG (A4), import_plan.json for Unreal (A5)
│   ├── hooks/                    # Local pre-push hook that blocks game files (see tools/hooks/README.md)
│   ├── schemas/                  # JSON schemas for the pipeline outputs
│   └── tests/                    # pytest, runs without game files and without Unreal
├── raw_data/                     # GITIGNORED: the user's own DayZ files and raw dumps
├── staging/                      # GITIGNORED: everything converted from them
├── external/                     # GITIGNORED: outside tools such as the Blender add-on
└── ChernarusUE5/                 # Unreal Engine 5 C++ project root
    ├── Content/
    │   ├── Python/               # Editor Python scripts (Landscape import, landmark check, asset import, world assembly)
    │   ├── DataTables/           # GITIGNORED contents: loot tables imported from game data
    │   └── Maps/                 # GITIGNORED contents: levels built from game data
    └── Source/
        ├── ChernarusUE5Editor/   # Editor-only helpers (Landscape import and checks)
        └── ChernarusUE5/         # Runtime module
            ├── World/            # (planned) virtual loot subsystem, HISM / PCG helpers
            ├── Inventory/        # (planned) server-authoritative grid inventory
            ├── Character/        # (planned) movement, stances, leaning, ballistics
            └── GAS/              # (planned) survival attributes, effects, tags
```

## 3. Coding Standards & Conventions

### Python Pipeline (`tools/` & `ChernarusUE5/Content/Python/`)

* **Python Version:** 3.11+ for standalone tools (use `uv` for fast virtual environments and dependency management); match UE5’s embedded Python interpreter (3.11 in UE 5.4+) for Editor scripts.
* **Idempotency & Resumability:** Processing thousands of `.p3d` models and `.paa` textures takes hours. Every batch script must support `--dry-run`, `--tile NAME` or `--bbox minX minZ maxX maxZ` (for $1\text{ km} \times 1\text{ km}$ sandbox filtering), caching that falls back to a content hash, and multiprocessing where safe.
* **Strict Schema Validation:** Every file the pipeline hands to UE5 (placement shards, landscape manifest, loot JSON, `materials.json`, `import_plan.json`) must be validated via `pydantic` or JSON Schema first.

### Unreal Engine 5 C++ (`Source/`)

* **Standard:** Unreal C++20 conventions (`UCLASS`, `UPROPERTY`, `UFUNCTION`, PascalCase, `F`/`U`/`A`/`E` prefixes).
* **Network Authority:** Every gameplay mechanic assumes a **Dedicated Server** topology. Clients send input/intent via Server RPCs; Server validates weight, grid bounds, line-of-sight, and state transitions. Identity comes from the server-owned connection, never from a client-supplied id; every Server RPC validates caller, state, bounds and parameters and changes nothing on failure (contract: `docs/contracts/network_trust.md`, proposed).
* **Performance Budgets:** With a $15{,}360\text{ m} \times 15{,}360\text{ m}$ world, **never** spawn persistent `AActor` instances across the whole map at BeginPlay. Use World Partition streaming, Hierarchical Instanced Static Meshes (HISM) / Packed Level Actors (PLA), PCG for vegetation, and virtualized C++ data arrays for unloaded loot.

## 4. Coordinate & Math Specifications (DayZ $\rightarrow$ UE5)

Always verify coordinate transformations against known landmarks in a **$1\text{ km} \times 1\text{ km}$ sandbox tile** before running full-map builds. Two tiles are measured, `chernogorsk_1km` and `elektrozavodsk_1km`, both centered on a firehouse (`tools/01_extract/sandbox_tiles.json`). The Cherno tile is the one checked in the editor.

* **Units:** DayZ uses **meters**, UE5 uses **centimeters**. Multiply all translation vectors by $100.0$.
* **Axes (decided and checked in UE 5.4):** DayZ is $(X_{\text{east}}, Y_{\text{up}}, Z_{\text{north}})$. UE5 is left-handed and Z-up, with X pointing north:
  * $X_{\text{UE}} = Z_{\text{DayZ}} \times 100.0$
  * $Y_{\text{UE}} = X_{\text{DayZ}} \times 100.0$
  * $Z_{\text{UE}} = Y_{\text{DayZ}} \times 100.0 + \text{LandscapeOriginOffset}_Z$
  * These rules live in `tools/03_coord_transform/config.py`. Never hardcode them elsewhere.
* **Rotations:** Remap the DayZ $3\times3$ matrix with $R_{\text{UE}} = M R M^T$; its **rows** are the object's local axes. Never negate Euler angles by hand, which mirrors buildings. Per-axis scale must be reordered too (`config.scale_dayz_to_ue5`).
* **Meshes:** an imported mesh must follow the same axis rule. The full contract, with measurements, is `docs/contracts/mesh_axes.md`.

## 5. Multi-Phase Execution Roadmap

This is the long-term design. `docs/WORKPLAN.md` has the current status and who builds what.

### Phase 1: Raw Extraction & $1\text{ km}^2$ Sandbox Setup (built)

`tools/01_extract/` dumps `.wrp` object placements to validated JSON, splits them into 480 m shards, and exports the heightmap and the index maps (surface, material, geography, sound). `--tile` and `--bbox` limit a run to a sandbox slice. Still missing: the satellite textures, which are `.paa` files and belong to Phase 2.

### Phase 2: Headless Asset & PBR Material Pipeline (built: A3 meshes, A4 materials, A5 plan, B8 import)

The route is described in `docs/spikes/p3d-route.md`: `BankRev` unpacks the `.pbo`, headless Blender with the DayZ Object Builder add-on reads the `.p3d`, `ImageToPAA` and `CfgConvert` handle `.paa` and `.rvmat`.

1. `tools/02_blender_convert/` converts the models of a tile in batch (first LOD only so far; collision hulls and memory points are not kept yet).
2. Remap Bohemia shader channels into UE5 PBR textures:
   * `_co` $\rightarrow$ BaseColor (sRGB)
   * `_nohq` $\rightarrow$ DirectX Normal Map (verify Green channel orientation for UE5)
   * `_smdi` $\rightarrow$ Unpack Specular/Glossiness channels and repack into UE5 **ORM** (Red = Ambient Occlusion, Green = Roughness inverted from Gloss, Blue = Metallic).
   `tools/05_materials/` does this offline (`materials.json`, PNG files) and writes `import_plan.json`, the list of textures, material instances and per-mesh slots that Unreal imports. The layouts of `_nohq` and `_smdi` are still to be checked in the editor.
3. `Content/Python/import_assets.py` builds three master materials in code and executes the plan: `--plan FILE --png-root DIR [--fbx-root DIR] [--limit N] [--dry-run] [--replace]`. It imports the textures, creates the material instances, imports the FBX meshes at the paths of `docs/contracts/ue_asset_paths.md`, assigns their slots by index and reads a sample back. Nanite and collision settings are not done yet.

### Phase 3: World Partition, Terrain & Automated Assembly

1. `Content/Python/import_landscape.py` imports a sandbox-sized Landscape at the native 7.5 m vertex spacing and checks every vertex. `Content/Python/build_full_terrain.py` builds the full-map World Partition Landscape (2080 vertices at 7.5 m, height encoding v2).
2. Build `Content/Python/assemble_world.py`:
   * Group static buildings and repeated urban props into **Packed Level Actors** or **HISM** components per World Partition grid cell.
   * Route natural assets (trees, bushes, boulders) into **PCG Data Assets** / Foliage Instancers with proper wind/Nanite rules.

### Phase 4: Central Loot Economy (CLE) & Virtual Spawner

1. `tools/04_cle_parser/` turns the five loot economy XML files into validated JSON. Load `loot_types.json` into a UE5 DataTable (`FChernarusLootTypeRow`). Read `loot_groups.json` with our own loader, because a missing value and `0` mean different things there.
2. Implement `UChernarusLootWorldSubsystem` (`UWorldSubsystem`):
   * Maintain a server-side lightweight struct array (`TArray<FVirtualLootItem>`) representing active loot across the entire map.
   * Materialize actual pooled `ALootItemActor` instances **only** when players enter proximity, despawning back to virtual state when players leave.

### Phase 5: Grid Inventory, Locomotion & GAS Survival

1. **Inventory (`Source/ChernarusUE5/Inventory/`):**
   * Replicated `UInventoryComponent` using `FFastArraySerializer`.
   * Support 2D grid occupancy bitmasks, $90^\circ$ item rotation, nested containers (vests/backpacks), stack splitting, item condition/wetness, and total encumbrance weight.
2. **Movement & Ballistics (`Source/ChernarusUE5/Character/`):**
   * Subclass `UCharacterMovementComponent` (`UChernarusMovementComponent`) for inertia-heavy acceleration, encumbrance-driven stamina drain, multi-stance speeds (prone, crouch, tactical walk, jog, sprint), and replicated Q/E leaning.
   * Build a tick-substepped projectile ballistics component supporting muzzle velocity, air drag, gravity drop, and surface penetration/ricochet.
3. **Survival Loop (`Source/ChernarusUE5/GAS/`):**
   * Implement `USurvivalAttributeSet`: `Health`, `Blood`, `Shock`, `Water`, `Energy`, `BodyTemp`, `Wetness`, and `Stamina`.
   * Drive passive metabolic drain, bleeding stacks, hypothermia/hyperthermia, and medical recovery via periodic `UGameplayEffect` executions.

## 6. Agent Workflow & Verification Rules

These rules apply to every agent:

1. **Models:** Mistral Vibe runs on its default model. Architecture, coordinate math and multi-module C++ go to Claude (`COLLABORATION.md`).
2. **Approval & Safety Guardrails:**
   * Never execute destructive shell commands (`rm -rf`, overwriting `raw_data/`, or bulk deleting `staging/` caches) without explicit confirmation. Keep Vibe in `accept-edits` or `ask` mode and Antigravity in `plan` or `accept-edits` mode. Claude may use any mode that still checks permissions. Never use `--auto-approve`, `--yolo` or `--dangerously-skip-permissions`.
   * Do not read or dump binary `.pbo`, `.wrp`, `.p3d`, or `.paa` payloads directly into the LLM context window; inspect only extracted headers, schemas, or small XML/JSON slices.
3. **Sandbox First:**
   * Never run an untested conversion or UE5 Editor spawn script against the full map. Always pass `--tile` or `--bbox` to test on a sandbox tile first.
4. **Multiplayer Verification:**
   * Any C++ gameplay feature (Inventory, Movement, GAS, Loot pickup) must account for Dedicated Server replication and be verifiable under `Net PktLag=100` without item duplication or rubber-banding.
5. **Build & Test Commands:**
   * Python tests & schema validation: `cd tools && uv run pytest`
   * Blender conversion: `cd tools && uv run python 02_blender_convert/blender_cli.py convert ...` (options in `tools/02_blender_convert/README.md`; it starts Blender headless itself)
   * UE5 C++ compilation: Use UnrealBuildTool (`ChernarusUE5Editor Win64 Development`) and ensure zero warnings on new modules before generating Editor Python bindings.
