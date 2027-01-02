import fnmatch
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOKS_DIR = REPO_ROOT / "tools" / "hooks"
SCRIPT = HOOKS_DIR / "check_game_files.py"
sys.path.insert(0, str(HOOKS_DIR))

import check_game_files  # noqa: E402

ZERO_SHA = "0" * 40
TWO_MIB = 2 * 1024 * 1024
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test Author",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def mixed_case(ext: str) -> str:
    chars = []
    upper = True
    for ch in ext:
        if ch.isalpha():
            chars.append(ch.upper() if upper else ch.lower())
            upper = not upper
        else:
            chars.append(ch)
    return "".join(chars)


def case_variants(ext: str) -> list[str]:
    return [ext.lower(), ext.upper(), mixed_case(ext)]


def run_git(cwd: Path, *args: str) -> str:
    env = dict(os.environ)
    env.update(GIT_ENV)
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.stdout


def filesystem_ignores_case(directory: Path) -> bool:
    """True where `A` and `a` are the same file (Windows, default macOS).

    There, a test cannot create two files that differ only in letter case, and
    the checker reports a path the way the disk spells it.
    """
    probe = directory / "CaseProbe"
    probe.write_bytes(b"")
    try:
        return (directory / "caseprobe").exists()
    finally:
        probe.unlink()


def init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    run_git(path, "init")
    return path


def commit_file(repo: Path, rel_path: str, content: bytes, message: str) -> str:
    full = repo / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(content)
    run_git(repo, "add", "-f", "--", rel_path)
    run_git(repo, "commit", "-m", message)
    return run_git(repo, "rev-parse", "HEAD").strip()


def run_checker(
    cwd: Path,
    *args: str,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def write_allowlist(repo: Path, lines: list[str]) -> Path:
    allowlist = repo / "tools" / "hooks" / "game_files_allowlist.txt"
    allowlist.parent.mkdir(parents=True, exist_ok=True)
    allowlist.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return allowlist


def load_gitignore_patterns() -> list[str]:
    text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    patterns = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        patterns.append(line)
    return patterns


@pytest.mark.parametrize("ext", check_game_files.FORBIDDEN_EXTENSIONS)
def test_rule_1_forbidden_extensions_all_cases(tmp_path, ext):
    repo = init_repo(tmp_path / "repo")
    for idx, variant in enumerate(case_variants(ext)):
        name = f"asset_{idx}{variant}"
        (repo / name).write_bytes(b"small")
        result = run_checker(repo, "--paths", name)
        assert result.returncode == 1
        assert f"REFUSED {name} (" in result.stdout


def test_rule_1_dotfile_and_harmless_extensions(tmp_path):
    repo = init_repo(tmp_path / "repo")
    (repo / ".p3d").write_bytes(b"small")
    (repo / "model.p3d.txt").write_bytes(b"small")
    result = run_checker(repo, "--paths", ".p3d", "model.p3d.txt")
    assert result.returncode == 1
    assert "REFUSED .p3d (" in result.stdout
    assert "model.p3d.txt" not in result.stdout


def test_rule_2_forbidden_dirs_and_gitkeep(tmp_path):
    repo = init_repo(tmp_path / "repo")
    for rel in (
        "raw_data/x.json",
        "a/b/staging/y.png",
        "RAW_DATA/upper.txt",
        "raw_data/.gitkeep",
        "a/b/staging/.gitkeep",
    ):
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"")

    result = run_checker(
        repo,
        "--paths",
        "raw_data/x.json",
        "a/b/staging/y.png",
        "RAW_DATA/upper.txt",
        "raw_data/.gitkeep",
        "a/b/staging/.gitkeep",
    )
    assert result.returncode == 1
    assert "REFUSED raw_data/x.json (" in result.stdout
    assert "REFUSED a/b/staging/y.png (" in result.stdout
    assert "REFUSED raw_data/upper.txt (" in result.stdout.replace("RAW_DATA", "raw_data")
    assert ".gitkeep" not in result.stdout

    file_named_raw = init_repo(tmp_path / "repo_file")
    (file_named_raw / "raw_data").write_bytes(b"ok")
    assert run_checker(file_named_raw, "--paths", "raw_data").returncode == 0


