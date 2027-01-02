# Work plan: Claude, Mistral Vibe and Antigravity

Operating rules live in [`COLLABORATION.md`](../COLLABORATION.md) (branches, PR
tags, stacking, auto-fix). Architecture and conventions live in
[`AGENTS.md`](../AGENTS.md). This file says **who builds what, in what order,
and where the hand-offs are**. Update the status column in the PR that changes
it. Last reviewed: 2027-01-02, `main` at `b14268c`.

## Goal and milestones

| Milestone | Done when | Needs |
|---|---|---|
| **M1: Cherno sandbox, placeholders** | 253x253 Landscape plus every Cherno-tile placement as a cube at the right position, orientation and height, checked at the firehouse | sharded placements, Landscape import script |
| **M2: Real meshes** | Cherno buildings and props render with textures | batch model conversion (A3), material and texture conversion (A4, A5), asset import (B8), mesh-axis contract |
| **M3: Virtual loot** | Loot spawns near a player from CLE data, despawns when they leave | CLE parsers, loot subsystem |
| **M4: Survival loop** | Inventory, movement and survival stats work under `Net PktLag=100` | M1 plus Phase 5 C++ |

M1 and M3 do not depend on each other, so they run in parallel. M2 was the
riskiest item; its spike (B3) proved the conversion route on one model.

## Ownership

| Area | Owner | Others may |
|---|---|---|
| `tools/03_coord_transform/**` and the coordinate contract | Claude | Antigravity reviews; request changes in a PR note |
| `ChernarusUE5/**` (C++, `Content/Python`, config) | Claude | Antigravity reviews |
| `docs/contracts/**`, `docs/briefs/**`, `docs/spikes/**` | Claude | Antigravity reviews |
| `.github/**`, `.gitignore`, `tools/hooks/**` | Antigravity | Claude reviews |
| `tools/checks/**` (checks that need the real files) | Claude | Antigravity reviews |
| `.vibe/**` | Mistral | Claude reviews |
| `AGENTS.md`, `COLLABORATION.md`, `README.md`, this file | Claude | Antigravity reviews; request changes in a PR note |
| `tools/01_extract/**`, `tools/schemas/**` | Mistral | Claude reviews |
| `tools/05_materials/**` | Mistral (A4, A5); Claude fixes are separate commits | Claude reviews; Antigravity reviews Claude's fixes |
| `tools/02_blender_convert/**`, `tools/04_cle_parser/**` | Mistral | Claude reviews |
| `tools/tests/**` | author of the code under test | |
| `tools/pyproject.toml`, `tools/uv.lock` | whoever adds the dependency | serialize; do not edit in parallel |

No two agents write the same file at the same time. If a slice needs a file
owned by another agent, put the request in the PR and let the owner make the
change, or agree an exact one-function exception in the brief.

## Contracts (the hand-off boundaries)

Each arrow is a versioned file format, validated by a schema before the next
stage reads it. A schema change is a contract change: it needs a version bump
and a note in the PR.

```
.wrp ──01_extract──► placements shards (JSON) ──► UE assemble_world.py   (Claude)
.wrp ──01_extract──► terrain NPY/PNG ──landscape──► .r16 + manifest ──► UE import   (Claude)
loot economy XML ──04_cle_parser──► loot JSON ──► UE loot subsystem   (Claude)
.p3d ──02_blender_convert──► FBX + models manifest ──05_materials (.rvmat, .paa)──► materials.json + PNG + import_plan.json ──► UE import_assets.py   (Claude)
```

Rules for the contracts:
- Mistral emits data in DayZ units. UE conversion goes through `config.py`
  only. Nothing else hardcodes an axis, a scale or a rotation.
- Rotation conventions are decided by Claude from Mistral's report, never
  guessed in a parser.
- Every command has `--dry-run`, `--tile` or `--bbox`, caching, and a pydantic
  or JSON-schema check, per `AGENTS.md`.

## Naming in `docs/`

