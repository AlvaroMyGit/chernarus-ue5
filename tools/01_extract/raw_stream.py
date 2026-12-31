"""Streaming reader for the raw placements JSON manifest.

The normal writer puts ``tile`` before ``objects``.  Other valid top-level key
orders are handled with a bounded scan and a second streaming pass; objects are
never accumulated into a full manifest list.
"""

import json
from pathlib import Path
from typing import Iterator, Optional

from models import RawPlacement


class _JSONStream:
    """A small buffered JSON decoder for one top-level manifest object."""

    def __init__(self, path: Path, chunk_size: int = 1024 * 1024):
        self.handle = path.open("r", encoding="utf-8")
        self.chunk_size = chunk_size
        self.decoder = json.JSONDecoder()
        self.buffer = ""
        self.position = 0
        self.eof = False

    def close(self) -> None:
        self.handle.close()

    def _fill(self) -> None:
        # Discard consumed input while retaining an incomplete value at
        # ``position``.  This keeps memory bounded for large object arrays.
        if self.position:
            self.buffer = self.buffer[self.position :]
            self.position = 0
        chunk = self.handle.read(self.chunk_size)
        if chunk:
            self.buffer += chunk
        else:
            self.eof = True

    def skip_whitespace(self) -> None:
        while True:
            while self.position < len(self.buffer) and self.buffer[self.position].isspace():
                self.position += 1
            if self.position < len(self.buffer) or self.eof:
                return
            self._fill()

    def peek(self) -> str:
        self.skip_whitespace()
        if self.position >= len(self.buffer):
            raise ValueError("unexpected end of raw placements JSON")
        return self.buffer[self.position]

    def take(self, expected: str) -> None:
        actual = self.peek()
        if actual != expected:
            raise ValueError(f"expected {expected!r} in raw placements JSON, got {actual!r}")
        self.position += 1

    def decode(self):
        while True:
            self.skip_whitespace()
            try:
                value, end = self.decoder.raw_decode(self.buffer, self.position)
            except json.JSONDecodeError:
                if self.eof:
                    raise
                self._fill()
                continue
            # A number at a chunk boundary can otherwise be decoded as a
            # prefix.  Read once more before accepting a value at the end.
            if end == len(self.buffer) and not self.eof:
                self._fill()
                continue
            self.position = end
            return value

    def finish(self) -> None:
        self.skip_whitespace()
        if self.position != len(self.buffer) or not self.eof:
            raise ValueError("trailing content after raw placements manifest")


class RawManifestReader:
    """Iterate validated :class:`RawPlacement` objects without a full list."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.tile: Optional[str] = None
        self.stream = _JSONStream(self.path)
        try:
            self._prepare()
        except Exception:
            self.close()
            raise

    def _skip_objects_and_find_tile(self) -> None:
        """Scan an objects-first manifest without retaining its objects."""
        stream = self.stream
        stream.take("[")
        stream.skip_whitespace()
        if stream.peek() != "]":
            while True:
                stream.decode()  # Discard one value; never build the full list.
                stream.skip_whitespace()
                if stream.peek() == ",":
                    stream.take(",")
                    continue
                stream.take("]")
                break
        else:
            stream.take("]")

        stream.skip_whitespace()
        if stream.peek() == ",":
            stream.take(",")

        while True:
            stream.skip_whitespace()
            if stream.peek() == "}":
                stream.take("}")
                break
            key = stream.decode()
            if not isinstance(key, str):
                raise ValueError("raw placements manifest key must be a string")
            stream.take(":")
            value = stream.decode()
            if key == "tile":
                if not isinstance(value, str):
                    raise ValueError("raw placements tile must be a string")
                if self.tile is not None and self.tile != value:
                    raise ValueError("duplicate or conflicting tile in raw placements manifest")
                self.tile = value
            stream.skip_whitespace()
            if stream.peek() == ",":
                stream.take(",")
                continue
            stream.take("}")
            break
        if self.tile is None:
            raise ValueError("raw placements manifest has no tile")
        stream.finish()

    def _prepare(self) -> None:
        stream = self.stream
        stream.take("{")
        while True:
            if stream.peek() == "}":
                raise ValueError("raw placements manifest has no objects array")
            key = stream.decode()
            if not isinstance(key, str):
                raise ValueError("raw placements manifest key must be a string")
            stream.take(":")
            if key == "objects":
                if self.tile is None:
                    # Discover a later tile with a bounded scan, then restart
                    # and stream the objects in a second pass.
                    self._skip_objects_and_find_tile()
                    self.stream.close()
                    self.stream = _JSONStream(self.path)
                    self._prepare()
                    return
                stream.take("[")
                return
            value = stream.decode()
            if key == "tile":
                if not isinstance(value, str):
                    raise ValueError("raw placements tile must be a string")
                if self.tile is not None and self.tile != value:
                    raise ValueError("duplicate or conflicting tile in raw placements manifest")
                self.tile = value
            stream.skip_whitespace()
            if stream.peek() == ",":
                stream.take(",")
                continue
            stream.take("}")
            raise ValueError("raw placements manifest has no objects array")

    def _finish_top_level(self) -> None:
        stream = self.stream
        stream.skip_whitespace()
        if stream.peek() == ",":
            stream.take(",")
            stream.skip_whitespace()
            if stream.peek() == "}":
                raise ValueError("trailing comma in raw placements manifest")
        while True:
            stream.skip_whitespace()
            if stream.peek() == "}":
                stream.take("}")
                return
            key = stream.decode()
            stream.take(":")
            value = stream.decode()
            if key == "tile" and value != self.tile:
                raise ValueError("duplicate or conflicting tile in raw placements manifest")
            stream.skip_whitespace()
            if stream.peek() == ",":
                stream.take(",")
                continue
            stream.take("}")
            return

    def __iter__(self) -> Iterator[RawPlacement]:
        stream = self.stream
        try:
            stream.skip_whitespace()
            if stream.peek() == "]":
                stream.take("]")
            else:
                while True:
                    value = stream.decode()
                    if not isinstance(value, dict):
                        raise ValueError("raw placement object must be a JSON object")
                    yield RawPlacement.model_validate(value)
                    stream.skip_whitespace()
                    if stream.peek() == ",":
                        stream.take(",")
                        continue
                    stream.take("]")
                    break
            self._finish_top_level()
            stream.finish()
        finally:
            self.close()

    def close(self) -> None:
        if self.stream is not None:
            self.stream.close()
            self.stream = None
