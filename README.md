# Chernarus UE5

Automated data-engineering pipeline and Unreal Engine 5 (C++ / Python) source code to rebuild the ~225 km² Chernarus map and DayZ-inspired survival mechanics in UE 5.4+.

> **Legal scope:** Personal / experimental R&D only. All proprietary Bohemia Interactive assets (`.pbo`, `.wrp`, `.p3d`, `.paa`, `.rvmat`, `.xml`) are external inputs kept in `raw_data/` (gitignored) and must never be committed, uploaded, or redistributed.

See [AGENTS.md](AGENTS.md) for the full architecture, directory layout, coordinate specs, phased roadmap, and agent guardrails.
Three agents work here: Claude, Mistral Vibe and Antigravity. See [COLLABORATION.md](COLLABORATION.md) for roles, branches and reviews, [docs/WORKPLAN.md](docs/WORKPLAN.md) for who builds what and the to-do list, and the [PR template](.github/PULL_REQUEST_TEMPLATE.md).

## Structure

- `tools/` — offline Python extraction & conversion pipeline (uv, Python 3.11+)
- `raw_data/` — gitignored extracted DayZ raw files and sandbox data
- `staging/` — gitignored converted FBX, ORM textures, heightmaps, JSON manifests
- `ChernarusUE5/` — UE5 C++ project root (World Partition, inventory, character, GAS modules)
- `.vibe/` — Mistral Vibe project settings and TOML subagents

## Getting started

```bash
# Python pipeline
cd tools
uv sync
uv run pytest

# UE5 C++: generate project files and compile with UnrealBuildTool
#   ChernarusUE5Editor Win64 Development
```

Batch jobs must support `--dry-run` / `--sandbox` / `--bbox` and be validated against the 1 km × 1 km sandbox tile before any full-map run.
