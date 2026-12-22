"""Revisión editorial del borrador: lo que no impide publicarlo, pero conviene arreglar o que mire el autor.

Son reglas fijas, sin IA. Lo que Claude puede corregir solo (`fixable`) va en la segunda pasada; el
resto, como una cifra que no sale de los datos, solo lo puede confirmar quien firma el artículo.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping

from . import drafts
from .sites import SiteData
from .util import normalize, plural, same_topic, stems, word_count

MIN_INTERNAL_LINKS = 2
MAX_PARAGRAPH_WORDS = 120

FILLER = (
    "en el mundo actual", "en la era digital", "hoy en día más que nunca", "en un mundo cada vez más",
    "revolucionar", "revolucionario", "sin lugar a dudas", "sin duda alguna", "cabe destacar", "es importante destacar",
    "es fundamental tener en cuenta", "a la vanguardia", "marcar la diferencia", "al siguiente nivel", "sumérgete",
    "desbloquea todo el potencial", "solución integral", "un antes y un después", "no te lo pierdas",
)

# Cifras que un lector tomaría por un dato: porcentajes, dinero, plazos, multiplicadores y números grandes.
FIGURE_RE = re.compile(
    r"\d[\d.,]*\s?(?:%|€|euros?\b|veces\b|(?:horas?|días?|semanas?|meses|mes|años?)\b)"
    r"|\b(?:x\s?\d+|\d+x)\b|\b(?:\d{1,3}(?:\.\d{3})+|\d{4,})\b",
    re.I,
)
YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")


@dataclass(frozen=True)
class Note:
    text: str
    fixable: bool = True


def review(draft: Mapping[str, Any], p: Mapping[str, Any], site: SiteData, known: str) -> List[Note]:
    """Avisos sobre un borrador. `known` es todo lo que se le ha dado a la IA: de ahí deben salir las cifras."""
    notes = [*keyword_notes(draft, p.get("target_keyword") or ""), *link_notes(draft, p, site)]
    prose = [drafts.plain(text) for text in drafts.texts(draft)]
    text = normalize(" ".join(prose))
    filler = [phrase for phrase in FILLER if normalize(phrase) in text]
    if filler:
        notes.append(Note("Frases de relleno que hay que quitar: " + ", ".join(f"«{f}»" for f in filler)))
    long = sum(1 for block in draft["blocks"] if block["type"] == "p"
               and word_count([drafts.plain(block["text"])]) > MAX_PARAGRAPH_WORDS)
    if long:
        notes.append(Note(f"Hay {plural(long, 'párrafo', 'párrafos')} de más de {MAX_PARAGRAPH_WORDS} palabras: pártelos"))
    figures = unknown_figures(prose, known)
    if figures:
        notes.append(Note("Cifras que no salen de tus datos, confírmalas: " + ", ".join(figures), fixable=False))
    if p["kind"] == "new":
        similar = [post["title"] for post in site.posts if same_topic(post["title"], draft["headline"])]
        if similar:
            notes.append(Note(f"El título se parece mucho al de «{similar[0]}»: podrían competir entre sí", fixable=False))
    return notes


def keyword_notes(draft: Mapping[str, Any], keyword: str) -> List[Note]:
    wanted = stems(keyword)
    if not wanted:
        return []
    places: Dict[str, str] = {
        "el H1": draft["headline"], "el title": draft["seoTitle"], "la description": draft["description"],
        "la entradilla": draft["intro"], "ningún h2": " ".join(b["text"] for b in draft["blocks"] if b["type"] == "h2"),
    }
    absent = [name for name, text in places.items() if not wanted <= stems(drafts.plain(text))]
    return [Note(f"La palabra clave «{keyword}» no aparece en: {', '.join(absent)}")] if absent else []


def link_notes(draft: Mapping[str, Any], p: Mapping[str, Any], site: SiteData) -> List[Note]:
    linked = {drafts.clean_path(url) for url in drafts.link_urls(draft) if url.startswith("/")}
    notes = []
    if len(linked) < min(MIN_INTERNAL_LINKS, max(0, len(site.pages) - 1)):
        notes.append(Note(f"Enlaza al menos {MIN_INTERNAL_LINKS} páginas internas relacionadas (ahora: {len(linked)})"))
    service = site.service(p.get("service") or "") or {}
    if service.get("url") and drafts.clean_path(service["url"]) not in linked:
        notes.append(Note(f"Falta un enlace al servicio relacionado: {service['url']}"))
    return notes


def unknown_figures(prose: List[str], known: str) -> List[str]:
    """Cifras del texto cuyo número no aparece en ningún sitio de lo que ha recibido la IA."""
    given = set(re.findall(r"\d+(?:[.,]\d+)*", known))
    found: List[str] = []
    for sentence in prose:
        for match in FIGURE_RE.finditer(sentence):
            figure = match.group(0).strip()
            number = re.sub(r"[^\d.,]", "", figure).strip(".,")
            if number not in given and not YEAR_RE.match(figure):
                found.append(figure)
    return drafts.unique(found)[:8]
