# Brief C2: repository safeguards

Owner: Antigravity. Reviewer: Claude. Tech lead: Claude.

- Branch: `agy/repo-safeguards`, cut from `claude/a3-c2-briefs` (stacked on the
  PR that adds this brief). Record the base SHA in the PR.
- Read first: `AGENTS.md`, `COLLABORATION.md`, `docs/WORKPLAN.md` (the "To do"
  list and the ownership table), `.github/workflows/ci.yml`, `.gitignore`.

You cannot run commands in this run. Claude runs the tests and the checks, and
commits and pushes under your name. So write code that is simple enough to
review by reading, and tests that run without network access.

## Goal

The repository is public and holds no game files. Today only `.gitignore`
guards that, and `git add -f` or a file type it does not list gets past it. Add
two more layers (a CI check and a local pre-push hook that share one script),
lint the Python, and make the CI token read-only.

## Owned files

- `.github/workflows/ci.yml` (and new files under `.github/workflows/` if you
  need them)
- `.gitignore` (only to add patterns for the same file types as the check)
- `tools/hooks/**`: `check_game_files.py`, `pre-push`, `README.md`,
  `game_files_allowlist.txt`
- `tools/tests/test_check_game_files.py`
- `tools/pyproject.toml`: **only** the `ruff` dev dependency and a `[tool.ruff]`
  section. Claude regenerates `uv.lock` afterwards. Nobody else edits
  `pyproject.toml` while this slice is open (slice A3 needs no dependency).

Do not touch anything else. Not `tools/01_extract/**`, `tools/02_blender_convert/**`,
`tools/04_cle_parser/**`, `tools/checks/**` (Claude), `docs/**`, `ChernarusUE5/**`.

## 1. `tools/hooks/check_game_files.py`

Standard library only, Python 3.11 or newer, no network. It decides whether a
list of files may be committed, and is used by CI and by the hook.

**Rules.** A file is refused when any of these holds. Report the path and the
rule, never the file's contents.

1. Its extension, compared with letter case ignored, is one of: `.pbo`, `.wrp`,
   `.p3d`, `.paa`, `.rvmat`, `.fbx`, `.r16`, `.npy`, `.uasset`, `.umap`,
   `.bisign`, `.bikey`.
2. It sits under a `raw_data/` or `staging/` folder at any depth, except a file
   named `.gitkeep`.
3. It ends in `.xml`, unless its path is listed in the allowlist. (No `.xml`
   file is tracked today. The loot economy files are `.xml` and must stay out.)
4. It is larger than 2 MiB, unless listed in the allowlist. (The largest tracked
   file today is well below that.)
5. Its first bytes are a game-format signature, whatever the name says: `OPRW`
   (world file), `8WVR`, `ODOL` or `MLOD` (models), or `\x00raP` (rapified
   config or material). Read at most 8 bytes per file. A missing, unreadable or
   empty file is not an error for this rule.

**Allowlist.** `tools/hooks/game_files_allowlist.txt`: one repository-relative
path per line, `#` starts a comment, blank lines are ignored, forward slashes,
letter case compared exactly. It starts empty (comments only). Allowing a path
skips rules 3 and 4 only. Rules 1, 2 and 5 can never be allowlisted.

**Modes.**

- `--all`: check every file from `git ls-files`.
- `--range A..B` (or `--base REF`, checking the files changed between `REF` and
  `HEAD`): check the files added or modified in that range (skip deletions).
