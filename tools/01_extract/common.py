"""Shared helpers: JSON I/O, source fingerprints, and run caching."""

import hashlib
import json
from pathlib import Path
from typing import Optional

CACHE_FILENAME = ".extract_cache.json"


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint(path: Path) -> dict:
    stat = path.stat()
    return {"sha256": sha256_file(path), "mtime": stat.st_mtime, "size": stat.st_size}


def load_cache(cache_path: Path) -> dict:
    if cache_path.exists():
        return load_json(cache_path)
    return {}


def save_cache(cache_path: Path, cache: dict) -> None:
    write_json(cache_path, cache)


def is_fresh(entry: Optional[dict], source: Path) -> bool:
    """True when the source is unchanged since the cached run.

    Quick path compares mtime+size; otherwise falls back to content hash and
    refreshes the stored mtime so future runs stay on the quick path.
    """
    if not entry:
        return False
    stat = source.stat()
    if entry.get("mtime") == stat.st_mtime and entry.get("size") == stat.st_size:
        return True
    current = fingerprint(source)
    if entry.get("sha256") == current["sha256"]:
        entry["mtime"] = current["mtime"]
        entry["size"] = current["size"]
        return True
    return False
