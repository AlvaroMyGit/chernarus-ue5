"""Wrappers around external PBO/WRP extractors (e.g. Mikero's Tools).

Binary .pbo/.wrp payloads are never parsed in Python or dumped into LLM
context (AGENTS.md section 6). These wrappers only build and execute the
external extractor command, with the same dry-run and caching guardrails as
the placements pipeline.
"""

import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Optional, Sequence

from common import CACHE_FILENAME, fingerprint, is_fresh, load_cache, save_cache

UNPACK_CANDIDATES = ["pboExtract", "PboExtract", "pbo_unpack"]
HEIGHTMAP_CANDIDATES = ["wrpExtract", "WrpTool", "wrp_tool"]


def discover_extractor(cmd_template: Optional[str], candidates: Sequence[str]) -> str:
    if cmd_template:
        return cmd_template
    for candidate in candidates:
        if shutil.which(candidate):
            return f"{candidate} {{input}} {{output}}"
    raise SystemExit(
        f"no extractor found on PATH (looked for: {', '.join(candidates)}).\n"
        "Install the external extraction tools (see tools/01_extract/README.md) "
        "or pass an explicit command, e.g.:\n"
        "  --extractor-cmd 'PboExtract {input} {output}'"
    )


def run_external(
    source: Path,
    output: Path,
    cmd_template: Optional[str],
    candidates: Sequence[str],
    dry_run: bool = False,
    force: bool = False,
) -> dict:
    if not source.exists():
        raise SystemExit(f"source file not found: {source}")

    extractor = discover_extractor(cmd_template, candidates)
    command = [
        part.format(input=str(source), output=str(output))
        for part in shlex.split(extractor)
    ]
    report = {
        "source": str(source),
        "output": str(output),
        "command": command,
        "dry_run": dry_run,
    }
    if dry_run:
        return report

    cache_path = output.parent / CACHE_FILENAME
    cache = load_cache(cache_path)
    key = str(output)
    if not force and is_fresh(cache.get(key), source) and output.exists():
        report["skipped"] = True
        return report

    output.mkdir(parents=True, exist_ok=True)
    subprocess.run(command, check=True)
    cache[key] = fingerprint(source)
    save_cache(cache_path, cache)
    report["skipped"] = False
    return report