- `--pre-push`: read git's pre-push input from stdin, lines of `<local ref>
  <local sha> <remote ref> <remote sha>`, and check the files added or modified
  in the commits being pushed. For a new remote branch (remote sha all zeros)
  use the commits that no remote-tracking branch has yet
  (`git rev-list <local sha> --not --remotes`). For a deleted ref (local sha all
  zeros) check nothing.
- `--paths FILE...`: check the named files (used by the tests).

Read file contents from the working tree for `--all` and `--paths`, and from
git's object store (`git show <sha>:<path>`, or `git cat-file`) for ranges, so
that a file deleted again later in the range is still judged by what was pushed.
Handle paths with spaces and non-ASCII characters (use `-z` output).

**Output and exit codes.** Exit 0 when nothing is refused. Exit 1 when something
is refused, printing one line per file: `REFUSED <path> (<rule>)`, then a short
text: what the check protects and that the fix is `git rm --cached <path>` and
the correct ignore pattern (never `--no-verify` for a game file). Exit 2 for a
usage or git error, one error line, no traceback. No absolute paths, user names
or machine names in any output.

## 2. `tools/hooks/pre-push` and `tools/hooks/README.md`

- `pre-push`: a POSIX `sh` script that runs in Git Bash on Windows and on Linux.
  It changes to the repository root and runs the checker with `--pre-push`,
  passing stdin through. Use `uv run --project tools python tools/hooks/check_game_files.py
  --pre-push` when `uv` exists, and plain `python3` otherwise. If neither
  exists, print why and exit 1, so it never passes silently.
- The README explains, in plain language: why (public repository, CI reports
  after the file is already out), how to enable it on each machine with
  `git config core.hooksPath tools/hooks` (the human runs this once per clone;
  you do not), that `git push --no-verify` skips it so CI stays necessary, and
  how to test it.

## 3. CI (`.github/workflows/ci.yml`)

- Top-level `permissions: contents: read`.
- Keep the existing `pytest` job as it is, apart from anything below.
- Add a job `game-files` that checks out with `fetch-depth: 0` and runs the
  checker: `--all` on every run, plus `--base origin/<base ref>` on pull
  requests. It needs only Python, so it must not depend on `uv sync`.
- Add ruff: a job (or step) `ruff` that runs `uv run ruff check .` from `tools/`.
  Do not add `ruff format --check`. Configure ruff in `tools/pyproject.toml`
  with a small rule set: `select = ["E4", "E7", "E9", "F"]`, `line-length = 100`,
  and `extend-exclude` for nothing else. Claude runs ruff on the existing code
  first and reports what it finds; fixing existing files belongs to their owners,
  in other PRs. Do not reformat or edit any file outside your owned list.
- Add `concurrency` so a new push cancels the older run of the same pull request.
- Do not add secrets, write permissions, third-party actions beyond the ones
  already used (`actions/checkout`, `astral-sh/setup-uv`), or network calls from
  the checker.

## 4. `.gitignore`

Add the extensions that rule 1 lists and `.gitignore` lacks (`.bisign`,
`.bikey`), with the same case-insensitive form as the existing lines. Do not
remove or reorder anything else.

## Acceptance checks

Tests you write in `tools/tests/test_check_game_files.py` (Claude runs them).
They build throwaway git repositories under `tmp_path` with `git init`, and set
the author through environment variables, never through git config:

1. Each extension in rule 1 is refused, in lower and upper case and mixed case.
2. `raw_data/x.json` and `a/b/staging/y.png` are refused, `raw_data/.gitkeep` is
   allowed.
3. `.xml` is refused, and allowed when listed; a listed `.p3d` is still refused.
4. A 2 MiB file passes, 2 MiB plus one byte is refused, and allowlisting it
   passes.
5. A file named `notes.txt` whose first bytes are each signature in rule 5 is
   refused; a small text file and an empty file pass.
6. `--range` and `--pre-push`: a game file added in one commit and removed in the
   next, inside the pushed range, is still refused. A new branch, a branch
   update and a deleted ref each behave as described above.
7. Paths with spaces and non-ASCII characters work.
8. Exit codes 0, 1 and 2, and that the output holds no absolute path and none of
   the file's contents.
9. `.gitignore` parity: every extension in rule 1 is also matched by an existing
   pattern in `.gitignore` (read the file in the test).

Checks Claude runs on the real repository:

| Check | Expected |
|---|---|
| `check_game_files.py --all` on `main` | exit 0, nothing refused |
| the same, after `git add -f` of a renamed copy of a game file's first bytes | exit 1 |
| `uv run ruff check .` in `tools/` | Claude reports the findings; no failure from your config itself |
| `uv run pytest` | all tests pass, including yours |

## Not in this slice

GitHub repository settings (branch protection, auto-delete of branches): the
human does those. The real-data count check (`tools/checks/`, Claude). Fixes in
`tools/01_extract/` (Mistral). Any change to the files other agents own.

## Hand-off

The PR uses `.github/PULL_REQUEST_TEMPLATE.md`, the title starts with `[Agy]`, it
names the base PR and head SHA, and it lists what you could not verify. Do not
commit or push: Claude does that under your name. Claude reviews the PR.
