#!/usr/bin/env python3
"""Refuse DayZ game files, generated data, and oversized blobs before push or in CI."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
from pathlib import PurePosixPath
from pathlib import PureWindowsPath
import stat
import subprocess
import sys
from typing import Sequence

FORBIDDEN_EXTENSIONS: tuple[str, ...] = (
    ".pbo",
    ".wrp",
    ".p3d",
    ".paa",
    ".rvmat",
    ".fbx",
    ".r16",
    ".npy",
    ".uasset",
    ".umap",
    ".bisign",
    ".bikey",
)

FORBIDDEN_DIRS: frozenset[str] = frozenset({"raw_data", "staging"})
MAX_FILE_SIZE_BYTES = 2 * 1024 * 1024
SIGNATURE_READ_BYTES = 8
ALLOWLIST_REL_PATH = PurePosixPath("tools/hooks/game_files_allowlist.txt")

GAME_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"OPRW", "OPRW"),
    (b"8WVR", "8WVR"),
    (b"ODOL", "ODOL"),
    (b"MLOD", "MLOD"),
    (b"\x00raP", "raP"),
)

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_CAT_FILE_BATCH_SIZE = 200
_READ_CHUNK_SIZE = 65536


class CheckError(Exception):
    """Expected usage, allowlist, or git error (reported as one line, exit 2)."""


@dataclass(frozen=True)
class GitEntry:
    path: str
    mode: str
    oid: str


@dataclass(frozen=True)
class Refusal:
    path: str
    rule: str


class OneLineArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that raises CheckError instead of printing multi-line usage."""

    def error(self, message: str) -> None:
        raise CheckError(message)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def _single_line(text: str) -> str:
    return " ".join(text.splitlines()).strip()


def _is_hex_sha(value: str) -> bool:
    return len(value) in (40, 64) and all(ch in _HEX_DIGITS for ch in value)


def _is_zero_sha(value: str) -> bool:
    return bool(value) and set(value) == {"0"}


def load_allowlist(path: Path, *, required: bool) -> frozenset[str]:
    if not path.exists():
        if required:
            raise CheckError("allowlist file not found")
        return frozenset()
    if not path.is_file():
        raise CheckError("allowlist path is not a file")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CheckError("failed to read allowlist file") from exc

    entries: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        entries.add(line)
    return frozenset(entries)


def check_path_rules(rule_path: str) -> str | None:
    """Check non-allowlistable path rules (rules 1 and 2)."""
    parts = rule_path.split("/")
    filename = parts[-1]
    name_lower = filename.lower()

    for ext in FORBIDDEN_EXTENSIONS:
        if name_lower.endswith(ext):
            return f"forbidden extension {ext}"

    if filename != ".gitkeep":
        for folder in parts[:-1]:
            if folder.lower() in FORBIDDEN_DIRS:
                return f"forbidden directory {folder.lower()}/"

    return None


def check_content_and_allowlistable_rules(
    rule_path: str,
    size: int | None,
    header: bytes,
    allowlist: frozenset[str],
) -> str | None:
    """Check rule 5 (un-allowlistable), then rules 3 and 4 (allowlistable)."""
    for sig_bytes, label in GAME_SIGNATURES:
        if header.startswith(sig_bytes):
            return f"game-format signature {label}"

    if rule_path in allowlist:
        return None

    name_lower = rule_path.rsplit("/", 1)[-1].lower()
    if name_lower.endswith(".xml"):
        return "disallowed .xml file"

    if size is not None and size > MAX_FILE_SIZE_BYTES:
        return "file exceeds 2 MiB limit"

    return None


def run_git(
    repo_root: Path | None,
    args: Sequence[str],
    error_message: str,
    *,
    stdin_bytes: bytes | None = None,
) -> bytes:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=repo_root,
            input=stdin_bytes,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise CheckError("git executable not found") from exc
    except OSError as exc:
        raise CheckError(error_message) from exc
    if result.returncode != 0:
        raise CheckError(error_message)
    return result.stdout


def find_repo_root(*, required: bool) -> Path | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            check=False,
        )
    except FileNotFoundError as exc:
        if required:
            raise CheckError("git executable not found") from exc
        return None
    except OSError as exc:
        if required:
            raise CheckError("failed to locate git repository") from exc
        return None
    if result.returncode != 0:
        if required:
            raise CheckError("not inside a git repository")
        return None
    root_str = result.stdout.decode("utf-8", errors="surrogateescape").strip()
    if not root_str:
        if required:
            raise CheckError("not inside a git repository")
        return None
    return Path(root_str)


def verify_commit(repo_root: Path, ref: str) -> str:
    if not ref or ref.startswith("-"):
        raise CheckError("invalid git revision")
    out = run_git(
        repo_root,
        ["rev-parse", "--verify", f"{ref}^{{commit}}"],
        f"unknown git revision '{_single_line(ref)}'",
    )
    return out.decode("ascii", errors="strict").strip()


