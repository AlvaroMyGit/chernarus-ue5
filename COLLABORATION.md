# Multi-agent collaboration

This repository uses agent-owned branches and pull requests as the handoff
boundary. Agents must not edit the same files concurrently or push directly to
`main`.

## Roles and ownership

- **Implementing agent:** owns one branch/PR and a narrowly defined scope.
- **Reviewing agent:** reviews the diff, runs the relevant checks if it can, and
  records findings in the PR without changing the implementation unless asked.
- **Human approver:** decides when to merge, retarget, or enable automation.

Record the branch, base PR, owned files, and dependencies in the PR. Include
the head SHA as of this handoff; the PR itself is the source of truth.

Attribution convention:

| Agent | Branch | PR tag | Commit author |
|---|---|---|---|
| Claude | `claude/<slice>` | `[Claude]` | `Claude <noreply@anthropic.com>` |
| Mistral Vibe | `vibe/<slice>-dbc11f` | `[Vibe]` | `Mistral Vibe <vibe@mistral.ai>` |
| Antigravity | `agy/<slice>` | `[Agy]` | `Antigravity <antigravity@agents.invalid>` |

A branch belongs to one slice, not to an agent: cut a new one for each slice and
delete it after the merge. Pass the author per commit with
`git -c user.name=... -c user.email=...`; never edit Git config.

When Claude commits another agent's work, the commit carries that agent's name
and a `Co-Authored-By: Claude` line, and contains only that agent's changes.
Anything Claude changes itself goes in a separate `[Claude]` commit.

Do not rewrite or force-push another agent's branch.

## Project roles

- **Claude (tech lead):** writes briefs and contracts, owns the UE5 code and
  coordinate math, runs acceptance checks on real data.
- **Mistral:** implements scripts, parsers, and batch jobs, on Vibe's default
  model.
- **Antigravity (independent reviewer):** reviews Claude's PRs, and implements
  repository tooling and CI slices.

The author of a PR never reviews it:

| Author | Reviewer |
|---|---|
| Claude | Antigravity |
| Mistral | Claude |
| Antigravity | Claude |

Claude commits and tests for Antigravity, and then also reviews it. If Claude had
to change the code on such a branch, it says so in the review, and the human
looks at those commits.

Every review is posted as a comment on its PR, so the record is on GitHub and
not in one agent's chat. The comment names the reviewer, the reviewed commit,
each finding with its status, and what was not verified. Claude posts it for
agents that run unattended, and includes the reviewer's full original text, so
the author of a PR never decides alone what its review says.

Posting a review needs no separate approval; pushing and merging still do. The
repository is public, so first check the text for local paths, names, email
addresses, keys, and content copied from game files. Counts are fine. If in
doubt, ask the human.

A review is advice. The reviewer checks each finding against the code before
reporting it, and the author answers every finding: fixed, or why not. If they
still disagree, the human decides.

## Workflow

These steps are for an agent that can run commands. For an agent started
unattended, Claude does every step that needs a command (see the next section).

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
   PR's branch, so an automatic fix never lands in another agent's branch.
   Re-evaluate it after retargeting.

## Running the agents from the command line

Use one worktree per slice or review, outside the main clone. Its `raw_data/` and
`staging/` are empty, so game files stay out of the agent's working folder. This
is not a barrier: an agent can still open a path it knows, so never put a path
to game data in a prompt. Never start Mistral or Antigravity in the main clone.

To implement a slice:

```bash
git fetch origin
git worktree add -b agy/<slice> ../chernarus-ue5-<slice> origin/main
git worktree remove ../chernarus-ue5-<slice>     # after the branch is pushed
```

To review a PR, without a branch. Delete the diff afterwards, because Git does
not remove a worktree that holds untracked files:

```bash
git fetch origin
git worktree add --detach ../chernarus-ue5-review origin/<branch>
git diff origin/<base>...origin/<branch> > ../chernarus-ue5-review/PR.diff
rm ../chernarus-ue5-review/PR.diff
git worktree remove ../chernarus-ue5-review
```

Measured on 2027-01-01 (`vibe` 3.2.10, `agy` 1.6.7):

| | Mistral Vibe | Antigravity |
|---|---|---|
| Implement | `vibe --prompt-file F --trust --approval-policy accept-edits --max-price 5 --time-limit 1800` | `agy -p "..." --mode accept-edits` |
| Review only | not used | `agy -p "..." --mode plan` |
| Continue a session | `--resume <session id>` | `--conversation <id>` |
| Loads `AGENTS.md` | only if the folder is trusted; `--trust` trusts it for that run | yes |
| Loads `COLLABORATION.md` | no | no |
| Shell command when unattended | denied, the run continues | denied, **the run ends with no output** |

Vibe ignores `default_approval_policy` in the project's `.vibe/config.toml` and
says so when it starts. Only the user's own Vibe settings or `--approval-policy`
count, so always pass the option.

So every prompt must:

- name the files to read: `AGENTS.md`, `COLLABORATION.md`, `docs/WORKPLAN.md` and
  the brief;
- say that shell commands will be refused, and not depend on them;
- for a review, supply the diff as a file in the worktree, and name the PR, the
  base and the commit being reviewed.

Neither agent can run tests, commit or push this way. Claude runs the tests,
commits under the agent's name on the agent's branch, and pushes only when the
human asks.

## Briefs

Claude writes one brief per slice in `docs/briefs/`. Agents are not given the
real data, so a brief must give them what the data would have shown:

- state the notation, for example which XML names are attributes;
- list the real value ranges and every exception (repeats, blanks, odd casing);
- measure the counts first and put them in the brief as acceptance checks.

Synthetic tests repeat the author's misreadings. A parser is accepted only after
it has run on the real files and matched those counts.

When a slice is finished, rewrite its brief to describe what was built, so that
no document describes an old state. Git keeps the original.

## Two machines

Push before leaving a machine, even unfinished work on its own branch, and run
`git fetch` before starting on the other one. Only GitHub is shared:
`raw_data/`, `staging/` and worktrees are local to each machine.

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