- `docs/briefs/`: one file per slice, `<slice id>-<kebab-case-title>.md` (`A4-materials-textures.md`).
- `docs/contracts/`: one file per contract, `snake_case.md` (`mesh_axes.md`).
- `docs/spikes/`: one-off experiments. A write-up is `<topic>.md` (`p3d-route.md`); the code of
  a spike sits in a folder named after the slice that ran it (`b2/`). Links to them exist in
  briefs and contracts, so rename only together with those links.

## Slices

Status: `todo`, `brief`, `wip`, `review`, `done`, `blocked`.

### Track A: Mistral (one active branch)

| # | Slice | Branch | Scope | Status |
|---|---|---|---|---|
| A1 | Placements hardening | `vibe/placements-hardening-dbc11f` | mirrored objects, scale axis order, 480 m placement shards with an index. Described in `docs/briefs/A1-placements-hardening.md` | done (PR 12) |
| A2 | CLE parsers | `vibe/cle-parsers-dbc11f` | the five loot economy XML files to validated JSON, and `verify-instances`, which checks loot positions against the placed objects. Brief: `docs/briefs/A2-cle-parsers.md` | done (PR 14, PR 15) |
| A3 | p3d conversion | `vibe/blender-convert-dbc11f` | after the B3 spike: headless Blender batch with the DayZ Object Builder add-on, `.p3d` to FBX and a models manifest. Brief: `docs/briefs/A3-blender-convert.md`. Geometry only, textures and materials are A4 | done (PR 19). 700 of 703 Cherno models convert; the 3 failures are tents with an empty first LOD. Bounding centre subtracted (`docs/contracts/mesh_axes.md`) |
| A4 | Materials and textures | `vibe/materials-textures-dbc11f` | `.paa` to PNG, `.rvmat` to `materials.json`, `_co`/`_nohq`/`_smdi` remapped to BaseColor, Normal and ORM (AGENTS.md section 5). Brief: `docs/briefs/A4-materials-textures.md`. Offline files only. Result on the Cherno tile: 1,031 materials (one per slot texture and rvmat), 2,636 of 2,669 textures convert, 982 materials with a real base colour (round 2 made the model's slot texture the colour source). Channel layouts of `_nohq`/`_smdi` still to check in the editor. Round 3 (PRs 29, 30) added plain slot-only materials (`<texture>|-` and `const:...|-` keys): 1,094 materials, 2,715 of 2,717 textures convert. Round 4 (PRs 33, 34) decodes the generated `ca` colours of glass and lights, which took 56 slots off the unmatched list | done (PR 25, rounds 3 and 4: PRs 29, 30, 33, 34) |
| A5 | Unreal import plan | `vibe/import-plan-dbc11f` | `import_plan.json`: textures, material instances and per-mesh slot lists (by index) from the A3 and A4 outputs, validated, Unreal-free. Brief: `docs/briefs/A5-import-plan.md`. Result on the Cherno tile with round 3: 1,336 textures, 1,094 materials, 700 meshes, 1,937 slots, of which 153 (7.9%) have no material (56 generated colours, fixed by round 4, and 97 slots whose texture is in an archive not unpacked yet) | done (PR 28) |
| A6 | Island census | `vibe/island-census-dbc11f` | `extract.py census`: one streaming pass over the whole `.wrp` that reports models and objects by group and category, what is already converted and resolvable, and objects per 480 m cell. Brief: `docs/briefs/A6-island-census.md`. Decides the size of the island conversion (A7, defined after the census) | brief |
| A7 | Island model list | `vibe/island-list-dbc11f` | `census --models-list` writes the A3 models list for the whole island (filters: group, status, resolvable, top N), plus `asset_path_collisions`, `invalid_asset_names` and `other_objects` in the report. Brief: `docs/briefs/A7-island-model-list.md`. Census result: 2,971,218 objects, 2,352 models; the 700 converted ones cover 88% of the objects, 1,638 more resolve with the archives already unpacked. Then the island conversion runs in rounds (A3, A4, A5, B8) | brief |
| A9 | Ground colour | `vibe/ground-color-dbc11f` | `tools/06_ground`: the 1,024 satellite tiles of the island (`s_III_JJJ_lco.paa`, 512 px, 480 m each) become one north-up 16,384 px mosaic plus two smaller copies and a manifest; the tile orientation is chosen by a seam check. Brief: `docs/briefs/A9-ground-color.md`. Step 2 (blend masks and the ground layer textures) comes after | brief |
| A10 | Ground layers | `vibe/ground-layers-dbc11f` | `ground_cli.py layers` (layer textures to PNG, the `lNN` to texture table with tiling), `cells` (the 256 x 256 grid of ground materials with their six layer ids) and `mosaic --kind mask` (the 1,024 blend masks as one RGBA mosaic, channels unchanged). Brief: `docs/briefs/A10-ground-layers.md`. Which mask channel is which layer is decided in B10 | brief |

### Track B: Claude

| # | Slice | Branch | Scope | Status |
|---|---|---|---|---|
| B0 | UE module bring-up | `claude/ue-module-bringup` | plugins in `.uproject`, clean editor build | done (PR 8) |
| B1 | Mesh-axis contract | `claude/mesh-axis-contract` | `docs/contracts/mesh_axes.md`: p3d to FBX axis and scale settings that match `transform.py`. Measured on one asset, confirmed with a placed firestation in B2 | done |
| B2 | Landscape import and landmark check | `claude/landscape-import` | `ChernarusUE5Editor` module (`UChernarusLandscapeLibrary`), `Content/Python/import_landscape.py` (exact readback of all 64,009 vertices, collision cross-check), `Content/Python/verify_landmark.py` (firestation placed, bounds match to 0.00 cm), matrix convention pinned in `docs/contracts/mesh_axes.md` | done (PR 13) |
| B3 | Phase 2 spike | `claude/p3d-spike` | one building through p3d, FBX, UE, plus one `.paa` to PNG; decides the A3 route. Result: route works (BankRev, Blender plus DayZ Object Builder add-on, ImageToPAA, CfgConvert), see `docs/spikes/p3d-route.md` | done |
| B4 | World assembly | `claude/assemble-world` | `Content/Python/assemble_world.py` consuming A1 shards (HISM/PLA per cell) | done (PR 21). All nine Cherno shards, 700 real meshes from A3 plus 3 placeholders; 214 of 214 sampled instances match. Asset paths: `docs/contracts/ue_asset_paths.md` |
| B5 | Loot subsystem | `claude/loot-subsystem` | `UChernarusLootWorldSubsystem`, DataTable for loot types, own loader for loot groups, proximity materialization | ready (A2 done) |
| B4b | Full-map terrain | `claude/full-map-terrain` | whole island as one Landscape: 2080 x 2080 vertices at the native 7.5 m (33 components, no resampling; the last 32 vertices on the north and east edges lie outside the map), height encoding v2 (Z scale 250, -640 to +640 m, because the map reaches +550 m), 81 always-loaded World Partition streaming proxies, height-tinted material. `extract.py landscape --full-map`, `Content/Python/build_full_terrain.py`, `UChernarusLandscapeLibrary::PartitionLandscape`. Checked in the editor: all 4,326,400 vertices read back exactly, 45 collision samples within 0.23 cm, level reopens with all 81 proxies | done (PR 24) |
| B8 | Asset import | `claude/import-assets` | `Content/Python/import_assets.py` executes `import_plan.json` (A5): three master materials built in code, textures, material instances, FBX import, slots assigned by index, read-back check. Meshes at the paths in `docs/contracts/ue_asset_paths.md`. Step 1 master materials, step 2 textures and material instances (full plan: 1,336 textures and 1,094 instances in about 5 minutes), step 3 meshes and slot assignment. Run headless with `UnrealEditor-Cmd` (the script's docstring lists the options) | done (PRs 27, 32, 35) |
| B9 | Island assembly and roads | `claude/assemble-island` | place every object of the island in its correct position and orientation: instanced meshes per World Partition cell, vegetation handled separately, road pieces checked against the terrain on the Cherno tile first, a performance budget on the empty full-map level first, and object counts in Unreal checked against the source | todo (after A6 and the island conversion) |
| B10 | Ground material | `claude/b10-ground-material` | the Landscape material that shows the A9 mosaic (world position to UV, as a virtual texture), applied by the terrain scripts; step 2 blends the ground layers with the masks | step 1 built: `apply_ground_color.py` (PR pending), not yet seen in the editor; step 2 waits for the mask channel decision |
| B11 | Walkable test character | `claude/test-character` | a first simple player character (capsule, first or third person camera, walk, run, jump on the standard Character Movement component) with a game mode that spawns it at a chosen spot of the Cherno level, so the scale of the town and the placed objects can be felt. Not the survival character: inventory (B6), movement rules and GAS (B7) come later and replace it. Needs the C++ module to build first | planned |
| B6 | Inventory | `claude/inventory` | `UInventoryComponent` with `FFastArraySerializer`, grid occupancy | todo |
| B7 | Movement and GAS | later | stances, leaning, survival attribute set | todo |

Mistral may take a scoped, single-component piece of B6 (for example the pure
grid-occupancy and rotation math with unit tests) once its header exists.
Replication and anything multi-module stays with Claude.

### Track C: Antigravity (reviews and repository tooling)

| # | Slice | Branch | Scope | Status |
|---|---|---|---|---|
| C1 | Review PR 13 (B2) | none, read-only | independent review of the Landscape import; 8 findings, all confirmed and fixed. The build and re-run on Windows belong to B2 | done |
| C2 | Repository safeguards | `agy/repo-safeguards` | the repository items under "To do" below. Brief: `docs/briefs/C2-repo-safeguards.md` | done (PR 20) |

Antigravity also reviews every later Claude PR. Those reviews need no branch.

## To do (agreed, not started)

Repository (slice C2):

- [x] CI check that fails when a game file is committed (`.pbo`, `.wrp`, `.p3d`,
      `.paa`, `.rvmat`, game `.xml`). `.gitignore` covers the known folders and
      file types, but not game `.xml`, or converted `.png` and `.json` files, in
      other places, and `git add -f` skips it.
- [x] The same check as a local pre-push hook. The repository is public, so CI
      alone reports the problem after the file is already out. A hook does
      nothing until it is enabled, so document the command and run it on both
      machines. It can be skipped with `--no-verify`, so CI stays necessary.
      Done in PR 20; enabling it on each machine is still a human step
      (`tools/hooks/README.md`).
- [x] `ruff` linting in CI.
- [x] Read-only `permissions` for the CI workflow.
- [ ] One command that runs the parsers on the real files and compares the
      counts with the brief. Local only; CI never sees game files. Claude writes
      this one in `tools/checks/`, because it needs the data.

Pipeline (Mistral, small fixes in `tools/01_extract/`):

- [ ] `unpack --dry-run` and `heightmap --dry-run` with an external tool do not
      show the command they would run: the report's `command` field is
      overwritten with the subcommand name.
- [ ] `--extractor-cmd` drops the backslashes of an unquoted Windows path.
- [ ] `placements --shard-dir --dry-run` accepts a folder that the real run
      refuses. It should refuse it too.
- [ ] The docstring of `landscape.py` still calls the grid-node position an
      assumption; it has been checked (`tools/01_extract/README.md`).

GitHub settings (human):

- [ ] Protect `main`: block deletion and force pushes, require a PR with 0
      approvals, require the `pytest` check.
- [ ] Turn on "Automatically delete head branches" and remove the merged ones.

Two machines (human):

- [x] Check the Windows machine for unpushed commits, uncommitted files and
      stashes before merging today's branches. Done on 2027-01-02: none found.

## Cadence

1. Claude writes a **brief** per Mistral or Antigravity slice: branch, base SHA, owned files,
   inputs and expected counts, acceptance checks, and what not to touch.
2. Claude starts the agent from the command line in its own worktree (see
   `COLLABORATION.md`), or the human pastes the brief. No agent merges its own
   PR.
3. The reviewer from the table in `COLLABORATION.md` reviews the diff. Claude
   runs the tests and the real-data checks. The author fixes on its own branch.
4. The human approves the merge. After a merge, the owner of the next slice
   fetches `main` before branching.
5. After each merge, update the status column here in the next PR.

Stop and ask the human when: counts differ from the brief by more than the
stated tolerance, a contract needs to change, or two agents need the same file.

## Environment

### Windows machine (UE5, Blender, DayZ Tools)

Checked at that machine on 2027-01-02, item by item. Re-check after any
install or update.

| Item | State |
|---|---|
| UE 5.4.4, editor target builds | ready; the editor target builds from scratch with 0 warnings (checked on PR 13, `66d15ff`) |
| VS Build Tools | ready: MSVC 14.38.33130 (the one UnrealBuildTool uses) and Windows SDK 22621. MSVC 14.44 is installed too and unused |
| Blender 5.3.1 | ready |
| DayZ Object Builder add-on v5.1.2 | ready, outside the repo (`external/dzob-v5.1.2`). Enable it headless with `BLENDER_USER_SCRIPTS` pointing at its `blender_scripts` folder (`docs/spikes/p3d-route.md`) |
| `dayz-wrp-reader` clone | ready, in `external/dayz-wrp-reader` beside the repo folder (pass `--reader-path`) |
| DayZ Server files | `raw_data/cle/chernarusplus/` holds the five files the A2 parser reads: `db/types.xml`, `cfglimitsdefinition.xml`, `cfglimitsdefinitionuser.xml`, `mapgroupproto.xml`, `mapgrouppos.xml`. All are identical to the server install. It also holds files the parser does not read (`cfgeconomycore.xml`, `cfgspawnabletypes.xml`, and a flat copy of `types.xml`) |
| DayZ Tools (Steam, `common\DayZ Tools`) | installed: Object Builder, Binarize, AddonBuilder, ImageToPAA, CfgConvert, and BankRev (`Bin\PboUtils`, the unpacker the route uses). No P: drive mounted yet. Object Builder cannot open the game's binarized (ODOL) models; the Blender add-on route from B3 can (`docs/spikes/p3d-route.md`) |
| Python pipeline and tests | ready (`uv`); 426 tests pass, 3 skipped |
| `vibe` and `agy` CLIs | ready, signed in (each answered a one-word prompt). `vibe` is on the PATH. `agy` is on the system PATH but not in every shell (a tool shell started earlier misses it); call `%LOCALAPPDATA%\agy\bin\agy.exe` by full path. Neither can run `git commit` or `git push` in a headless run: allow rules with wildcards in their own settings did not match (tried 2027-01-02, reverted). Run them interactively and approve each git command, or let Claude commit under their name |
| `gh` | logged in |
| Server target build | confirmed not possible: UnrealBuildTool reports "Server targets are not currently supported from this engine distribution". The repo has no Server target file either. Use a PIE dedicated server |

### Linux machine (no UE5, no Blender)

| Item | State |
|---|---|
| Python pipeline and tests | ready |
| `vibe` and `agy` CLIs | ready, signed in |
| DayZ client (Steam) | ready; the `.pbo` files are uncompressed, so the WRP and the CLE XML can be copied out without DayZ Tools |
| `dayz-wrp-reader` clone | ready (next to the repo) |
| Editor builds, FBX import, PIE tests | not possible here; code written here stays unverified until it is built on Windows |

## Known open risks

- Bulk `.p3d` conversion is proven on the Cherno tile only (700 of 703 models,
  first LOD only; materials come from A4 to B8 and are built for that tile too). The full map has thousands more models and
  needs the same archives unpacked (about 8 GB for the Cherno tile's 26).
- The full-map Landscape has no textures, roads or water yet, and its 81 proxies are
  always loaded (`--streamed` switches that off). Decide streaming when object
  density needs it.
- Gameplay C++ must pass the `Net PktLag=100` check before merge (`AGENTS.md`).
