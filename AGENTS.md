# AGENTS.md — Project Chernarus UE5

> **For every agent (Claude, Mistral Vibe, Antigravity):** this file holds the architecture and coding rules. Before changing anything, also read [`COLLABORATION.md`](COLLABORATION.md) (roles, branches, reviews, how each CLI behaves) and [`docs/WORKPLAN.md`](docs/WORKPLAN.md) (who owns which files). Those two are **not** loaded automatically.

## 1. Project Overview & Legal Guardrails

This repository contains the automated data-engineering pipeline and Unreal Engine 5 (C++ / Python) source code to rebuild the **$225\text{ km}^2$ Chernarus map** and **DayZ-inspired survival mechanics** in Unreal Engine 5 (UE 5.4+).

* **Scope:** Personal / experimental R&D only. All proprietary Bohemia Interactive assets (`.pbo`, `.wrp`, `.p3d`, `.paa`, `.rvmat`, `.xml`) are external inputs located outside version control and must never be committed, uploaded, or redistributed.
* **Core Philosophy:** Treat this project as an automated data pipeline first, and a C++ multiplayer survival simulation second. Never rely on manual Editor placement for world assets or loot points, and keep core multiplayer systems in C++ rather than fragile Blueprint spaghetti.

## 2. Directory & Architecture Layout

Maintain strict separation between offline extraction/conversion tools, agent configuration, and the Unreal Engine project:

```
/
├── AGENTS.md                     # Architecture and coding rules, read by all agents
├── COLLABORATION.md              # Roles, branches, reviews, handoffs
├── docs/                         # WORKPLAN.md, briefs/, contracts/, spikes/
├── .vibe/                        # Project-level Mistral Vibe settings
│   ├── config.toml               # Approval policies (e.g., default_approval_policy = "ask") & skills
│   └── agents/                   # Optional TOML custom subagents (e.g., plan.toml, cpp_reviewer.toml)
├── tools/                        # Offline Python/C++ extraction & conversion pipeline
│   ├── 01_extract/               # CLI wrappers around Mikero's Tools / PBO extractors
│   ├── 02_blender_convert/       # Headless Blender Python scripts (.p3d/.paa/.rvmat -> .fbx/.png)
│   ├── 03_coord_transform/       # Coordinate & transform math (DayZ -> UE5 LH centimeters)
│   ├── 04_cle_parser/            # DayZ XML parsers (types.xml, mapgroupproto.xml -> UE5 CSV/JSON)
│   └── schemas/                  # JSON schemas validating manifests before UE5 import
├── raw_data/                     # GITIGNORED: Extracted DayZ raw files & 1km x 1km test sandbox data
├── staging/                      # GITIGNORED: Converted FBX, ORM textures, heightmaps, & JSON manifests
└── ChernarusUE5/                 # Unreal Engine 5 C++ Project Root
    ├── Content/
    │   ├── Python/               # UE5 Editor Utility Python scripts (batch material & World Partition assembly)
    │   ├── DataTables/           # Imported CLE Loot & Building Spawn Offset tables
    │   └── Maps/                 # World Partition levels (Sandbox_1km & Chernarus_Main)
    └── Source/
        └── ChernarusUE5/
            ├── World/            # Virtual Loot World Subsystem & HISM / PCG helpers
            ├── Inventory/        # Server-authoritative grid inventory (FFastArraySerializer)
            ├── Character/        # Custom UCharacterMovementComponent, stances, leaning, ballistics
            └── GAS/              # Gameplay Ability System (Survival AttributeSet, Effects, Tags)
```

## 3. Coding Standards & Conventions

### Python Pipeline (`tools/` & `ChernarusUE5/Content/Python/`)

* **Python Version:** 3.11+ for standalone tools (use `uv` for fast virtual environments and dependency management); match UE5’s embedded Python interpreter (3.11 in UE 5.4+) for Editor scripts.
* **Idempotency & Resumability:** Processing thousands of `.p3d` models and `.paa` textures takes hours. Every batch script must support `--dry-run`, `--tile-bounds` (for $1\text{ km} \times 1\text{ km}$ sandbox filtering), hash/mtime caching, and multiprocessing where safe.
* **Strict Schema Validation:** All intermediate manifests (`placements.json`, `materials.json`, `loot_spawns.csv`) must be validated via `pydantic` or JSON Schema before UE5 ingestion.

### Unreal Engine 5 C++ (`Source/ChernarusUE5/`)

* **Standard:** Unreal C++20 conventions (`UCLASS`, `UPROPERTY`, `UFUNCTION`, PascalCase, `F`/`U`/`A`/`E` prefixes).
* **Network Authority:** Every gameplay mechanic assumes a **Dedicated Server** topology. Clients send input/intent via Server RPCs; Server validates weight, grid bounds, line-of-sight, and state transitions.
* **Performance Budgets:** With a $15{,}360\text{ m} \times 15{,}360\text{ m}$ ($225\text{ km}^2$) world, **never** spawn persistent `AActor` instances across the whole map at BeginPlay. Use World Partition streaming, Hierarchical Instanced Static Meshes (HISM) / Packed Level Actors (PLA), PCG for vegetation, and virtualized C++ data arrays for unloaded loot.

## 4. Coordinate & Math Specifications (DayZ $\rightarrow$ UE5)

Always verify coordinate transformations against known landmarks in our **$1\text{ km} \times 1\text{ km}$ Sandbox Tile (Elektrozavodsk or Chernogorsk)** before running full-map builds:

