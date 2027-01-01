# Work plan: Claude, Mistral Vibe and Antigravity

Operating rules live in [`COLLABORATION.md`](../COLLABORATION.md) (branches, PR
tags, stacking, auto-fix). Architecture and conventions live in
[`AGENTS.md`](../AGENTS.md). This file says **who builds what, in what order,
and where the hand-offs are**. Update the status column in the PR that changes
it. Last reviewed: 2027-01-01, `main` at `7f7d6b8`.

## Goal and milestones

| Milestone | Done when | Needs |
|---|---|---|
| **M1: Cherno sandbox, placeholders** | 253x253 Landscape plus every Cherno-tile placement as a cube at the right position, orientation and height, checked at the firehouse | sharded placements, Landscape import script |
| **M2: Real meshes** | Cherno buildings and props render with textures | DayZ Tools or Mikero (p3d to FBX), mesh-axis contract |
| **M3: Virtual loot** | Loot spawns near a player from CLE data, despawns when they leave | CLE parsers, loot subsystem |
| **M4: Survival loop** | Inventory, movement and survival stats work under `Net PktLag=100` | M1 plus Phase 5 C++ |

M1 and M3 do not depend on each other, so they run in parallel. M2 is the
riskiest item (ODOL `.p3d` is not readable by Blender), so its spike (B3)
starts first among the Claude slices.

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
types.xml etc ──04_cle_parser──► loot DataTable CSV/JSON ──► UE loot subsystem   (Claude)
.p3d ──02_blender_convert──► FBX + materials.json ──► UE import_assets.py   (Claude)
```

Rules for the contracts:
- Mistral emits data in DayZ units. UE conversion goes through `config.py`
  only. Nothing else hardcodes an axis, a scale or a rotation.
- Rotation conventions are decided by Claude from Mistral's report, never
  guessed in a parser.
- Every command has `--dry-run`, `--tile` or `--bbox`, caching, and a pydantic
  or JSON-schema check, per `AGENTS.md`.

## Slices

Status: `todo`, `brief`, `wip`, `review`, `done`, `blocked`.

### Track A: Mistral (one active branch by default; one exception)

| # | Slice | Branch | Scope | Status |
|---|---|---|---|---|
| A1 | Placements hardening | `vibe/placements-hardening-dbc11f` | det-sign (mirror) handling in `normalize_transform`, shard UE placements per World Partition cell, bump placements schema version, tests. Brief: `docs/briefs/A1-placements-hardening.md`. Merged (PR 12) | done |
| A2 | CLE parsers | `vibe/cle-parsers-dbc11f` | `types.xml`, `mapgroupproto.xml`, `mapgrouppos.xml` to validated JSON/CSV in `staging/cle/`, `classname_model_map.json`, `verify-instances` cross-check (stop and report below 95 percent) | todo |
| A3 | p3d/paa conversion | `vibe/blender-convert-dbc11f` | after the B3 spike: headless Blender batch with the DayZ Object Builder add-on, `.paa` to PNG, rvmat to `materials.json`; brief still to write | todo |

Order is A1 then A2. A1 is smaller and unblocks M1.

**Exception:** A2 may run in parallel with A1 only when A1 is stalled (waiting
on review or blocked on a decision) and the human approver says so. The two
must have disjoint file scopes: A1 touches `tools/01_extract/**` and the
placements schema; A2 touches `tools/04_cle_parser/**`, `loot_*` schemas and
its own tests. Neither edits `pyproject.toml` or `uv.lock` while the other
branch is open, and A2's one `config.py` helper is requested from Claude, not
written by Mistral. Both branches start from the same `main` SHA. If A1's
review forces changes outside its scope, stop A2 and serialize.

### Track B: Claude

| # | Slice | Branch | Scope | Status |
|---|---|---|---|---|
| B0 | UE module bring-up | `claude/ue-module-bringup` | plugins in `.uproject`, clean editor build | done (PR 8) |
| B1 | Mesh-axis contract | `claude/mesh-axis-contract` | `docs/contracts/mesh_axes.md`: p3d to FBX axis and scale settings that match `transform.py`. Measured on one asset, confirmed with a placed firestation in B2 | done |
| B2 | Landscape import and landmark check | `claude/landscape-import` | `ChernarusUE5Editor` module (`UChernarusLandscapeLibrary`), `Content/Python/import_landscape.py` (exact readback of all 64,009 vertices, collision cross-check), `Content/Python/verify_landmark.py` (firestation placed, bounds match to 0.00 cm), matrix convention pinned in `docs/contracts/mesh_axes.md` | review |
| B3 | Phase 2 spike | `claude/p3d-spike` | one building through p3d, FBX, UE, plus one `.paa` to PNG; decides the A3 route. Result: route works (BankRev, Blender plus DayZ Object Builder add-on, ImageToPAA, CfgConvert), see `docs/spikes/p3d-route.md` | done |
| B4 | World assembly | `claude/assemble-world` | `Content/Python/assemble_world.py` consuming A1 shards (HISM/PLA per cell) | todo (A1 done, B2 in review) |
| B5 | Loot subsystem | `claude/loot-subsystem` | `UChernarusLootWorldSubsystem`, DataTable rows, proximity materialization | blocked on A2 |
| B6 | Inventory | `claude/inventory` | `UInventoryComponent` with `FFastArraySerializer`, grid occupancy | todo |
| B7 | Movement and GAS | later | stances, leaning, survival attribute set | todo |

Mistral may take a scoped, single-component piece of B6 (for example the pure
grid-occupancy and rotation math with unit tests) once its header exists.
Replication and anything multi-module stays with Claude.

### Track C: Antigravity (reviews and repository tooling)

| # | Slice | Branch | Scope | Status |
|---|---|---|---|---|
| C1 | Review PR 13 (B2) | none, read-only | independent review of the Landscape import; 8 findings, all confirmed and fixed. The build and re-run on Windows belong to B2 | done |
| C2 | Repository safeguards | `agy/repo-safeguards` | the repository items under "To do" below; brief still to write | todo |

Antigravity also reviews every later Claude PR. Those reviews need no branch.

## To do (agreed, not started)

Repository (slice C2):

- [ ] CI check that fails when a game file is committed (`.pbo`, `.wrp`, `.p3d`,
      `.paa`, `.rvmat`, game `.xml`). `.gitignore` only covers two folders.
- [ ] The same check as a local pre-push hook. The repository is public, so CI
      alone reports the problem after the file is already out. A hook does
      nothing until it is enabled, so document the command and run it on both
      machines. It can be skipped with `--no-verify`, so CI stays necessary.
- [ ] `ruff` linting in CI.
- [ ] Read-only `permissions` for the CI workflow.
- [ ] One command that runs the parsers on the real files and compares the
      counts with the brief. Local only; CI never sees game files. Claude writes
      this one in `tools/checks/`, because it needs the data.

GitHub settings (human):

- [ ] Protect `main`: block deletion and force pushes, require a PR with 0
      approvals, require the `pytest` check.
- [ ] Turn on "Automatically delete head branches" and remove the merged ones.

Two machines (human):

- [ ] Check the Windows machine for unpushed commits, uncommitted files and
      stashes before merging today's branches.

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

| Item | State |
|---|---|
| UE 5.4.4, editor target builds | ready |
| VS Build Tools (MSVC 14.38, SDK 22621) | ready |
| Blender 5.3.1 | ready |
| `dayz-wrp-reader` clone | ready (outside the repo, pass `--reader-path`) |
| DayZ Server files (`types.xml` etc.) | copied to `raw_data/cle/chernarusplus/` |
| DayZ Tools (Steam, `common\DayZ Tools`) | installed: Object Builder, Binarize, AddonBuilder, ImageToPAA, CfgConvert. No P: drive mounted yet. Object Builder cannot open the game's binarized (ODOL) models; the Blender add-on route from B3 can (`docs/spikes/p3d-route.md`) |
| Server target build | not possible with the launcher engine; use PIE dedicated server |

### Linux machine (no UE5, no Blender)

| Item | State |
|---|---|
| Python pipeline and tests | ready |
| `vibe` and `agy` CLIs | ready, signed in |
| DayZ client (Steam) | ready; the `.pbo` files are uncompressed, so the WRP and the CLE XML can be copied out without DayZ Tools |
| `dayz-wrp-reader` clone | ready (next to the repo) |
| Editor builds, FBX import, PIE tests | not possible here; code written here stays unverified until it is built on Windows |

## Known open risks

- The `.p3d` conversion route is proven on one model only (B3). Doing it in bulk
  is slice A3.
- Full-map Landscape size is undecided (2017 or 4033 vertices); not needed for
  the sandbox.
- Grid-node sample alignment is unverified in the editor until B2.
- Gameplay C++ must pass the `Net PktLag=100` check before merge (`AGENTS.md`).
