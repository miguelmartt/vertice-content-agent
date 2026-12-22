"""El borrador que devuelve la IA: bloques, marcado en línea, enlaces, validación y vista previa.

La IA nunca escribe HTML, Blade ni Markdown: devuelve bloques (h2, párrafo, lista, código, tabla,
recuadro) con un marcado mínimo en línea (**negrita**, `código` y [texto](/ruta)). Cada web convierte
esos bloques a su formato (`vca/sites/`) escapando todo lo demás, porque el texto de la IA es una
entrada no fiable: lo pueden orientar las búsquedas que lee.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import quote

from .util import SLUG_RE, collapse, reading_time, word_count

BLOCK_TYPES = {"h2", "h3", "p", "ul", "ol", "code", "callout", "table"}
# Bloque especial al mejorar un artículo: un fragmento del original (imagen, componente…) que va tal cual.
KEEP = "keep"

TEXT_FIELDS = ("headline", "seoTitle", "description", "excerpt", "cta", "category", "intro")

# Otros nombres que puede usar la IA para un mismo lenguaje.
LANGUAGE_ALIASES = {"html": "markup", "xml": "markup", "js": "javascript", "ts": "typescript", "sh": "bash",
                    "shell": "bash", "zsh": "bash", "yml": "yaml", "dockerfile": "docker", "py": "python", "env": "ini",
                    "rb": "ruby", "rs": "rust", "golang": "go", "cs": "csharp", "c++": "cpp", "kt": "kotlin",
                    "ps1": "powershell", "txt": "text", "plaintext": "text"}

EXTERNAL_URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?::\d+)?(?:/[^\s\"'<>`]*)?$")
EXTERNAL_ATTRS = 'target="_blank" rel="nofollow noopener noreferrer"'  # sin ceder autoridad ni acceso a la página


# --- Limpieza de lo que llega ---------------------------------------------------


def _items(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _code(value: Any) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text).rstrip()


def bars(cell: str, bar: str) -> str:
    """La celda de una tabla con las barras verticales de su texto escritas como `bar`. Las del código no se tocan."""
    return re.sub(r"(`[^`]+`)|(?<!\\)\\*\|", lambda m: m.group(1) or bar, cell)


def _cells(value: Any) -> List[str]:
    return [bars(collapse(str(cell)), "|") for cell in _items(value)]


def _clean_block(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {"type": "desconocido"}
    kind = str(raw.get("type") or "")
    if kind == "code":
        language = collapse(str(raw.get("language") or "")).lower()
        return {"type": kind, "language": LANGUAGE_ALIASES.get(language, language), "code": _code(raw.get("code"))}
    if kind in ("ul", "ol"):
        return {"type": kind, "items": [collapse(str(i)) for i in _items(raw.get("items")) if collapse(str(i))]}
    if kind == "table":
        return {"type": kind, "headers": _cells(raw.get("headers")), "rows": [_cells(row) for row in _items(raw.get("rows"))]}
    if kind == KEEP:
        return {"type": kind, "id": collapse(str(raw.get("id") or ""))}
    return {"type": kind, "text": collapse(str(raw.get("text") or ""))}


def clean(raw: Mapping[str, Any], kept: Sequence[Mapping[str, str]] = ()) -> Dict[str, Any]:
    """Solo los campos conocidos, cada uno con su tipo y sin caracteres de control.

    `kept` son los fragmentos del artículo original que se copian tal cual: los pone siempre el
    código, así que aunque la respuesta de la IA traiga un campo con ese nombre, no se usa.
    """
    draft: Dict[str, Any] = {key: collapse(str(raw.get(key) or "")) for key in TEXT_FIELDS}
    draft["keywords"] = [collapse(str(k)) for k in _items(raw.get("keywords")) if collapse(str(k))]
    draft["needs_input"] = [collapse(str(q)) for q in _items(raw.get("needs_input")) if collapse(str(q))]
    draft["blocks"] = [_clean_block(b) for b in _items(raw.get("blocks"))]
    draft["kept"] = [dict(k) for k in kept]
    return draft


def finalize(draft: Dict[str, Any]) -> Dict[str, Any]:
    """Campos derivados: tiempo de lectura."""
    return {**draft, "reading": reading_time(draft_words(draft))}


# --- Marcado en línea -------------------------------------------------------------


@dataclass(frozen=True)
class Node:
    kind: str  # text, code, bold o link
    text: str = ""
    url: str = ""
    children: Tuple["Node", ...] = ()


INLINE_RE = re.compile(
    r"`(?P<code>[^`]+)`"
    r"|\[(?P<label>(?:`[^`]*`|[^\[\]`])+)\]\((?P<url>(?:[^()\s]|\([^()\s]*\))+)\)"
    r"|\*\*(?P<bold>(?:`[^`]*`|[^`])+?)\*\*"
)


def parse_inline(text: str) -> Tuple[Node, ...]:
    """**negrita**, `código` y [texto](url); lo demás es texto."""
    nodes: List[Node] = []
    position = 0
    for match in INLINE_RE.finditer(text):
        if match.start() > position:
            nodes.append(Node("text", text[position:match.start()]))
        if match.group("code") is not None:
            nodes.append(Node("code", match.group("code")))
        elif match.group("url") is not None:
            nodes.append(Node("link", url=match.group("url"), children=parse_inline(match.group("label"))))
        else:
            nodes.append(Node("bold", children=parse_inline(match.group("bold"))))
        position = match.end()
    if position < len(text):
        nodes.append(Node("text", text[position:]))
    return tuple(nodes)


def plain(text: str) -> str:
    """El texto sin marcado."""
    return "".join(n.text if n.kind in ("text", "code") else "".join(plain_node(c) for c in n.children)
                   for n in parse_inline(text))


def plain_node(node: Node) -> str:
    return node.text if node.kind in ("text", "code") else "".join(plain_node(c) for c in node.children)


# --- Enlaces ------------------------------------------------------------------------


def encode_path(path: str) -> str:
    """Una ruta con tildes o eñes, codificada como sale en el sitemap y en Search Console."""
    return quote(path, safe="/%!$&'()*+,;=:@")


def clean_path(url: str) -> str:
    """Ruta sin ancla, consulta ni barra final."""
    path = url.split("#", 1)[0].split("?", 1)[0]
    return encode_path(path.rstrip("/") or "/")


def _tail(url: str) -> str:
    """Lo que `clean_path` quita de una ruta: la consulta y el ancla, sin nada que cambie el formato de la web."""
    start = re.search(r"[?#]", url)
    return quote(url[start.start():], safe="?#&=/%:+,.;-_~") if start else ""


@dataclass(frozen=True)
class Link:
    href: str
    internal: bool
    tail: str = ""  # de uno interno: ?servicio=ia#contacto


class Links:
    """Decide qué enlaces del borrador valen: internos, a páginas que existen; externos, solo con https.

    `pages` va de la ruta limpia a la ruta tal como la sirve la web (con su barra final si la usa).
    """

    def __init__(self, pages: Mapping[str, str], safe_path: "re.Pattern[str]", errors: Optional[List[str]] = None):
        self.pages = pages
        self.safe_path = safe_path
        self.errors: List[str] = errors if errors is not None else []

    def resolve(self, url: str) -> Optional[Link]:
        if url.startswith("/"):
            path = clean_path(url)
            href = self.pages.get(path)
            if href is None or not self.safe_path.match(path):
                self.errors.append(f"Enlace interno a una página que no existe: {path}")
                return None
            return Link(href, True, _tail(url))
        if EXTERNAL_URL_RE.match(url):
            return Link(url, False)
        self.errors.append(f"Enlace no permitido (solo rutas internas o https): {url}")
        return None


def inline_html(text: str, links: Links, escape: Callable[[str], str], internal: Callable[[str], str]) -> str:
    """HTML de un texto con marcado. `escape` codifica el texto e `internal` escribe el href de una página propia."""

    def render(nodes: Iterable[Node]) -> str:
        out = []
        for node in nodes:
            if node.kind == "text":
                out.append(escape(node.text))
            elif node.kind == "code":
                out.append(f"<code>{escape(node.text)}</code>")
            elif node.kind == "bold":
                out.append(f"<strong>{render(node.children)}</strong>")
            else:
                link = links.resolve(node.url)
                label = render(node.children)
                if link is None:
                    out.append(label)
                elif link.internal:
                    out.append(f'<a href="{internal(link.href)}{escape(link.tail)}">{label}</a>')
                else:
                    out.append(f'<a href="{escape(link.href)}" {EXTERNAL_ATTRS}>{label}</a>')
        return "".join(out)

    return render(parse_inline(text))


# --- Recorridos ---------------------------------------------------------------------


def texts(draft: Mapping[str, Any]) -> List[str]:
    """Todos los textos del cuerpo que se leen (sin código), con su marcado."""
    out = [draft.get("intro") or ""]
    for block in draft.get("blocks") or []:
        out.append(block.get("text") or "")
        out.extend(str(i) for i in block.get("items") or [])
        out.extend(str(h) for h in block.get("headers") or [])
        for row in block.get("rows") or []:
            out.extend(str(c) for c in row)
    return [t for t in out if t]


def to_markup(draft: Mapping[str, Any]) -> str:
    """El cuerpo del borrador en texto, con el mismo marcado con el que se lee un artículo publicado."""
    kept = {k["id"]: k["raw"] for k in draft.get("kept") or []}
    out: List[str] = []
    for block in draft.get("blocks") or []:
        kind = block["type"]
        if kind in ("h2", "h3"):
            out.append(("## " if kind == "h2" else "### ") + block["text"])
        elif kind in ("p", "callout"):
            out.append(("> " if kind == "callout" else "") + block["text"])
        elif kind in ("ul", "ol"):
            out.append("\n".join(("- " if kind == "ul" else "1. ") + item for item in block["items"]))
        elif kind == "code":
            out.append(f"```{block['language']}\n{block['code']}\n```")
        elif kind == "table":
            rows = ["| " + " | ".join(bars(cell, "\\|") for cell in row) + " |" for row in [block["headers"], *block["rows"]]]
            out.append("\n".join([rows[0], "|" + " --- |" * len(block["headers"]), *rows[1:]]))
        elif kind == KEEP:
            out.append(kept.get(block["id"], ""))
    return "\n\n".join(out)


def draft_words(draft: Mapping[str, Any]) -> int:
    return word_count(plain(t) for t in texts(draft))


def link_urls(draft: Mapping[str, Any]) -> List[str]:
    """Destinos de los enlaces del borrador, en orden."""
    found: List[str] = []

    def walk(nodes: Iterable[Node]) -> None:
        for node in nodes:
            if node.kind == "link":
                found.append(node.url)
            walk(node.children)

    for text in texts(draft):
        walk(parse_inline(text))
    return found


def external_links(draft: Mapping[str, Any]) -> List[str]:
    """Dominios externos que aparecen en el borrador, enlazados o escritos, para enseñarlos al revisarlo."""
    domains = re.findall(r"https?://([^/)\s:?#\]]+)|\b(www\.[\w.-]+\w)", "\n".join(texts(draft)))
    return sorted({(a or b).lower() for a, b in domains})


# --- Validación -----------------------------------------------------------------------


def validate(
    draft: Mapping[str, Any],
    *,
    kind: str,
    slug: str,
    existing_slugs: Set[str],
    categories: Iterable[str],
    languages: Set[str],
    min_words: int,
) -> List[str]:
    """Errores que impiden publicar el borrador en cualquier web; vacío si está bien."""
    errors = [f"Falta el campo {key}" for key in TEXT_FIELDS if not draft.get(key)]
    if errors:
        return errors

    if len(draft["keywords"]) > 12:
        errors.append("keywords debe ser una lista de 12 palabras clave como máximo")
    if any(len(k) > 60 for k in draft["keywords"]):
        errors.append("Cada palabra clave debe tener 60 caracteres como máximo")
    if len(draft["seoTitle"]) > 60:
        errors.append(f"seoTitle tiene {len(draft['seoTitle'])} caracteres; máximo 60")
    if not 120 <= len(draft["description"]) <= 155:
        errors.append(f"description tiene {len(draft['description'])} caracteres; debe tener entre 120 y 155")
    if len(draft["headline"]) > 90:
        errors.append(f"headline tiene {len(draft['headline'])} caracteres; máximo 90")
    if not 80 <= len(draft["excerpt"]) <= 230:
        errors.append(f"excerpt tiene {len(draft['excerpt'])} caracteres; debe tener entre 80 y 230")
    if draft["category"] not in set(categories):
        errors.append(f"Categoría no admitida: {draft['category']}")
    if kind == "new" and (not SLUG_RE.match(slug) or len(slug) > 60):  # uno antiguo se queda con el que tenga
        errors.append(f"Slug no válido: {slug}")
    if kind == "new" and slug in existing_slugs:
        errors.append(f"Ya existe un artículo con el slug {slug}")
    if kind == "improve" and slug not in existing_slugs:
        errors.append(f"No existe el artículo a mejorar: {slug}")

    errors += _block_errors(draft, languages)
    words = draft_words(draft)
    if words < min_words:
        errors.append(f"El artículo tiene {words} palabras; mínimo {min_words}")
    return errors


def _block_errors(draft: Mapping[str, Any], languages: Set[str]) -> List[str]:
    blocks = draft["blocks"]
    errors: List[str] = []
    unknown = sorted({b["type"] for b in blocks} - BLOCK_TYPES - {KEEP})
    if unknown:
        errors.append(f"Tipos de bloque no admitidos: {', '.join(unknown)}")
    if sum(1 for b in blocks if b["type"] == "h2") < 4:
        errors.append("El cuerpo necesita al menos 4 secciones <h2>")
    for block in blocks:
        if block["type"] in ("h2", "h3", "p", "callout") and not block["text"]:
            errors.append(f"Hay un bloque {block['type']} vacío")
        elif block["type"] in ("ul", "ol") and not block["items"]:
            errors.append("Lista vacía")
        elif block["type"] == "code":
            if not block["code"]:
                errors.append("Hay un bloque de código vacío")
            if block["language"] not in languages:
                errors.append(f"Lenguaje de código no admitido: {block['language'] or '(vacío)'}")
        elif block["type"] == "table":
            if not block["headers"] or not block["rows"]:
                errors.append("Tabla sin cabeceras o sin filas")
            elif any(len(row) != len(block["headers"]) for row in block["rows"]):
                errors.append("Una fila de la tabla no tiene tantas celdas como cabeceras")

    expected = {k["id"]: k["hint"] for k in draft.get("kept") or []}
    used = [b["id"] for b in blocks if b["type"] == KEEP]
    for key in used:
        if key not in expected:
            errors.append(f"No hay ningún fragmento conservado con el id {key or '(vacío)'}")
    for key, hint in expected.items():
        if used.count(key) != 1:
            errors.append(f"El fragmento conservado {key} ({hint}) debe aparecer una vez y aparece {used.count(key)}")
    return errors


def unique(errors: Iterable[str]) -> List[str]:
    return list(dict.fromkeys(errors))


# --- Lo que se publica además del texto ---------------------------------------------------


def metadata(draft: Mapping[str, Any], own: Sequence[str] = ()) -> List[Tuple[str, str]]:
    """Nombre y valor de cada metadato: hay que verlos todos antes de aprobar. `own` son los que no usan todas las webs."""
    fields = [
        (f"Title ({len(draft['seoTitle'])})", draft["seoTitle"] if "seoTitle" in own else ""),
        (f"Description ({len(draft['description'])})", draft["description"]),
        ("Resumen", draft["excerpt"]),
        ("Palabras clave", ", ".join(draft["keywords"])),
        ("Cierre", draft["cta"] if "cta" in own else ""),
    ]
    return [(name, value) for name, value in fields if value]


# --- Vista previa -----------------------------------------------------------------------

PREVIEW_STYLE = (
    "body{font:17px/1.6 system-ui,sans-serif;max-width:720px;margin:0 auto;padding:16px;color:#0a0a0a}"
    "pre{background:#161617;color:#f5f5f7;padding:12px;overflow:auto;border-radius:8px}"
    "table{border-collapse:collapse;width:100%}td,th{border:1px solid #c7c7cc;padding:6px}"
    "blockquote{border-left:4px solid #c5ff3a;margin:0;padding:4px 12px;background:#f5f5f7}"
    ".meta{color:#6e6e73;font-size:14px}.kept{color:#6e6e73;border:1px dashed #c7c7cc;padding:12px}"
)


def render_preview(draft: Mapping[str, Any], links: Links, origin: str = "", own: Sequence[str] = ()) -> str:
    """HTML autónomo para leer el borrador en el móvil (se manda por Telegram, no se publica)."""

    def escape(text: str) -> str:
        return html.escape(text, quote=True)

    def inline(text: str) -> str:
        return inline_html(text, links, escape, lambda href: escape(origin + href))

    kept = {k["id"]: k["hint"] for k in draft.get("kept") or []}
    parts: List[str] = []
    for block in draft.get("blocks") or []:
        kind = block["type"]
        if kind in ("h2", "h3", "p"):
            parts.append(f"<{kind}>{inline(block['text'])}</{kind}>")
        elif kind in ("ul", "ol"):
            parts.append(f"<{kind}>" + "".join(f"<li>{inline(i)}</li>" for i in block["items"]) + f"</{kind}>")
        elif kind == "code":
            parts.append(f"<pre><code>{escape(block['code'])}</code></pre>")
        elif kind == "callout":
            parts.append(f"<blockquote>{inline(block['text'])}</blockquote>")
        elif kind == "table":
            head = "".join(f"<th>{inline(h)}</th>" for h in block["headers"])
            rows = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>" for row in block["rows"])
            parts.append(f"<table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>")
        elif kind == KEEP:
            parts.append(f"<p class=kept>Se conserva del original: {escape(kept.get(block['id'], ''))}</p>")
    title = escape(draft["headline"])
    meta = "<br>".join(f"<b>{escape(name)}:</b> {escape(value)}" for name, value in metadata(draft, own))
    return (
        "<!doctype html><html lang=es><meta charset=utf-8>"
        f"<meta name=viewport content='width=device-width,initial-scale=1'><title>{title}</title>"
        f"<style>{PREVIEW_STYLE}</style><h1>{title}</h1>"
        f"<p class=meta>{meta}</p>"
        f"<p><strong>{inline(draft['intro'])}</strong></p>{''.join(parts)}</html>"
    )