* **Units:** DayZ uses **meters** ($1.0 = 1\text{ m}$). UE5 uses **centimeters** ($100.0 = 1\text{ m}$). Multiply all translation vectors by $100.0$.
* **Handedness & Axes:**
  * DayZ (RV/Enfusion heritage): $(X_{\text{east}}, Y_{\text{elevation}}, Z_{\text{north}})$
  * UE5 (Left-Handed Z-Up):
    * $X_{\text{UE}} = Z_{\text{DayZ}} \times 100.0$ (or $X_{\text{DayZ}} \times 100.0$ depending on desired North alignment—standardize in `tools/03_coord_transform/config.py` and never hardcode elsewhere!)
    * $Y_{\text{UE}} = X_{\text{DayZ}} \times 100.0$
    * $Z_{\text{UE}} = Y_{\text{DayZ}} \times 100.0 + \text{LandscapeOriginOffset}_Z$
* **Rotations:** Convert DayZ `.wrp` $3\times3$ orientation matrices into UE5 `FRotator` / `FQuat` using explicit basis-vector remapping rather than naive Euler angle negation to avoid gimbal lock and mirrored buildings.

## 5. Multi-Phase Execution Roadmap

### Phase 1: Raw Extraction & $1\text{ km}^2$ Sandbox Setup

1. Build CLI wrapper scripts in `tools/01_extract/` to unpack `.pbo` archives, export the 16-bit heightmap (`.r16`/`.png`), extract satellite/mask splatmaps, and dump `.wrp` object placements to structured JSON.
2. Create a spatial filter flag (`--bbox minX minZ maxX maxZ`) that isolates a $1\text{ km} \times 1\text{ km}$ urban slice for fast iteration.

### Phase 2: Headless Asset & PBR Material Pipeline

1. Write headless Blender Python scripts (`blender --background --python ...`) to convert `.p3d` $\rightarrow$ `.fbx` (preserving LODs, collision hulls, and socket/memory points where feasible).
2. Convert `.paa` textures and parse `.rvmat` files to remap Bohemia shader channels into UE5 PBR textures:
   * `_co` $\rightarrow$ BaseColor (sRGB)
   * `_nohq` $\rightarrow$ DirectX Normal Map (verify Green channel orientation for UE5)
   * `_smdi` $\rightarrow$ Unpack Specular/Glossiness channels and repack into UE5 **ORM** (Red = Ambient Occlusion, Green = Roughness inverted from Gloss, Blue = Metallic).
3. Write a UE5 Editor Python script (`Content/Python/import_assets.py`) to batch-import FBX meshes (enabling Nanite where appropriate) and instantiate Master Material Instances automatically.

### Phase 3: World Partition, Terrain & Automated Assembly

1. Configure a UE5 World Partition Landscape matching Chernarus’s exact vertex resolution and meter scale.
2. Build `Content/Python/assemble_world.py`:
   * Group static buildings and repeated urban props into **Packed Level Actors** or **HISM** components per World Partition grid cell.
   * Route natural assets (trees, bushes, boulders) into **PCG Data Assets** / Foliage Instancers with proper wind/Nanite rules.

### Phase 4: Central Loot Economy (CLE) & Virtual Spawner

1. Parse `types.xml` (nominal, min, restock, lifetime, tier/usage flags) and `mapgroupproto.xml` (local building spawn coordinates/containers) into UE5 DataTables (`FChernarusLootTypeRow`, `FBuildingLootGroupRow`).
2. Implement `UChernarusLootWorldSubsystem` (`UWorldSubsystem`):
   * Maintain a server-side lightweight struct array (`TArray<FVirtualLootItem>`) representing active loot across the entire $225\text{ km}^2$ map.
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

## 6. Agent Workflow, Model Routing & Verification Rules

Point 1 applies to Mistral only. Points 2 to 5 apply to every agent:

1. **Mistral Model & Subagent Routing:**
   * **Architecture, Matrix Math & Complex C++ Replication (GAS / `FFastArraySerializer`):** Route to **Mistral Large** (or your custom `.vibe/agents/plan.toml` planning agent with `--approval-policy ask`) before editing multi-module C++ headers.
   * **Everyday Pipeline Work & Scripting:** Use **Mistral Medium / Devstral** (Vibe default) for Python CLI parsers, Blender batch scripts, and scoped single-component C++ implementations.
   * **Fast Triage & Schema Checks:** Delegate log inspection, regex checks, and JSON/XML schema validation to **Mistral Small** or lightweight TOML subagents (`agent_type = "subagent"` in `.vibe/agents/`).
2. **Approval & Safety Guardrails:**
   * Never execute destructive shell commands (`rm -rf`, overwriting `raw_data/`, or bulk deleting `staging/` caches) without explicit confirmation. Keep Vibe in `accept-edits` or `ask` mode and Antigravity in `plan` or `accept-edits` mode. Claude may use any mode that still checks permissions. Never use `--auto-approve`, `--yolo` or `--dangerously-skip-permissions`.
   * Do not read or dump binary `.pbo`, `.wrp`, `.p3d`, or `.paa` payloads directly into the LLM context window; inspect only extracted headers, schemas, or small XML/JSON slices.
3. **Sandbox First:**
   * Never run an untested conversion or UE5 Editor spawn script against the full $225\text{ km}^2$ manifest. Always pass `--sandbox` or `--bbox` to test on the `1km_sandbox` dataset first.
4. **Multiplayer Verification:**
   * Any C++ gameplay feature (Inventory, Movement, GAS, Loot pickup) must account for Dedicated Server replication and be verifiable under `Net PktLag=100` without item duplication or rubber-banding.
5. **Build & Test Commands:**
   * Python tests & schema validation: `cd tools && uv run pytest`
   * Headless Blender conversion test (the script arrives with slice A3): `blender --background --python tools/02_blender_convert/convert_batch.py -- --sandbox`
   * UE5 C++ compilation: Use UnrealBuildTool (`ChernarusUE5Editor Win64 Development`) and ensure zero warnings on new modules before generating Editor Python bindings.