def test_rule_3_xml_and_allowlist_rules(tmp_path):
    repo = init_repo(tmp_path / "repo")
    write_allowlist(
        repo,
        [
            "# Comment line",
            "",
            "docs/allowed.xml",
            "docs/listed.p3d",
            "raw_data/listed.xml",
        ],
    )
    for rel in (
        "docs/blocked.xml",
        "docs/allowed.xml",
        "docs/ALLOWED.xml",
        "docs/listed.p3d",
        "raw_data/listed.xml",
    ):
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"<ok/>\n")

    result = run_checker(
        repo,
        "--paths",
        "docs/blocked.xml",
        "docs/allowed.xml",
        "docs/ALLOWED.xml",
        "docs/listed.p3d",
        "raw_data/listed.xml",
    )
    assert result.returncode == 1
    assert "REFUSED docs/blocked.xml (" in result.stdout
    if not filesystem_ignores_case(tmp_path):
        assert "REFUSED docs/ALLOWED.xml (" in result.stdout
    assert "REFUSED docs/listed.p3d (" in result.stdout
    assert "REFUSED raw_data/listed.xml (" in result.stdout
    assert "docs/allowed.xml" not in result.stdout


def test_rule_4_size_limit_and_allowlist(tmp_path):
    repo = init_repo(tmp_path / "repo")
    exact = repo / "exact.bin"
    over = repo / "over.bin"
    exact.write_bytes(b"a" * TWO_MIB)
    over.write_bytes(b"a" * (TWO_MIB + 1))

    assert run_checker(repo, "--paths", "exact.bin").returncode == 0

    refused = run_checker(repo, "--paths", "over.bin")
    assert refused.returncode == 1
    assert "REFUSED over.bin (" in refused.stdout

    write_allowlist(repo, ["over.bin"])
    assert run_checker(repo, "--paths", "over.bin").returncode == 0

    # Also verify size check against git object store in --range.
    base_sha = commit_file(repo, "init.txt", b"hi\n", "init")
    tip_sha = commit_file(repo, "over_in_git.bin", b"a" * (TWO_MIB + 1), "big")
    range_refused = run_checker(repo, "--range", f"{base_sha}..{tip_sha}")
    assert range_refused.returncode == 1
    assert "REFUSED over_in_git.bin (" in range_refused.stdout

    write_allowlist(repo, ["over.bin", "over_in_git.bin"])
    assert run_checker(repo, "--range", f"{base_sha}..{tip_sha}").returncode == 0


@pytest.mark.parametrize("sig_bytes,label", check_game_files.GAME_SIGNATURES)
def test_rule_5_game_signatures_refused(tmp_path, sig_bytes, label):
    repo = init_repo(tmp_path / "repo")
    notes = repo / "notes.txt"
    secret = "UNIQUE_PAYLOAD_NEVER_PRINT_98765"
    notes.write_bytes(sig_bytes + secret.encode("ascii"))

    result = run_checker(repo, "--paths", "notes.txt")
    assert result.returncode == 1
    assert "REFUSED notes.txt (" in result.stdout
    assert label in result.stdout
    assert secret not in result.stdout
    assert secret not in result.stderr

    # Signature rule cannot be bypassed via allowlist.
    write_allowlist(repo, ["notes.txt"])
    still_refused = run_checker(repo, "--paths", "notes.txt")
    assert still_refused.returncode == 1
    assert "REFUSED notes.txt (" in still_refused.stdout


def test_rule_5_text_empty_and_missing_files_pass(tmp_path):
    repo = init_repo(tmp_path / "repo")
    (repo / "notes.txt").write_text("plain text file\n", encoding="utf-8")
    (repo / "empty.txt").write_bytes(b"")
    result = run_checker(repo, "--paths", "notes.txt", "empty.txt", "missing.txt")
    assert result.returncode == 0


