# Repository game-file safeguard hooks

This repository is public and must never contain DayZ game files, converted
assets, or loot data. `.gitignore` catches the usual folders and extensions,
but `git add -f` or a file type it does not list can slip past it. CI runs the
check on every pull request and push to `main`, but by the time CI reports a
problem the file is already published.

The `pre-push` hook runs the same script (`check_game_files.py`) locally before
a push leaves your machine.

## What is blocked

`check_game_files.py` refuses any file that matches one of these rules:

1. Forbidden extensions (case-insensitive): `.pbo`, `.wrp`, `.p3d`, `.paa`,
   `.rvmat`, `.fbx`, `.r16`, `.npy`, `.uasset`, `.umap`, `.bisign`, `.bikey`.
2. Any file under a `raw_data/` or `staging/` folder at any depth, except
   `.gitkeep`.
3. Any `.xml` file, unless explicitly listed in `game_files_allowlist.txt`.
4. Any file larger than 2 MiB, unless explicitly listed in
   `game_files_allowlist.txt`.
5. Any file whose first bytes match a game-format signature (`OPRW`, `8WVR`,
   `ODOL`, `MLOD`, or `\x00raP`), regardless of filename.

Rules 1, 2, and 5 can never be allowlisted.

## Enabling the hook

Git does not activate hooks automatically on clone. Run this once per clone,
on each machine:

```sh
git config core.hooksPath tools/hooks
```

On Linux, make sure `tools/hooks/pre-push` keeps its executable bit (`100755`).

`git push --no-verify` skips local hooks, so the CI `game-files` check stays
necessary as a backstop. Never use `--no-verify` to push a game file.

## Allowlist

`tools/hooks/game_files_allowlist.txt` lists repository-relative paths using
forward slashes, one per line. Lines starting with `#` and blank lines are
ignored, and matching is exact and case-sensitive. It starts empty.

## Fixing a refused file

If a file is refused:

1. Remove it from git without deleting your local copy:

   ```sh
   git rm --cached <path>
   ```

2. Add a matching pattern to `.gitignore`, or move the file under `raw_data/`
   or `staging/`.
3. If the file was already committed in an earlier commit being pushed, remove
   it from that commit before pushing again.

## Testing

Check all currently tracked files:

```sh
uv run --project tools python tools/hooks/check_game_files.py --all
```

(Or use `python3 tools/hooks/check_game_files.py --all`; the script uses only
the Python 3.11+ standard library.)

Run the automated test suite (uses temporary repositories under pytest's
`tmp_path`):

```sh
cd tools && uv run pytest tests/test_check_game_files.py
```

To test the `pre-push` script directly without pushing, pipe a pre-push line
into it:

```sh
printf 'refs/heads/test %s refs/heads/test %s\n' \
  "$(git rev-parse HEAD)" \
  "0000000000000000000000000000000000000000" \
  | ./tools/hooks/pre-push
```
