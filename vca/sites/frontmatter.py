"""Cabecera (front matter) de un archivo Markdown, en YAML (---) o en TOML (+++), con la librería estándar.

No es un lector completo de YAML ni de TOML: entiende las claves de primer nivel con textos, fechas, sí/no y
listas, que es lo que usa un blog. Lo que no entiende no lo toca: al cambiar una clave, el resto de líneas se
queda exactamente como estaba, con sus comentarios y su orden.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, List, Optional

KEY_RE = {
    "---": re.compile(r"^([A-Za-z_][\w-]*)\s*:(?:\s+(.*))?$"),
    "+++": re.compile(r"^([A-Za-z_][\w-]*)\s*=\s*(.*)$"),
}
BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?\d*$")


@dataclass
class Entry:
    key: str  # vacía si son comentarios o líneas que no son de ninguna clave
    lines: List[str]


@dataclass
class FrontMatter:
    delimiter: str = "---"
    entries: List[Entry] = field(default_factory=list)
    body: str = ""

    def get(self, key: str) -> Any:
        entry = next((e for e in self.entries if e.key == key), None)
        return _value(self.delimiter, entry) if entry else None

    def has(self, key: str) -> bool:
        return any(e.key == key for e in self.entries)

    def set(self, key: str, value: Any, literal: bool = False) -> None:
        """Cambia una clave en su sitio o la añade al final. `literal` escribe el valor sin comillas (fechas)."""
        text = str(value) if literal else serialize(value)
        line = f"{key}: {text}" if self.delimiter == "---" else f"{key} = {text}"
        for entry in self.entries:
            if entry.key == key:
                entry.lines = [line, *_trailing_notes(entry.lines)]
                return
        # En TOML, después de la primera [tabla] ya no se pueden añadir claves de primer nivel.
        position = next((i for i, e in enumerate(self.entries) if e.lines[0].startswith("[") and not e.key),
                        len(self.entries))
        self.entries.insert(position, Entry(key, [line]))

    def dump(self) -> str:
        lines = [line for entry in self.entries for line in entry.lines]
        return "\n".join([self.delimiter, *lines, self.delimiter]) + "\n\n" + self.body.strip("\n") + "\n"


def _trailing_notes(lines: List[str]) -> List[str]:
    """Los comentarios que siguen a una clave son de la siguiente: no se van con el valor antiguo."""
    end = len(lines)
    while end > 1 and (not lines[end - 1].strip() or lines[end - 1].startswith("#")):
        end -= 1
    return lines[end:]


def serialize(value: Any) -> str:
    """Texto entre comillas dobles, lista o sí/no. La sintaxis de JSON vale igual en YAML que en TOML."""
    if isinstance(value, dict):
        raise TypeError("El front matter solo admite textos, números, sí/no y listas")
    # U+2028, U+2029 y U+0085 son saltos de línea para YAML: van escapados.
    text = json.dumps(value, ensure_ascii=False)
    return re.sub("[\u0085\u2028\u2029\ufeff]", lambda m: f"\\u{ord(m.group(0)):04x}", text)


def parse(text: str) -> Optional[FrontMatter]:
    """El front matter y el cuerpo, o None si el archivo no empieza con uno."""
    lines = text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    delimiter = lines[0].rstrip()
    if delimiter not in KEY_RE:
        return None
    end = next((i for i, line in enumerate(lines[1:], start=1) if line.rstrip() == delimiter), None)
    if end is None:
        return None
    result = FrontMatter(delimiter, body="\n".join(lines[end + 1:]).strip("\n"))
    in_table = False
    for line in lines[1:end]:
        match = None if in_table else KEY_RE[delimiter].match(line)
        if delimiter == "+++" and re.match(r"^\[", line):
            in_table = True
            result.entries.append(Entry("", [line]))
        elif match:
            result.entries.append(Entry(match.group(1), [line]))
        elif result.entries:
            result.entries[-1].lines.append(line)
        else:
            result.entries.append(Entry("", [line]))
    return result


def _value(delimiter: str, entry: Entry) -> Any:
    match = KEY_RE[delimiter].match(entry.lines[0])
    first = ((match.group(2) if match else "") or "").strip()
    rest = [line for line in entry.lines[1:] if line.strip()]
    if first.startswith("["):
        joined = " ".join([first, *(line.strip() for line in rest)])
        return [_scalar(item) for item in _split_list(joined[1:joined.rfind("]")] if "]" in joined else joined[1:])]
    if delimiter == "---" and BLOCK_SCALAR_RE.match(first):
        joiner = "\n" if first.startswith("|") else " "
        return joiner.join(line.strip() for line in rest)
    if delimiter == "---" and (not first or first.startswith("#")):
        items = [line.strip() for line in rest if not line.strip().startswith("#")]
        if items and all(i.startswith("- ") or i == "-" for i in items):
            return [_scalar(i[1:].strip()) for i in items]
        return None
    if delimiter == "---" and rest and first[:1] not in "\"'":
        first = " ".join([first, *(line.strip() for line in rest if line.startswith(" "))])
    return _scalar(first)


def _split_list(text: str) -> List[str]:
    """Separa por comas sin partir las que van entre comillas."""
    items, current, quote = [], "", ""
    for char in text:
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char == ",":
            items.append(current)
            current = ""
            continue
        current += char
    items.append(current)
    return [i.strip() for i in items if i.strip()]


def _scalar(text: str) -> Any:
    text = text.strip()
    if text[:1] == '"':
        match = re.match(r'"(?:[^"\\]|\\.)*"', text)
        try:
            return json.loads(match.group(0)) if match else text.strip('"')
        except ValueError:
            return text.strip('"')
    if text[:1] == "'":
        match = re.match(r"'((?:[^']|'')*)'", text)
        return match.group(1).replace("''", "'") if match else text.strip("'")
    text = re.split(r"\s+#", text, maxsplit=1)[0].strip()
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    return "" if text in ("~", "null") else text