def test_range_catches_file_added_then_deleted(tmp_path):
    repo = init_repo(tmp_path / "repo")
    base_sha = commit_file(repo, "readme.txt", b"hello\n", "base")
    commit_file(repo, "sneaky.p3d", b"fake", "add game file")
    run_git(repo, "rm", "sneaky.p3d")
    run_git(repo, "commit", "-m", "remove game file")
    tip_sha = run_git(repo, "rev-parse", "HEAD").strip()

    assert run_checker(repo, "--all").returncode == 0

    range_res = run_checker(repo, "--range", f"{base_sha}..{tip_sha}")
    assert range_res.returncode == 1
    assert "REFUSED sneaky.p3d (" in range_res.stdout

    base_res = run_checker(repo, "--base", base_sha)
    assert base_res.returncode == 1
    assert "REFUSED sneaky.p3d (" in base_res.stdout


def test_range_catches_signature_added_then_deleted(tmp_path):
    repo = init_repo(tmp_path / "repo")
    base_sha = commit_file(repo, "readme.txt", b"hello\n", "base")
    secret = "SECRET_BLOB_CONTENT_54321"
    commit_file(repo, "disguised.txt", b"ODOL" + secret.encode("ascii"), "add disguised")
    run_git(repo, "rm", "disguised.txt")
    run_git(repo, "commit", "-m", "remove disguised")
    tip_sha = run_git(repo, "rev-parse", "HEAD").strip()

    result = run_checker(repo, "--range", f"{base_sha}..{tip_sha}")
    assert result.returncode == 1
    assert "REFUSED disguised.txt (" in result.stdout
    assert secret not in result.stdout
    assert secret not in result.stderr


def test_pre_push_new_branch_update_and_deleted_ref(tmp_path):
    repo = init_repo(tmp_path / "repo")
    remote_sha = commit_file(repo, "old_model.p3d", b"legacy", "on remote")
    run_git(repo, "update-ref", "refs/remotes/origin/main", remote_sha)

    # Clean new commit on top of remote-tracking ref.
    clean_sha = commit_file(repo, "docs.txt", b"clean\n", "clean commit")
    new_branch_clean = run_checker(
        repo,
        "--pre-push",
        stdin=f"refs/heads/feature {clean_sha} refs/heads/feature {ZERO_SHA}\n",
    )
    assert new_branch_clean.returncode == 0

    # Branch update where a game file is added then removed inside the range.
    commit_file(repo, "temp.paa", b"tex", "add temp")
    run_git(repo, "rm", "temp.paa")
    run_git(repo, "commit", "-m", "remove temp")
    bad_tip = run_git(repo, "rev-parse", "HEAD").strip()

    update_bad = run_checker(
        repo,
        "--pre-push",
        stdin=f"refs/heads/feature {bad_tip} refs/heads/feature {clean_sha}\n",
    )
    assert update_bad.returncode == 1
    assert "REFUSED temp.paa (" in update_bad.stdout

    # New branch containing bad_tip (not on any remote-tracking branch) is also refused.
    new_branch_bad = run_checker(
        repo,
        "--pre-push",
        stdin=f"refs/heads/other {bad_tip} refs/heads/other {ZERO_SHA}\n",
    )
    assert new_branch_bad.returncode == 1
    assert "REFUSED temp.paa (" in new_branch_bad.stdout

    # Deleted ref checks nothing, even when remote SHA had a game file.
    deleted_ref = run_checker(
        repo,
        "--pre-push",
        stdin=f"(delete) {ZERO_SHA} refs/heads/old {remote_sha}\n",
    )
    assert deleted_ref.returncode == 0