def parse_diff_tree_raw(data: bytes) -> list[GitEntry]:
    if not data:
        return []
    tokens = data.split(b"\x00")
    entries: list[GitEntry] = []
    idx = 0
    while idx < len(tokens):
        header = tokens[idx].lstrip(b"\r\n")
        idx += 1
        if not header or not header.startswith(b":"):
            continue
        if idx >= len(tokens):
            raise CheckError("unexpected git diff-tree output")
        raw_path = tokens[idx]
        idx += 1
        try:
            header_str = header.decode("ascii", errors="strict")
        except UnicodeDecodeError as exc:
            raise CheckError("unexpected git diff-tree output") from exc
        colons = len(header_str) - len(header_str.lstrip(":"))
        fields = header_str[colons:].split()
        if len(fields) != 2 * (colons + 1) + 1:
            raise CheckError("unexpected git diff-tree output")
        new_mode = fields[colons]
        new_oid = fields[2 * colons + 1]
        status = fields[-1]
        if new_mode == "000000" or set(status) == {"D"}:
            continue
        path = raw_path.decode("utf-8", errors="surrogateescape")
        entries.append(GitEntry(path=path, mode=new_mode, oid=new_oid))
    return entries


def collect_entries_for_rev_list(repo_root: Path, rev_args: Sequence[str]) -> list[GitEntry]:
    out = run_git(
        repo_root,
        ["rev-list", "--parents", *rev_args],
        "failed to list commits in range",
    )
    single_commits: list[str] = []
    merge_commits: list[str] = []
    for raw_line in out.splitlines():
        parts = raw_line.decode("ascii", errors="strict").split()
        if not parts:
            continue
        if len(parts) > 2:
            merge_commits.append(parts[0])
        else:
            single_commits.append(parts[0])

    entries: list[GitEntry] = []
    if single_commits:
        payload = ("\n".join(single_commits) + "\n").encode("ascii")
        diff_out = run_git(
            repo_root,
            [
                "diff-tree",
                "--root",
                "--no-commit-id",
                "--raw",
                "--no-renames",
                "--no-abbrev",
                "--diff-filter=ACMRT",
                "-r",
                "-z",
                "--stdin",
            ],
            "failed to inspect commit changes with git",
            stdin_bytes=payload,
        )
        entries.extend(parse_diff_tree_raw(diff_out))

    if merge_commits:
        payload = ("\n".join(merge_commits) + "\n").encode("ascii")
        diff_out = run_git(
            repo_root,
            [
                "diff-tree",
                "--cc",
                "--no-commit-id",
                "--raw",
                "--no-renames",
                "--no-abbrev",
                "-r",
                "-z",
                "--stdin",
            ],
            "failed to inspect merge commit changes with git",
            stdin_bytes=payload,
        )
        entries.extend(parse_diff_tree_raw(diff_out))

    return entries


