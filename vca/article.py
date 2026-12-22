"""Un artículo publicado, en texto: para que la IA lo mejore, para resumir qué cambia y para saber qué versión se ve."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import drafts
from .markup import page_text
from .util import comparable, word_count

PROBE_LENGTH = 40   # caracteres: más corta, una frase puede coincidir por casualidad
MAX_PROBES = 8


@dataclass
class Article:
    """`body` usa el marcado de los borradores. `kept` son los fragmentos que los bloques no saben escribir y se
    copian tal cual; `unsupported`, los que ni eso: en mitad de una frase, por ejemplo."""

    intro: str = ""
    body: str = ""
    kept: List[Dict[str, str]] = field(default_factory=list)
    unsupported: List[str] = field(default_factory=list)

    @classmethod
    def from_draft(cls, draft: Mapping[str, Any]) -> "Article":
        return cls(intro=draft["intro"], body=drafts.to_markup(draft))

    @property
    def text(self) -> str:
        return f"{self.intro}\n\n{self.body}".strip()

    def headings(self) -> List[str]:
        return [drafts.plain(m) for m in re.findall(r"^## (.+)$", _without_code(self.body), re.M)]

    def links(self) -> List[str]:
        return drafts.link_urls({"intro": _without_code(self.text)})

    def prose(self) -> List[str]:
        """Las líneas que se leen, sin marcado ni código."""
        lines = []
        for line in _without_code(self.text).split("\n"):
            line = re.sub(r"^(?:#{2,3}|[-*]|\d+\.|>)\s+", "", line.strip())
            if line and not line.startswith(("|", "[[conservar:")):
                lines.append(drafts.plain(line))
        return lines

    def words(self) -> int:
        return word_count(self.prose())


def _without_code(text: str) -> str:
    return re.sub(r"^(`{3,}).*?^\1`*\s*$", "", text, flags=re.S | re.M)


def extract_kept(text: str, pattern: "re.Pattern[str]", hint: Callable[[str], str],
                 end: Optional[Callable[["re.Match[str]"], int]] = None) -> Tuple[str, List[Dict[str, str]]]:
    """Saca del texto los fragmentos que hay que conservar y deja en su sitio [[conservar:N]].

    El grupo «skip» del patrón marca lo que hay que saltarse (el código). `end` dice dónde acaba un fragmento que
    solo se reconoce por cómo empieza, o 0 si al final no se puede sacar.
    """
    kept: List[Dict[str, str]] = []
    out: List[str] = []
    position = 0
    for match in pattern.finditer(text):
        if match.start() < position or match.group("skip") is not None:  # dentro de otro, o código
            continue
        stop = end(match) if end else match.end()
        if not stop:
            continue
        raw = text[match.start():stop].strip()
        kept.append({"id": str(len(kept) + 1), "raw": raw, "hint": hint(raw)})
        out += [text[position:match.start()], f"\n\n[[conservar:{len(kept)}]]\n\n"]
        position = stop
    return "".join([*out, text[position:]]), kept


def renumber(old: Sequence[Mapping[str, str]], new: Sequence[Mapping[str, str]]) -> Dict[str, str]:
    """Qué número tiene ahora cada fragmento conservado de otra versión del artículo. Los que ya no están no salen."""
    free = list(new)
    numbers: Dict[str, str] = {}
    for fragment in old:
        same = next((k for k in free if k["raw"] == fragment["raw"]), None)
        if same:
            free.remove(same)
            numbers[fragment["id"]] = same["id"]
    return numbers


def changes(before: Article, after: Article) -> List[str]:
    """Qué cambia una mejora frente al artículo publicado, para decidir sin comparar dos textos a ojo."""
    old, new = before.headings(), after.headings()
    added = [h for h in new if h not in old]
    removed = [h for h in old if h not in new]
    lines = [f"Palabras: {before.words()} → {after.words()}"]
    if added:
        lines.append("Secciones nuevas: " + "; ".join(added))
    if removed:
        lines.append("Secciones que desaparecen: " + "; ".join(removed))
    lost = [url for url in dict.fromkeys(before.links()) if url not in after.links()]
    if lost:
        lines.append("Enlaces que se pierden: " + ", ".join(lost))
    return lines


def probes(before: Article, after: Article) -> List[str]:
    """Frases que solo están en la versión nueva: si la página las tiene, el despliegue ya se ha hecho."""
    old = comparable(" ".join(before.prose()))
    fresh = []
    for line in after.prose():
        text = comparable(line)
        if len(text) >= PROBE_LENGTH and text not in old:
            fresh.append(text[:200])
    step = max(1, len(fresh) // MAX_PROBES)
    return fresh[::step][:MAX_PROBES]


def is_live(page_html: str, probe: Sequence[str], headline: str) -> bool:
    """Si la página ya enseña el artículo nuevo. Basta la mitad de las frases: puede haber retoques a mano."""
    text = comparable(page_text(page_html))
    if not probe:
        return comparable(headline) in text
    found = sum(1 for sentence in probe if sentence in text)
    return found * 2 >= len(probe)
