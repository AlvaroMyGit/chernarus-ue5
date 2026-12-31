# Multi-agent collaboration

This repository uses agent-owned branches and pull requests as the handoff
boundary. Agents must not edit the same files concurrently or push directly to
`main`.

## Roles and ownership

- **Implementing agent:** owns one branch/PR and a narrowly defined scope.
- **Reviewing agent:** reviews the diff, runs the relevant checks, and records
  findings in the PR without changing the implementation unless asked.
- **Human approver:** decides when to merge, retarget, or enable automation.

Record the branch, base PR, owned files, and dependencies in the PR. Include
the head SHA as of this handoff; the PR itself is the source of truth.

Attribution convention:

- Branches: `claude/<slice>` for Claude and `vibe/<slice>-dbc11f` for Vibe.
- PR title tag: `[Claude]` or `[Vibe]`.
- Commit author: the agent's own name and email, passed per commit with
  `git -c user.name=... -c user.email=...`; never edit Git config.

Do not rewrite or force-push another agent's branch.

## Project roles

- **Claude (tech lead):** reviewer for architecture, coordinate math, and
  cross-phase contracts.
- **Mistral:** implements scripts, parsers, and batch jobs, following the
  routing in `AGENTS.md` section 6.

## Workflow

1. Fetch the latest remote state and branch from the intended base. Record the
   exact base commit before editing.
2. Implement only the assigned scope. Keep generated DayZ data and staging
   outputs out of version control.
3. Run the relevant tests and open a PR using `.github/PULL_REQUEST_TEMPLATE.md`.
   Include verification results, known limitations, and the head SHA as of this
   handoff. Treat the PR itself as the source of truth.
4. If another agent must build on the PR, create a separate branch from that
   PR's head and make the dependent PR explicitly **stacked** on it. Identify
   the base PR and do not modify the base branch.
5. Let CI run on each PR. Review the diff and checks before merging. Merge the
   base PR first when changes are stacked.
6. After the base PR merges, retarget the dependent PR to `main`, merge the
   base branch (`main`) into the dependent branch, and rerun CI. Do not assume
   the old base branch is still the correct target.
7. Enable auto-fix only on the PR actively being changed, not on both sides of a
   stacked pair. Auto-fix must run in the session of the agent that owns that
   PR's branch, so a fix is never pushed into another agent's branch. Re-evaluate
   it after retargeting.

## Parallel work rules

- Independent agents may work in parallel only when their branches start from
  the same intended base and their file scopes do not overlap.
- If scopes overlap, serialize the work: one agent finishes and merges before
  the next agent starts.
- If a conflict cannot be resolved without rewriting someone else's work,
  stop and ask the human approver. Preserve both branches and commits.

## Handoff checklist

Before handing off, confirm:

- [ ] Branch and head SHA as of this handoff are recorded; the PR itself is the
  source of truth.
- [ ] Base PR and any stacked dependency are recorded.
- [ ] Owned files and scope are explicit.
- [ ] Relevant tests and CI results are included.
- [ ] Known limitations and follow-ups are included.
- [ ] Auto-fix choice is explicit for this PR only.
- [ ] `raw_data/` and `staging/` generated assets are not staged or committed.

Useful local checks:

```bash
git fetch origin
git status --short --branch
git rev-parse HEAD
cd tools && uv run pytest -q
```

## Data safety

Proprietary Bohemia Interactive assets and extracted game data must never be
committed, uploaded, or redistributed. Keep `raw_data/` and `staging/` ignored.
Do not place binary payloads in PR descriptions, comments, or agent context.
