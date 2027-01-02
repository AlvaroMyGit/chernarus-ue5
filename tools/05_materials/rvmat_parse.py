"""Parse the text form of an rvmat without depending on DayZ Tools."""

from __future__ import annotations

import copy

import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class Stage:
    index: int
    kind: str
    game_path: Optional[str] = None
    procedural_kind: Optional[str] = None
    colour: Optional[list[float]] = None
    tex_gen: Optional[str] = None
    values: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedRvmat:
    shader: Optional[str]
    stages: list[Stage]
    values: dict[str, Any] = field(default_factory=dict)


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.pos = 0
        self.length = len(text)

    def _skip(self) -> None:
        while self.pos < self.length:
            char = self.text[self.pos]
            if char.isspace():
                self.pos += 1
                continue
            if self.text.startswith("//", self.pos):
                end = self.text.find("\n", self.pos + 2)
                self.pos = self.length if end < 0 else end + 1
                continue
            if self.text.startswith("/*", self.pos):
                end = self.text.find("*/", self.pos + 2)
                if end < 0:
                    raise ValueError("unterminated rvmat comment")
                self.pos = end + 2
                continue
            break

    def _identifier(self) -> str:
        self._skip()
        start = self.pos
        while self.pos < self.length:
            char = self.text[self.pos]
            if char.isspace() or char in "=;{}[](),:":
                break
            self.pos += 1
        if self.pos == start:
            raise ValueError(f"expected an rvmat identifier at offset {self.pos}")
        return self.text[start : self.pos]

    def _string(self) -> str:
        self._skip()
        if self.pos >= self.length or self.text[self.pos] != '"':
            raise ValueError(f"expected a quoted string at offset {self.pos}")
        self.pos += 1
        result: list[str] = []
        while self.pos < self.length:
            char = self.text[self.pos]
            if char == '"':
                self.pos += 1
                return "".join(result)
            if char == "\\" and self.pos + 1 < self.length and self.text[self.pos + 1] == '"':
                result.append('"')
                self.pos += 2
                continue
            result.append(char)
            self.pos += 1
        raise ValueError("unterminated quoted string in rvmat")

    @staticmethod
    def _scalar(value: str) -> Any:
        value = value.strip()
        if not value:
            return ""
        try:
            return int(value)
        except ValueError:
            pass
        try:
            number = float(value)
        except ValueError:
            return value
        return number if math.isfinite(number) else value

    def _brace_value(self) -> list[Any]:
        self._skip()
        if self.pos >= self.length or self.text[self.pos] != "{":
            raise ValueError(f"expected an rvmat array at offset {self.pos}")
        self.pos += 1
        result: list[Any] = []
        while True:
            self._skip()
            if self.pos >= self.length:
                raise ValueError("unterminated rvmat array")
            if self.text[self.pos] == "}":
                self.pos += 1
                return result
            if self.text[self.pos] == "{":
                value: Any = self._brace_value()
            elif self.text[self.pos] == '"':
                value = self._string()
            else:
                start = self.pos
                while self.pos < self.length and self.text[self.pos] not in ",}":
                    self.pos += 1
                value = self._scalar(self.text[start : self.pos])
            result.append(value)
            self._skip()
            if self.pos < self.length and self.text[self.pos] == ",":
                self.pos += 1
                continue
            if self.pos < self.length and self.text[self.pos] == "}":
                self.pos += 1
                return result
            raise ValueError(f"expected a comma or closing brace at offset {self.pos}")

    def _value(self) -> Any:
        self._skip()
        if self.pos >= self.length:
            raise ValueError("missing rvmat value")
        if self.text[self.pos] == '"':
            return self._string()
        if self.text[self.pos] == "{":
            return self._brace_value()
        start = self.pos
        while self.pos < self.length and self.text[self.pos] not in ";}":
            self.pos += 1
        return self._scalar(self.text[start : self.pos])

    def _block(self, nested: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {}
        while True:
            self._skip()
            if self.pos >= self.length:
                if nested:
                    raise ValueError("unterminated rvmat class block")
                return result
            if nested and self.text[self.pos] == "}":
                self.pos += 1
                return result
            identifier = self._identifier()
            if identifier.casefold() == "class":
                name = self._identifier()
                self._skip()
                # "class TexGen5: TexGen0 { };" inherits the keys of an earlier sibling class.
                inherited: dict[str, Any] = {}
                if self.pos < self.length and self.text[self.pos] == ":":
                    self.pos += 1
                    parent = self._identifier()
                    inherited = copy.deepcopy(_find_class(result, parent))
                    self._skip()
                if self.pos < self.length and self.text[self.pos] == ";":
                    # A forward declaration: "class Name;".
                    self.pos += 1
                    result.setdefault(name, inherited)
                    continue
                if self.pos >= self.length or self.text[self.pos] != "{":
                    raise ValueError(f"expected a class body for {name}")
                self.pos += 1
                body = self._block(nested=True)
                result[name] = {**inherited, **body}
                self._skip()
                if self.pos < self.length and self.text[self.pos] == ";":
                    self.pos += 1
                continue
            self._skip()
            if self.pos < self.length and self.text[self.pos] == "[":
                self.pos += 1
                self._skip()
                if self.pos >= self.length or self.text[self.pos] != "]":
                    raise ValueError("expected closing array marker in rvmat")
                self.pos += 1
            self._skip()
            if self.pos >= self.length or self.text[self.pos] != "=":
                raise ValueError(f"expected '=' after rvmat key {identifier}")
            self.pos += 1
            result[identifier] = self._value()
            self._skip()
            if self.pos < self.length and self.text[self.pos] == ";":
                self.pos += 1
            elif nested and self.pos < self.length and self.text[self.pos] == "}":
                self.pos += 1
                return result
            elif self.pos >= self.length and not nested:
                return result
            else:
                raise ValueError(f"expected ';' after rvmat key {identifier}")

    def parse(self) -> dict[str, Any]:
        return self._block()


_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"


def _procedural_colour(text: str) -> tuple[Optional[str], Optional[list[float]]]:
    match = re.search(r"color\s*\(([^()]*)\)", text, flags=re.IGNORECASE)
    if match is None:
        return None, None
    parts = [part.strip() for part in match.group(1).split(",")]
    if len(parts) != 5:
        return None, None
    try:
        colour = [float(part) for part in parts[:4]]
    except ValueError:
        return None, None
    if not all(math.isfinite(value) for value in colour):
        return None, None
    return parts[4], colour


def _stage_from_values(index: int, values: dict[str, Any]) -> Stage:
    texture = values.get("texture")
    tex_gen = values.get("texGen")
    stage = Stage(
        index=index,
        kind="empty",
        tex_gen=str(tex_gen) if tex_gen is not None else None,
        values=dict(values),
    )
    if texture is None or texture == "":
        return stage
    if not isinstance(texture, str):
        stage.kind = "procedural"
        return stage
    if texture.startswith("#("):
        stage.kind = "procedural"
        stage.procedural_kind, stage.colour = _procedural_colour(texture)
        return stage
    game_path = texture.replace("\\", "/")
    if game_path.startswith("/") or re.match(r"^[A-Za-z]:", game_path):
        raise ValueError("rvmat texture path must be relative")
    stage.kind = "texture"
    stage.game_path = game_path
    return stage


def parse_rvmat(text: str) -> ParsedRvmat:
    """Return the shader ID, numerically ordered stages, and all unknown values."""

    values = _Parser(text).parse()
    shader_value = values.get("PixelShaderID")
    shader = str(shader_value) if shader_value is not None else None
    stages: list[Stage] = []
    for name, value in values.items():
        match = re.fullmatch(r"Stage(\d+)", name, flags=re.IGNORECASE)
        if match is not None and isinstance(value, dict):
            stages.append(_stage_from_values(int(match.group(1)), value))
    stages.sort(key=lambda stage: stage.index)
    return ParsedRvmat(shader=shader, stages=stages, values=values)


def _find_class(siblings: dict[str, Any], name: str) -> dict[str, Any]:
    """The earlier sibling class called ``name`` (case-insensitive); an unknown parent is empty."""
    for key, value in siblings.items():
        if key.casefold() == name.casefold() and isinstance(value, dict):
            return value
    return {}