def read_git_blobs(repo_root: Path, oids: Sequence[str]) -> dict[str, tuple[int | None, bytes]]:
    results: dict[str, tuple[int | None, bytes]] = {}
    for start in range(0, len(oids), _CAT_FILE_BATCH_SIZE):
        chunk = oids[start : start + _CAT_FILE_BATCH_SIZE]
        payload = ("\n".join(chunk) + "\n").encode("ascii")
        try:
            proc = subprocess.Popen(
                ["git", "cat-file", "--batch"],
                cwd=repo_root,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise CheckError("git executable not found") from exc
        except OSError as exc:
            raise CheckError("failed to read git object store") from exc

        try:
            if proc.stdin is None or proc.stdout is None:
                raise CheckError("failed to open git object stream")
            proc.stdin.write(payload)
            proc.stdin.close()
            for oid in chunk:
                header = proc.stdout.readline()
                if not header:
                    raise CheckError("unexpected end of git cat-file output")
                parts = header.rstrip(b"\r\n").split()
                if len(parts) >= 2 and parts[1] == b"missing":
                    results[oid] = (None, b"")
                    continue
                if len(parts) != 3:
                    raise CheckError("unexpected git cat-file output")
                obj_type = parts[1]
                try:
                    obj_size = int(parts[2])
                except ValueError as exc:
                    raise CheckError("unexpected git cat-file size") from exc

                prefix = bytearray()
                remaining = obj_size
                while remaining > 0:
                    data = proc.stdout.read(min(remaining, _READ_CHUNK_SIZE))
                    if not data:
                        raise CheckError("unexpected end of git cat-file output")
                    if len(prefix) < SIGNATURE_READ_BYTES:
                        need = SIGNATURE_READ_BYTES - len(prefix)
                        prefix.extend(data[:need])
                    remaining -= len(data)

                trailing = proc.stdout.read(1)
                if trailing != b"\n":
                    raise CheckError("unexpected git cat-file separator")

                if obj_type == b"blob":
                    results[oid] = (obj_size, bytes(prefix))
                else:
                    results[oid] = (None, b"")

            if proc.wait() != 0:
                raise CheckError("failed to read git object store")
        finally:
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    return results


def read_working_tree_info(path: Path) -> tuple[int | None, bytes]:
    try:
        st = os.lstat(path)
    except OSError:
        return None, b""
    if not stat.S_ISREG(st.st_mode):
        return None, b""
    try:
        with path.open("rb") as handle:
            header = handle.read(SIGNATURE_READ_BYTES)
    except OSError:
        return st.st_size, b""
    return st.st_size, header


def resolve_cli_path(raw: str, repo_root: Path | None) -> tuple[str, str, Path]:
    """Return (rule_path, display_path, fs_path) without leaking absolute paths."""
    fs_path = Path(raw)
    is_abs = fs_path.is_absolute() or raw.startswith("/") or PureWindowsPath(raw).is_absolute()

    if is_abs:
        resolved = fs_path.resolve()
        bases = [base.resolve() for base in (repo_root, Path.cwd()) if base is not None]
        for base in bases:
            try:
                rel = resolved.relative_to(base).as_posix()
                return rel, rel, fs_path
            except ValueError:
                continue
        normalized = raw.replace("\\", "/")
        return normalized, PurePosixPath(normalized).name, fs_path

    if repo_root is not None:
        try:
            rel = fs_path.resolve().relative_to(repo_root.resolve()).as_posix()
            return rel, rel, fs_path
        except ValueError:
            pass

    normalized = raw.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized, normalized, fs_path


def evaluate_git_entries(
    repo_root: Path,
    entries: Sequence[GitEntry],
    allowlist: frozenset[str],
) -> list[Refusal]:
    refused_by_path: dict[str, str] = {}
    pending: list[GitEntry] = []
    seen_pending: set[tuple[str, str, str]] = set()

    for entry in entries:
        if entry.path in refused_by_path:
            continue
        rule = check_path_rules(entry.path)
        if rule is not None:
            refused_by_path[entry.path] = rule
            continue
        key = (entry.path, entry.mode, entry.oid)
        if key not in seen_pending:
            seen_pending.add(key)
            pending.append(entry)

    oids_to_read = sorted(
        {
            entry.oid
            for entry in pending
            if entry.path not in refused_by_path and entry.mode in ("100644", "100755")
        }
    )
    blob_info = read_git_blobs(repo_root, oids_to_read) if oids_to_read else {}

    for entry in pending:
        if entry.path in refused_by_path:
            continue
        if entry.mode in ("100644", "100755"):
            size, header = blob_info.get(entry.oid, (None, b""))
        else:
            size, header = None, b""
        rule = check_content_and_allowlistable_rules(entry.path, size, header, allowlist)
        if rule is not None:
            refused_by_path[entry.path] = rule

    return [Refusal(path=p, rule=refused_by_path[p]) for p in sorted(refused_by_path)]


def check_all(repo_root: Path, allowlist: frozenset[str]) -> list[Refusal]:
    out = run_git(repo_root, ["ls-files", "-z"], "failed to list tracked files with git")
    paths = sorted(
        {token.decode("utf-8", errors="surrogateescape") for token in out.split(b"\x00") if token}
    )
    refusals: list[Refusal] = []
    for rel_path in paths:
        rule = check_path_rules(rel_path)
        if rule is None:
            size, header = read_working_tree_info(repo_root / rel_path)
            rule = check_content_and_allowlistable_rules(rel_path, size, header, allowlist)
        if rule is not None:
            refusals.append(Refusal(path=rel_path, rule=rule))
    return refusals


def check_paths(
    raw_paths: Sequence[str],
    repo_root: Path | None,
    allowlist: frozenset[str],
) -> list[Refusal]:
    refused_by_display: dict[str, str] = {}
    for raw in raw_paths:
        rule_path, display_path, fs_path = resolve_cli_path(raw, repo_root)
        if display_path in refused_by_display:
            continue
        rule = check_path_rules(rule_path)
        if rule is None:
            size, header = read_working_tree_info(fs_path)
            rule = check_content_and_allowlistable_rules(rule_path, size, header, allowlist)
        if rule is not None:
            refused_by_display[display_path] = rule
    return [Refusal(path=p, rule=refused_by_display[p]) for p in sorted(refused_by_display)]


def check_range(repo_root: Path, range_spec: str, allowlist: frozenset[str]) -> list[Refusal]:
    if ".." not in range_spec or "..." in range_spec:
        raise CheckError("invalid range; expected A..B")
    left, right = range_spec.split("..", 1)
    if not left or not right or ".." in right:
        raise CheckError("invalid range; expected A..B")
    left_sha = verify_commit(repo_root, left)
    right_sha = verify_commit(repo_root, right)
    entries = collect_entries_for_rev_list(repo_root, [f"{left_sha}..{right_sha}"])
    return evaluate_git_entries(repo_root, entries, allowlist)


def check_base(repo_root: Path, base_ref: str, allowlist: frozenset[str]) -> list[Refusal]:
    base_sha = verify_commit(repo_root, base_ref)
    head_sha = verify_commit(repo_root, "HEAD")
    entries = collect_entries_for_rev_list(repo_root, [f"{base_sha}..{head_sha}"])
    return evaluate_git_entries(repo_root, entries, allowlist)


def parse_pre_push_lines(text: str) -> list[tuple[str, str, str, str]]:
    refs: list[tuple[str, str, str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 4:
            raise CheckError("invalid pre-push input line; expected 4 fields")
        local_ref, local_sha, remote_ref, remote_sha = parts
        if not _is_hex_sha(local_sha) or not _is_hex_sha(remote_sha):
            raise CheckError("invalid commit SHA in pre-push input")
        refs.append((local_ref, local_sha, remote_ref, remote_sha))
    return refs


def check_pre_push(repo_root: Path, stdin_text: str, allowlist: frozenset[str]) -> list[Refusal]:
    refs = parse_pre_push_lines(stdin_text)
    entries: list[GitEntry] = []
    for _local_ref, local_sha, _remote_ref, remote_sha in refs:
        if _is_zero_sha(local_sha):
            continue
        if _is_zero_sha(remote_sha):
            rev_args = [local_sha, "--not", "--remotes"]
        else:
            rev_args = [f"{remote_sha}..{local_sha}"]
        entries.extend(collect_entries_for_rev_list(repo_root, rev_args))
    return evaluate_git_entries(repo_root, entries, allowlist)


def print_refusals(refusals: Sequence[Refusal]) -> None:
    for item in refusals:
        print(f"REFUSED {item.path} ({item.rule})")
    print()
    print(
        "This repository is public and must not contain DayZ game files, converted "
        "assets, or files larger than 2 MiB. To fix a refused file, remove it from "
        "git with:\n"
        "  git rm --cached <path>\n"
        "and add the matching ignore pattern to .gitignore (or keep the file under "
        "raw_data/ or staging/). Never bypass this check with git push --no-verify "
        "for a game file."
    )


def build_parser() -> OneLineArgumentParser:
    parser = OneLineArgumentParser(
        description="Check repository files against DayZ game-file safeguards.",
        add_help=True,
    )
    parser.add_argument(
        "--allowlist",
        default=None,
        help="Optional allowlist path (defaults to tools/hooks/game_files_allowlist.txt).",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--all", action="store_true", help="Check all tracked files.")
    mode.add_argument(
        "--range",
        dest="range_spec",
        metavar="A..B",
        help="Check files added or modified in commit range A..B.",
    )
    mode.add_argument(
        "--base",
        metavar="REF",
        help="Check files added or modified between REF and HEAD.",
    )
    mode.add_argument(
        "--pre-push",
        action="store_true",
        help="Read git pre-push ref updates from stdin and check commits being pushed.",
    )
    mode.add_argument(
        "--paths",
        nargs="+",
        metavar="FILE",
        help="Check the named files from the working tree.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    try:
        parser = build_parser()
        args = parser.parse_args(argv)

        needs_git = not args.paths
        repo_root = find_repo_root(required=needs_git)

        if args.allowlist is not None:
            allowlist = load_allowlist(Path(args.allowlist), required=True)
        elif repo_root is not None:
            allowlist = load_allowlist(repo_root / ALLOWLIST_REL_PATH, required=False)
        else:
            allowlist = frozenset()

        if args.all:
            if repo_root is None:
                raise CheckError("not inside a git repository")
            refusals = check_all(repo_root, allowlist)
        elif args.range_spec is not None:
            if repo_root is None:
                raise CheckError("not inside a git repository")
            refusals = check_range(repo_root, args.range_spec, allowlist)
        elif args.base is not None:
            if repo_root is None:
                raise CheckError("not inside a git repository")
            refusals = check_base(repo_root, args.base, allowlist)
        elif args.pre_push:
            if repo_root is None:
                raise CheckError("not inside a git repository")
            refusals = check_pre_push(repo_root, sys.stdin.read(), allowlist)
        else:
            refusals = check_paths(args.paths, repo_root, allowlist)

        if refusals:
            print_refusals(refusals)
            return 1
        return 0
    except CheckError as exc:
        print(f"error: {_single_line(str(exc))}", file=sys.stderr)
        return 2
    except OSError:
        print("error: I/O error while checking files", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