def test_range_catches_merge_conflict_resolution(tmp_path):
    repo = init_repo(tmp_path / "repo")
    base_sha = commit_file(repo, "shared.txt", b"base\n", "base")
    run_git(repo, "checkout", "-b", "side")
    commit_file(repo, "shared.txt", b"side\n", "side change")
    run_git(repo, "checkout", "-")
    commit_file(repo, "shared.txt", b"main\n", "main change")

    merge_proc = subprocess.run(
        ["git", "merge", "--no-commit", "--no-ff", "side"],
        cwd=repo,
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert merge_proc.returncode != 0
    (repo / "shared.txt").write_bytes(b"OPRWbadmerge")
    run_git(repo, "add", "shared.txt")
    run_git(repo, "commit", "-m", "bad merge resolution")
    tip_sha = run_git(repo, "rev-parse", "HEAD").strip()

    result = run_checker(repo, "--range", f"{base_sha}..{tip_sha}")
    assert result.returncode == 1
    assert "REFUSED shared.txt (" in result.stdout
    assert "OPRW" in result.stdout


def test_paths_with_spaces_and_non_ascii(tmp_path):
    repo = init_repo(tmp_path / "repo")
    base_sha = commit_file(repo, "my dir/café notes.txt", b"ok\n", "clean unicode")
    bad_ext = "my dir/café model.p3d"
    bad_sig = "my dir/résumé notes.txt"
    commit_file(repo, bad_ext, b"mesh", "bad ext")
    commit_file(repo, bad_sig, b"\x00raPbody", "bad sig")
    tip_sha = run_git(repo, "rev-parse", "HEAD").strip()

    all_res = run_checker(repo, "--all")
    assert all_res.returncode == 1
    assert f"REFUSED {bad_ext} (" in all_res.stdout
    assert f"REFUSED {bad_sig} (" in all_res.stdout
    assert "café notes.txt" not in all_res.stdout

    range_res = run_checker(repo, "--range", f"{base_sha}..{tip_sha}")
    assert range_res.returncode == 1
    assert f"REFUSED {bad_ext} (" in range_res.stdout
    assert f"REFUSED {bad_sig} (" in range_res.stdout

    pre_push_res = run_checker(
        repo,
        "--pre-push",
        stdin=f"refs/heads/test {tip_sha} refs/heads/test {base_sha}\n",
    )
    assert pre_push_res.returncode == 1
    assert f"REFUSED {bad_ext} (" in pre_push_res.stdout
    assert f"REFUSED {bad_sig} (" in pre_push_res.stdout

    path_res = run_checker(repo, "--paths", "my dir/café notes.txt", bad_ext)
    assert path_res.returncode == 1
    assert f"REFUSED {bad_ext} (" in path_res.stdout
    assert "café notes.txt" not in path_res.stdout


def test_exit_codes_and_no_absolute_paths_or_contents(tmp_path):
    repo = init_repo(tmp_path / "repo")
    commit_file(repo, "ok.txt", b"safe\n", "clean")
    clean = run_checker(repo, "--all")
    assert clean.returncode == 0
    assert clean.stdout == ""
    assert clean.stderr == ""

    outside = tmp_path / "outside"
    outside.mkdir()
    secret = "DO_NOT_LEAK_CONTENT_112233"
    outside_file = outside / "hidden.txt"
    outside_file.write_bytes(b"MLOD" + secret.encode("ascii"))
    refused = run_checker(repo, "--paths", str(outside_file))
    assert refused.returncode == 1
    assert "REFUSED hidden.txt (" in refused.stdout
    assert "git rm --cached" in refused.stdout
    assert "--no-verify" in refused.stdout
    assert secret not in refused.stdout
    assert secret not in refused.stderr
    assert str(tmp_path) not in refused.stdout
    assert tmp_path.as_posix() not in refused.stdout

    # Exit 2 cases: single error line, no traceback, no absolute paths.
    non_repo = tmp_path / "plain"
    non_repo.mkdir()
    error_cases = [
        (repo, (), None),
        (repo, ("--all", "--paths", "ok.txt"), None),
        (repo, ("--range", "not_a_range"), None),
        (repo, ("--base", "does_not_exist_ref"), None),
        (repo, ("--pre-push",), "bad line\n"),
        (repo, ("--all", "--allowlist", str(tmp_path / "nope.txt")), None),
        (non_repo, ("--all",), None),
    ]
    for cwd, args, stdin in error_cases:
        err = run_checker(cwd, *args, stdin=stdin)
        assert err.returncode == 2
        assert len(err.stderr.splitlines()) == 1
        assert "Traceback" not in err.stderr
        assert str(tmp_path) not in err.stderr
        assert tmp_path.as_posix() not in err.stderr


@pytest.mark.parametrize("ext", check_game_files.FORBIDDEN_EXTENSIONS)
def test_gitignore_matches_rule_1_extensions(ext):
    patterns = load_gitignore_patterns()
    for variant in case_variants(ext):
        filename = f"sample{variant}"
        assert any(fnmatch.fnmatchcase(filename, pattern) for pattern in patterns), (
            f".gitignore does not match {filename}"
        )
