"""Web con el blog en archivos Markdown y front matter: Astro, Hugo, Jekyll, Eleventy, Next…

El texto de la IA es una entrada no fiable, y un archivo Markdown puede acabar ejecutando cosas: HTML incrustado,
expresiones de MDX, shortcodes de Hugo o etiquetas de Liquid en Jekyll y Eleventy. Por eso todo el texto se
escapa: <, >, &, { y } van como entidades HTML, que se ven igual y no abren ninguna de esas sintaxis, y los
signos de Markdown van con barra. `check` comprueba al final que fuera de los bloques de código no queda ninguno.
"""

from __future__ import annotations

import html
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from ..article import Article, extract_kept
from ..drafts import EXTERNAL_URL_RE, KEEP, LANGUAGE_ALIASES, Links, Node, clean_path, encode_path, parse_inline
from ..util import collapse, slugify
from . import frontmatter
from .base import ManualChanges, Site, SiteData, SiteError, write_lf
from .frontmatter import FrontMatter

EXTENSIONS = (".md", ".mdx", ".markdown")
DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-")
DATE_FORMATS = ("%Y/%m/%d", "%b %d %Y", "%b %d, %Y", "%B %d %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%d/%m/%Y")

# Nombre del lenguaje en la cerca de código cuando no vale el de Prism. «text» no se usa: el resaltador oficial de Eleventy
# pone ese código en la página sin proteger, y el HTML que lleve quedaría vivo.
FENCE_NAMES = {"markup": "html", "docker": "dockerfile", "text": "plaintext"}
CODE_LANGUAGES = {
    "php", "bash", "sql", "yaml", "json", "ini", "python", "docker", "javascript", "css", "markup",
    "typescript", "jsx", "tsx", "scss", "graphql", "http", "nginx", "makefile", "go", "rust", "java", "kotlin", "swift",
    "ruby", "c", "cpp", "csharp", "toml", "diff", "powershell", "text",
}


@dataclass(frozen=True)
class Preset:
    """Costumbres de cada generador. Todo se puede cambiar con las variables VCA_CONTENT_* y VCA_FRONT_MATTER."""

    content_dir: str
    content_file: str
    post_url: str
    fields: Mapping[str, str]          # campo del artículo → clave del front matter
    extra: Mapping[str, Any] = field(default_factory=dict)  # claves fijas de los artículos nuevos
    templates: Tuple[str, ...] = ("{{<", "{{%")  # lo que el generador interpreta también dentro del código
    jekyll: bool = False               # lleva las categorías en la URL, y su Markdown (kramdown) lee las tablas a su manera


PRESETS: Dict[str, Preset] = {
    "astro": Preset("src/content/blog", "{slug}.md", "/blog/{slug}/", {
        "title": "title", "description": "description", "date": "pubDate", "modified": "updatedDate",
        "category": "category"}),
    "hugo": Preset("content/posts", "{slug}.md", "/posts/{slug}/", {
        "title": "title", "description": "description", "date": "date", "modified": "lastmod",
        "category": "categories", "excerpt": "summary", "keywords": "keywords"}),
    "jekyll": Preset("_posts", "{date}-{slug}.md", "/{categories}/{year}/{month}/{day}/{slug}.html", {
        "title": "title", "description": "description", "date": "date", "modified": "last_modified_at",
        "category": "categories", "excerpt": "excerpt"}, {"layout": "post"}, ("{{", "{%"), jekyll=True),
    "markdown": Preset("content/blog", "{slug}.md", "/blog/{slug}/", {
        "title": "title", "description": "description", "date": "date", "modified": "updated",
        "category": "category", "excerpt": "excerpt"}, templates=("{{", "{%", "{#")),
}
# Lo que se escribe siempre; el resto, solo si los artículos que ya hay lo usan o si se pide en VCA_FRONT_MATTER.
REQUIRED_FIELDS = ("title", "description", "date", "modified")
LIST_KEYS = {"categories", "tags", "keywords"}
CATEGORY_KEYS = ("categories", "category")  # las que mira Jekyll para la URL, en este orden

# --- Lo que se reconoce al leer un artículo ---------------------------------------------

# El código no se toca: ahí un import, una imagen o un shortcode son un ejemplo.
CODE = (r"^[ \t]*(?P<fence>`{3,}(?=[^`\n]*$)|~{3,}).*?(?:^[ \t]*(?P=fence)[`~]*[ \t]*$|\Z)"
        r"|(?<!\\)(?<!(?<!\\)`)(?P<ticks>`+)(?!`)(?:[^\n]|\n(?![ \t]*\n))+?(?<!`)(?P=ticks)(?!`)")
SUMMARY_MARK = r"<!--\s*(?:more|truncate|excerpt)\s*-->"  # hasta dónde llega el resumen
COMMENT = rf"(?!{SUMMARY_MARK})<!--.*?-->|\{{/\*.*?\*/\}}"
IMAGE = r"!\[[^\]]*\]\((?:[^()\n]|\([^()\n]*\))*\)"
URL = r"(?:[^()\s]|\([^()\s]*\))+"
# Etiquetas que solo dan formato a unas palabras: se leen como el marcado de los borradores o se quitan.
INLINE_TAGS = "a|abbr|b|br|cite|code|em|font|i|ins|kbd|mark|q|small|span|strong|time|u"
# Lo que un borrador sabe volver a poner detrás de la cerca: el lenguaje, si es de los suyos, y nada más.
_LANGUAGES = "|".join(re.escape(name) for name in (*CODE_LANGUAGES, *LANGUAGE_ALIASES, *FENCE_NAMES.values()))
PLAIN_FENCE = rf"[ \t]*(?:`{{3,}}|~{{3,}})[ \t]*(?i:{_LANGUAGES})?[ \t]*$"
# Bloques enteros que no sabe escribir: código con título, con líneas marcadas o de otro lenguaje (un diagrama, por
# ejemplo), avisos de GitHub, directivas, avisos de MkDocs y fórmulas.
OWN_BLOCK = (
    rf"^(?!{PLAIN_FENCE})(?P<own>`{{3,}}(?=[^`\n]*$)|~{{3,}}).*?(?:^(?P=own)[`~]*[ \t]*$|\Z)"
    r"|^>[ \t]*\[!\w+\][^\n]*(?:\n>[^\n]*)*"
    r"|^(?P<colons>:{3,})[ \t]*[\w{][^\n]*\n.*?^(?P=colons)[ \t]*$"
    r"|^::[A-Za-z][\w-]*(?:\[[^\]\n]*\])?(?:\{[^}\n]*\})?[ \t]*$"
    r"|^(?:!!!|\?\?\?\+?)[ \t]+\w[^\n]*(?:\n(?:[ \t]*\n)*(?: {4}|\t)[^\n]*)*"
    r"|^\$\$(?:[^\n]|\n(?![ \t]*\n))+?\$\$[ \t]*$"
)


def outside_code(pattern: str, also: str = "") -> "re.Pattern[str]":
    """Un patrón que se salta el código: el grupo «skip» dice que lo encontrado es código (o lo que diga `also`)."""
    return re.compile(rf"(?P<skip>{CODE}{also})|{pattern}", re.S | re.M)


# Lo que un borrador no sabe escribir y se conserva tal cual al mejorar un artículo. No se saca nada de una tabla ni
# de un enlace, porque quedarían partidos.
KEPT_RE = re.compile(
    rf"{OWN_BLOCK}|(?P<skip>{CODE}|{COMMENT}|^[ \t]*\|[^\n]*$|\]\([^()\n]*\{{[{{%][^\n]*?[%}}]\}}[^()\n]*\))"
    rf"|(?:(?:\[{IMAGE}\]\([^)\n]*\)|{IMAGE}|<img\b[^<>]*>)(?:\{{:[^}}\n]*\}})?[ \t]*)+|{SUMMARY_MARK}"
    r"|\{\{(?P<mark>[<%])\s*(?P<shortcode>[\w./-]+)(?:(?!\{\{|\}\}).)*\}\}"
    r"|\{%-?\s*(?P<liquid>\w+)(?:(?!\{%|%\}).)*%\}"
    rf"|^ {{0,3}}<(?!(?:{INLINE_TAGS})\b|https?:)(?P<tag>[A-Za-z][\w.-]*)\b[^<>]*>", re.S | re.M)
HIDDEN_RE = re.compile(rf"{CODE}|{COMMENT}", re.S | re.M)
MODULES_RE = re.compile(r"\s*(?:(?:import|export)\s[^\n]*(?:\n(?!\n)[^\n]*)*\n*)+")
COMMENT_RE = outside_code(COMMENT)
DEFINITION_RE = outside_code(r"^\[(?P<name>[^\]^][^\]]*)\]:[ \t]*(?P<url>\S+)[^\n]*$")
REFERENCE_RE = outside_code(r"\[(?P<text>[^\[\]]+)\](?:\[(?P<name>[^\]]*)\]|(?![\[(:]))")
INLINE_HTML_RE = outside_code(
    rf"<(?P<close>/?)(?P<tag>{INLINE_TAGS})\b(?P<attributes>[^<>]*)>|<(?P<url>https?://[^\s<>]+)>|<(?P<mail>[\w.+-]+@[\w.-]+)>")
LINK_TITLE_RE = outside_code(rf"(?<=\]\()(?P<url>{URL})[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*')(?=\))")
# Cursivas, que los borradores no usan, y otras formas de escribir una negrita. Pueden seguir en la línea de después, y
# una cursiva puede llevar una negrita dentro. Un guion bajo en mitad de una palabra es de la palabra.
_STAR, _LINE = r"[^*\n]|\n(?![ \t]*\n)", r"[^_\n]|\n(?![ \t]*\n)|(?<=\w)_(?=\w)"
_STRONG = rf"\*\*[^*\s](?:(?:{_STAR})*[^*\s])?\*\*"
EMPHASIS_RE = outside_code(
    rf"(?<![\w*\\])\*\*\*(?P<both>[^*\s](?:(?:{_STAR})*[^*\s])?)\*\*\*(?![\w*])"
    rf"|(?<![\w_\\])__(?P<bold>[^_\s](?:(?:{_LINE})*[^_\s])?)__(?![\w_])"
    rf"|(?<![*\\])(?:(?<!\w)|(?=\*\w))\*(?P<star>(?:{_STRONG}|[^*\s])(?:(?:{_STRONG}|{_STAR})*(?:{_STRONG}|[^*\s\\]))?)\*(?!\*)"
    rf"|(?<![\w_\\])_(?P<line>[^_\s](?:(?:{_LINE})*[^_\s\\])?)_(?![\w_])", rf"|\]\({URL}|https?://\S+")
# Títulos: subrayados, de cuarto nivel para abajo o con almohadillas también al final. Y las líneas separadoras.
_TITLE = r"(?! {0,3}(?:[-*+][ \t]|\d+[.)][ \t]|#{1,6}[ \t]|>|\||\[\[|(?:[-*_][ \t]*){3,}$)) {0,3}\S[^\n]*"
UNDERLINED_RE = outside_code(rf"(?:\A|(?<=\n\n))(?P<title>{_TITLE}(?:\n{_TITLE}){{0,2}})\n {{0,3}}(?P<line>=+|-+)[ \t]*$")
HEADING_RE = outside_code(r"^ {0,3}(?P<level>#{1,6})[ \t]+(?P<title>\S[^\n]*?)(?:[ \t]+#+)?[ \t]*$")
RULE_RE = outside_code(r"^ {0,3}(?P<sign>[-*_])(?:[ \t]*(?P=sign)){2,}[ \t]*$")
# Lo que queda en el texto y se rompería al reescribirlo: HTML, plantillas, notas al pie, tachados, subíndices, enlaces de
# wiki, directivas, fórmulas, listas de tareas, definiciones o una imagen en mitad de una frase. En MDX, además, cualquier
# llave es código. Un precio en dólares no es una fórmula: hace falta algún signo que al escribirlo se protegería.
UNSUPPORTED = (rf"(?<!\\)(?:{IMAGE}|<(?:/?[A-Za-z]|!--)(?:[^<>\n]|\n(?![ \t]*\n))*>|\{{\{{[^\n]*?\}}\}}|\{{%[^\n]*?%\}}"
               r"|\{[:#.][^}\n]*\}|\[\^[^\]\s]+\]|\[\[(?!conservar:)[^\]\n]+\]\]|~~[^~\n]+~~|~[^~\s]+~"
               r"|(?<![\w:]):[A-Za-z][\w-]*(?:\[[^\]\n]*\]|\{[^}\n]*\})|\$\$[^\n]+?\$\$"
               r"|(?<![$\w])\$(?=[^$\n]*[&<>{}~|*_\[\]\\])(?!\s|\d[\d.,]*\s)[^$\n]+?(?<!\s)\$(?![$\w{&]))"
               r"|^[ \t]*(?:[-*+]|\d+[.)])[ \t]+\[[ xX]\](?=[ \t])[^\n]*|^[ \t]*(?::{3,}|>[ \t>]*\[!\w+\])[^\n]*|^:[ \t]+\S[^\n]*")
UNSUPPORTED_RE = outside_code(UNSUPPORTED)
UNSUPPORTED_MDX_RE = outside_code(UNSUPPORTED + r"|(?<!\\)(?:\{[^{}\n]*\}?|\})|^(?:import|export)\s[^\n]*")
# Barras delante de un signo y entidades: al leer se deshacen, para que la IA vea el texto y no sus escapes.
ESCAPED_RE = outside_code(
    r"\\(?P<char>[!-/:-@\[-`{-~]|(?=\n))|(?P<entity>&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z]\w{1,30});)")
# Una tabla: la cabecera, la fila de guiones y las demás.
TABLE_RE = re.compile(
    r"(?P<table>^(?![ \t]*(?:`{3}|~{3}))[^\n]*\|[^\n]*\n(?=[^\n]*\|)[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$"
    rf"(?:\n[^\n]*\S[^\n]*)*)|{CODE}", re.S | re.M)

# Un título o una descripción acaban en el HTML de la plantilla, y Liquid no escapa lo que imprime.
METADATA_KEYS = ("headline", "seoTitle", "description", "excerpt")
METADATA_RE = re.compile(r"[<>{}\"]")


# --- De bloques a Markdown --------------------------------------------------------------

# El acento grave no lleva barra: junto a un trozo de código, algunos generadores los cuentan todos seguidos.
ENTITIES = {"&": "&amp;", "<": "&lt;", ">": "&gt;", "{": "&#123;", "}": "&#125;", "~": "&#126;", "|": "&#124;", "`": "&#96;"}
SPECIAL_RE = re.compile(r"[&<>{}~|\\`*_\[\]]")
# Al principio de un bloque, esto no sería texto: título, lista, separador, directiva o módulo de MDX.
BLOCK_START_RE = re.compile(r"^(?:#|[-+=:]|\d+[.)]|(?:import|export)\b)")
UNSAFE_URL_CHARS = {"(": "%28", ")": "%29", "{": "%7B", "}": "%7D", "|": "%7C", "\\": "%5C", "*": "%2A",
                    "[": "%5B", "]": "%5D", "&": "&amp;"}
# Un & solo se protege si con lo que le sigue parecería una entidad: Hugo no la deshace, y el enlace llevaría a otro sitio.
UNSAFE_URL_RE = re.compile(r"[(){}|\\*\[\]]|&(?=#?\w+;)")
# Una dirección escrita sin más: muchos generadores la convierten en enlace leyéndola tal cual, hasta el primer espacio.
BARE_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>`\"«»“”]+", re.I)
AFTER_URL_RE = re.compile(r"[?!.,:;')]*(?:\s|\Z)")  # detrás solo hay puntuación, que se queda fuera del enlace


def escape(text: str) -> str:
    return SPECIAL_RE.sub(lambda m: ENTITIES.get(m.group(0), "\\" + m.group(0)), text)


def block_text(text: str) -> str:
    """Protege el principio de un bloque: la primera letra va como entidad si empezaría otra cosa."""
    return f"&#{ord(text[0])};{text[1:]}" if BLOCK_START_RE.match(text) else text


def safe_url(url: str) -> str:
    return UNSAFE_URL_RE.sub(lambda m: UNSAFE_URL_CHARS[m.group(0)], url)


def heading(text: str) -> str:
    """Unas almohadillas al final de un título se tomarían por su cierre y desaparecerían."""
    return re.sub(r"#+$", lambda m: "&#35;" * len(m.group(0)), text)


def _add_link(out: List[str], label: str, url: str) -> None:
    if out and out[-1].endswith("!"):  # «¡Mira![aquí](…)» sería una imagen
        out[-1] = out[-1][:-1] + "&#33;"
    out.append(f"[{label}]({safe_url(url)})")


def _add_text(out: List[str], text: str, last: bool) -> None:
    """Texto protegido. Una dirección en la que haya que proteger algo, o con algo pegado detrás, va como enlace, para que
    lleve a donde dice. Y si no es de las que se pueden enlazar, de forma que nadie la convierta en uno."""
    position = 0
    for match in BARE_URL_RE.finditer(text):
        url = match.group(0)
        while url[-1] in "?!.,:;*_~'" or (url[-1] == ")" and url.count(")") > url.count("(")):  # es de la frase
            url = url[:-1]
        label, end = escape(url), match.start() + len(url)
        if label == url and AFTER_URL_RE.match(text[end:] + ("" if last else "…")):
            continue
        out.append(escape(text[position:match.start()]))
        position = end
        if EXTERNAL_URL_RE.match(url):
            _add_link(out, label, url)
        else:
            out.append(re.sub(r"[:.]", lambda m: f"&#{ord(m.group(0))};", label, count=1))
    out.append(escape(text[position:]))


def _entities(signs: str, text: str) -> str:
    return re.sub(signs, lambda m: f"&#{ord(m.group(0))};", text)


def _add_code(out: List[str], code: str, cell: bool, jekyll: bool) -> None:
    # No hay una forma de escribirlo que entiendan igual todos: va como texto. En Jekyll, ninguna tubería: kramdown enseña la
    # barra que la protege y, sin ella, el Markdown de GitHub, que también se puede usar ahí, sacaría el resto de la celda.
    if cell and ("\\|" in code or (jekyll and "|" in code)):
        out.append(_entities(r"[-.\"']", escape(code)))  # sin que la tipografía cambie «--» por una raya o las comillas por otras
        return
    code = code.replace("|", "\\|") if cell else code  # en una tabla, la barra separa celdas también en el código
    if out and out[-1].endswith("`"):  # pegado a otro trozo de código, los acentos de en medio se verían
        out[-1] = f"{out[-1][:-1]}{code}`"
    else:
        out.append(f"`{code}`")


def inline(text: str, links: Links, cell: bool = False, jekyll: bool = False) -> str:
    def render(nodes: Sequence[Node], label: bool = False, last: bool = True) -> str:
        out: List[str] = []
        for number, node in enumerate(nodes, 1):
            if node.kind == "code":
                _add_code(out, node.text, cell, jekyll)
            elif node.kind == "bold":  # con espacios pegados a los asteriscos no sería negrita: van fuera
                before, content, after = re.match(r"(\s*)(.*?)(\s*)$", render(node.children, label, False), re.S).groups()  # type: ignore[union-attr]
                out.append(f"{before}**{content}**{after}" if content else before)
            elif node.kind == "link":
                link = links.resolve(node.url)
                if link:
                    _add_link(out, render(node.children, True), link.href + link.tail)
                else:
                    out.append(render(node.children, label, last and number == len(nodes)))
            elif label:  # dentro de un enlace no puede haber otro
                out.append(escape(node.text))
            else:
                _add_text(out, node.text, last and number == len(nodes))
        return "".join(out)

    return render(parse_inline(text))


def _cell(text: str, links: Links, jekyll: bool) -> str:
    """El contenido de una celda. kramdown toma por separador una fila que solo lleve guiones, y no la enseña."""
    out = inline(text, links, cell=True, jekyll=jekyll)
    return _entities(r"\S", out) if jekyll and re.fullmatch(r"[-+:= ]+", out) else out


def _fence(block: Mapping[str, Any]) -> str:
    longest = max((len(run) for run in re.findall(r"`+", block["code"])), default=0)
    fence = "`" * max(3, longest + 1)
    language = FENCE_NAMES.get(block["language"], block["language"])
    return f"{fence}{re.sub(r'[^a-z0-9+#-]', '', language)}\n{block['code']}\n{fence}"


def render_body(draft: Mapping[str, Any], links: Links, jekyll: bool = False) -> str:
    kept = {k["id"]: k["raw"] for k in draft.get("kept") or []}
    chunks = [block_text(inline(draft["intro"], links))]
    for block in draft["blocks"]:
        kind = block["type"]
        if kind in ("h2", "h3"):
            chunks.append(("## " if kind == "h2" else "### ") + heading(inline(block["text"], links)))
        elif kind == "p":
            chunks.append(block_text(inline(block["text"], links)))
        elif kind == "callout":
            chunks.append("> " + block_text(inline(block["text"], links)))
        elif kind in ("ul", "ol"):
            marks = [f"{n}. " for n in range(1, len(block["items"]) + 1)] if kind == "ol" else ["- "] * len(block["items"])
            chunks.append("\n".join(m + block_text(inline(i, links)) for m, i in zip(marks, block["items"])))
        elif kind == "code":
            chunks.append(_fence(block))
        elif kind == "table":
            rows = [block["headers"], *block["rows"]]
            cells = ["| " + " | ".join(_cell(c, links, jekyll) for c in row) + " |" for row in rows]
            chunks.append("\n".join([cells[0], "|" + " --- |" * len(block["headers"]), *cells[1:]]))
        elif kind == KEEP and block["id"] in kept:
            chunks.append(kept[block["id"]])
    return "\n\n".join(chunks) + "\n"


def strip_code(text: str) -> str:
    """Quita los bloques y los trozos de código, donde nada se interpreta. En una tabla, ninguno pasa de una celda a otra."""
    text = re.sub(r"^(`{3,})[^`\n]*\n.*?^\1`*[ \t]*$", "", text, flags=re.S | re.M)
    text = re.sub(r"^\|.*$", lambda m: re.sub(r"(?<!\\)\|", "\n", m.group(0)), text, flags=re.M)
    return re.sub(r"`[^`\n]+`", "", text)


# --- De Markdown a texto -------------------------------------------------------------------


def _hint(raw: str) -> str:
    code = re.match(r"(?:`{3,}|~{3,})[ \t]*([^\s{]*)[^\n]*\n([^\n]*)", raw)
    if code:
        return collapse(f"código {code.group(1)} que empieza por «{collapse(code.group(2))[:60]}»")
    if raw.startswith("$$"):
        return "fórmula"
    if raw.startswith((">", ":::", "!!!", "???")):
        words = collapse(re.sub(r"(?m)^(?:>[ \t]*(?:\[!\w+\])?|:+|!!!|\?\?\?\+?)", "", raw))
        return f"aviso «{words[:60]}»"
    alt = re.search(r"!\[([^\]]*)\]|\balt=\"([^\"]*)\"", raw)
    if alt and (alt.group(1) or alt.group(2)):
        return f"imagen «{alt.group(1) or alt.group(2)}»"
    if raw.startswith("<!--"):
        return "corte del resumen"
    name = re.match(r"\{\{[<%]\s*([\w/-]+)|\{%\s*(\w+)|<([\w.-]+)|::([\w-]+)", raw)
    return "elemento " + next((g for g in name.groups() if g), "") if name else "imagen"


def _replace(pattern: "re.Pattern[str]", text: str, replace: Callable[["re.Match[str]"], str]) -> str:
    """Sustituye fuera del código."""
    return pattern.sub(lambda m: m.group(0) if m.group("skip") is not None else replace(m), text)


def _end(text: str, match: "re.Match[str]") -> int:
    """Dónde acaba un fragmento que se conserva: si abre un bloque, donde se cierra, contando los que lleve dentro.

    Devuelve 0 si no se puede sacar entero: no se cierra, o le sigue más texto en la misma línea.
    """
    tag, shortcode, liquid = match.group("tag"), match.group("shortcode"), match.group("liquid")
    stop = match.end()
    if tag:
        limits = rf"<(?P<close>/?){re.escape(tag)}\b[^<>]*?(?P<single>/?)>"
        stop = stop if tag.lower() in ("hr", "input", "embed") else 0
    elif shortcode:
        limits = (rf"\{{\{{{match.group('mark')}\s*(?P<close>/?)\s*{re.escape(shortcode)}(?![\w./-])"
                  r"(?:(?!\}\}).)*?(?P<single>/?)[>%]\}\}")
    elif liquid:
        limits = rf"\{{%-?\s*(?P<close>end|)(?P<single>){liquid}\b(?:(?!%\}}).)*%\}}"
    if tag or shortcode or liquid:
        depth = 0
        for limit in re.compile(limits, re.S).finditer(text, match.start()):
            depth += -1 if limit.group("close") else 0 if limit.group("single") else 1
            if depth <= 0:
                stop = limit.end()
                break
    return 0 if text[stop:].split("\n", 1)[0].strip() else stop


def _fence_indented(text: str) -> str:
    """El código sangrado con cuatro espacios pasa a ir entre cercas. Dentro de una lista, sangrar no es código."""
    out: List[str] = []
    code: List[str] = []
    fence, in_list, after_blank = "", False, True
    for line in [*text.split("\n"), "."]:  # la última línea, inventada, cierra lo que quede abierto
        indented = re.match(r" {4}|\t", line)
        if code and (indented or not line.strip()):
            code.append(line[indented.end():] if indented else "")
            continue
        if code:
            out += [_fence({"language": "", "code": "\n".join(code).rstrip()}), ""]
            code = []
        opening = re.match(r"[ \t]*(`{3,}(?=[^`]*$)|~{3,})", line)
        if fence:
            fence = "" if line.strip().startswith(fence) and not line.strip().strip("`~") else fence
        elif opening:
            fence = opening.group(1)
        elif indented and line.strip() and after_blank and not in_list:
            code = [line[indented.end():]]
            continue
        elif re.match(r" {0,3}(?:[-*+]|\d+[.)])\s", line):
            in_list = True
        elif after_blank and line[:1].strip() and not line.startswith("[[conservar:"):
            in_list = False
        after_blank = not line.strip()
        out.append(line)
    return "\n".join(out[:-1])


def _headings(text: str) -> str:
    """Los títulos, como los de los borradores (## y ###), y sin líneas separadoras, que no saben escribir."""
    text = _replace(UNDERLINED_RE, text, lambda m: ("# " if m.group("line")[0] == "=" else "## ") + collapse(m.group("title")))
    text = _replace(HEADING_RE, text, lambda m: f"{m.group('level')[:3]} {m.group('title')}")
    return _replace(RULE_RE, text, lambda m: "")


def _inline_markup(text: str) -> str:
    """HTML que solo da formato, enlaces sueltos y cursivas, en el marcado de los borradores."""
    links: List[str] = []

    def tag(match: "re.Match[str]") -> str:
        if match.group("url"):
            return f"[{match.group('url')}]({match.group('url')})"
        if match.group("mail"):
            return match.group("mail")
        name, closing = match.group("tag"), match.group("close")
        if name == "a":
            if closing:
                url = links.pop() if links else ""
                return f"]({url})" if url else ""
            href = re.search(r"\bhref=[\"']([^\"']+)", match.group("attributes"))
            if match.group("attributes").endswith("/"):  # un ancla, que no se cierra
                return ""
            links.append(html.unescape(href.group(1)) if href else "")
            return "[" if href else ""
        return {"b": "**", "strong": "**", "code": "`", "kbd": "`", "br": " "}.get(name, "")

    def emphasis(match: "re.Match[str]") -> str:
        strong = match.group("both") or match.group("bold")
        return f"**{strong}**" if strong else match.group("star") or match.group("line")

    text = _replace(INLINE_HTML_RE, text, tag)
    text = _replace(LINK_TITLE_RE, text, lambda m: m.group("url"))
    return _replace(EMPHASIS_RE, text, emphasis)


def _unescape(text: str) -> str:
    """El texto que protegen las barras y las entidades. En una tabla, una barra vertical que no separa celdas se queda
    como \\|, también si está en el código, donde no le hace falta."""

    def undo(part: str, row: bool) -> str:
        def char(match: "re.Match[str]") -> str:
            if match.group("skip") is not None:
                return match.group(0).replace("\\|", "|") if row else match.group(0)
            plain = html.unescape(match.group("entity")) if match.group("entity") else match.group("char")
            return "\\|" if row and plain == "|" else plain
        return ESCAPED_RE.sub(char, part)

    out, position = [], 0
    for table in TABLE_RE.finditer(text):
        if table.group("table"):
            out += [undo(text[position:table.start()], False), "\n".join(undo(row, True) for row in table.group(0).split("\n"))]
            position = table.end()
    return "".join([*out, undo(text[position:], False)])


def read_body(body: str, mdx: bool = False) -> Tuple[Article, str, str]:
    """El artículo en el marcado de los borradores y, aparte, los import y export del principio si es MDX y su H1, si
    el texto empieza por uno: lo pone el agente."""
    modules = MODULES_RE.match(body) if mdx else None
    if modules:
        body = body[modules.end():]

    # Los enlaces e imágenes por referencia ([texto][ref]) pasan a llevar su URL: al rehacer el texto se perdería.
    urls: Dict[str, str] = {}

    def define(match: "re.Match[str]") -> str:
        urls[match.group("name").lower()] = match.group("url").strip("<>")
        return ""

    def refer(match: "re.Match[str]") -> str:
        url = urls.get((match.group("name") or match.group("text")).lower())
        return f"[{match.group('text')}]({url})" if url else match.group(0)

    body = _replace(DEFINITION_RE, body, define)
    body = _replace(REFERENCE_RE, body, refer)

    visible = HIDDEN_RE.sub(lambda m: re.sub(r"[^\n]", "\0", m.group(0)), body)  # del mismo largo, sin código ni comentarios
    text, kept = extract_kept(body, KEPT_RE, _hint, lambda match: _end(visible, match))
    text = _inline_markup(_headings(_replace(COMMENT_RE, _fence_indented(text), lambda m: "")))
    # De código, solo se puede romper lo que no se ha podido conservar: un bloque especial dentro de una lista.
    odd = [collapse(m.group(0).split("\n", 1)[0] if m.group("skip") else m.group(0))[:40]
           for m in (UNSUPPORTED_MDX_RE if mdx else UNSUPPORTED_RE).finditer(text)
           if m.group("skip") is None or (m.group("fence") and not re.match(PLAIN_FENCE, m.group(0), re.M))]
    title = re.match(r"\s*(# .*)", text)
    text = _unescape(text[title.end():] if title else text)
    article = Article(body=re.sub(r"\n{3,}", "\n\n", text).strip(), kept=kept, unsupported=list(dict.fromkeys(odd)))
    return article, modules.group(0).strip() if modules else "", title.group(1) if title else ""


def iso_date(value: Any) -> str:
    text = str(value or "").strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", text):
        return text[:10]
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def first(value: Any) -> str:
    """El primer valor de una clave que puede ser un texto o una lista."""
    if isinstance(value, list):
        value = value[0] if value else ""
    return value if isinstance(value, str) else ""


def fill(pattern: str, slug: str, day: str, category: str = "", categories: Iterable[str] = ()) -> str:
    """Rellena {slug}, {date}, {year}, {month}, {day}, {category} y {categories} en un patrón de ruta."""
    year, month, date = (day or "0000-00-00").split("-")
    every = "/".join(dict.fromkeys(name.lower() for name in categories))  # todas y en minúsculas, como las pone Jekyll
    path = pattern.format(slug=slug, date=day, year=year, month=month, day=date, category=slugify(category), categories=every)
    return re.sub(r"/{2,}", "/", path)  # sin categoría no queda un hueco


class MarkdownSite(Site):
    code_languages = CODE_LANGUAGES
    safe_path = re.compile(r"^/(?:[A-Za-z0-9._~%-]+(?:/[A-Za-z0-9._~%-]+)*)?$")

    def __init__(self, *args: Any, preset: Preset, profile: str = "vca.json", categories: Iterable[str] = (),
                 configured: Iterable[str] = (), sitemap: Optional[Callable[[], List[str]]] = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.preset = preset
        self.profile_file = profile
        self.extra_categories = list(categories)
        self.configured = set(configured)
        self.sitemap = sitemap
        self.delimiter = "---"
        self.heading_in_body = False
        self.used_keys: "Counter[str]" = Counter()

    def prompt_rules(self) -> str:
        marks = " ni ".join(self.preset.templates)
        return (
            f"- En el código, tanto en bloques como en línea, no uses nunca {marks}: el generador de la web los "
            "interpretaría. Si un ejemplo los necesita, descríbelo con palabras.\n"
            "- En headline, seoTitle, description y excerpt no uses nunca <, >, {, } ni comillas dobles rectas: "
            "si hacen falta comillas, usa «»."
        )

    # --- lectura -------------------------------------------------------------------

    def _files(self) -> List[Path]:
        root = self.dir / self.preset.content_dir
        if not root.is_dir():
            raise SiteError(f"No existe la carpeta {self.preset.content_dir} en el repositorio (VCA_CONTENT_DIR)")
        return sorted(p for p in root.rglob("*") if p.suffix in EXTENSIONS and p.stem != "_index")

    def _slug(self, path: Path, matter: Optional[FrontMatter]) -> str:
        """El slug del front matter o, si no lo lleva, el que sale del nombre del archivo."""
        own = first(matter.get("slug")).strip("/").split("/")[-1] if matter else ""
        return own or DATE_PREFIX_RE.sub("", path.parent.name if path.stem == "index" else path.stem)

    def _categories(self, matter: FrontMatter, key: str) -> List[str]:
        """Las categorías de una clave. En Jekyll, un texto en `categories` son varias, separadas por espacios."""
        value = matter.get(key) if key else None
        if isinstance(value, str):
            value = value.split() if self.preset.jekyll and key == "categories" else [value]
        return [name for name in value if isinstance(name, str) and name] if isinstance(value, list) else []

    def _posts(self) -> List[Dict[str, Any]]:
        """Los artículos publicados, del más nuevo al más antiguo, y de paso las costumbres de su front matter."""
        fields = self.preset.fields
        posts: List[Dict[str, Any]] = []
        delimiters: "Counter[str]" = Counter()
        headings = 0
        self.used_keys = Counter()
        for path in self._files():
            matter = frontmatter.parse(path.read_text(encoding="utf-8"))
            if matter is None or matter.get("draft") is True or matter.get("published") is False:
                continue
            delimiters[matter.delimiter] += 1
            headings += bool(read_body(matter.body[:2000], path.suffix == ".mdx")[2])
            self.used_keys.update(e.key for e in matter.entries if e.key)
            prefix = DATE_PREFIX_RE.match(path.name)
            day = iso_date(first(matter.get(fields["date"])) or (prefix.group(1) if prefix else ""))
            slug = self._slug(path, matter)
            own = first(matter.get("permalink")) or first(matter.get("url"))
            category = first(self._categories(matter, fields.get("category", "")))
            every = [name for key in CATEGORY_KEYS for name in self._categories(matter, key)]
            posts.append({
                "slug": slug,
                "title": first(matter.get(fields["title"])) or slug,
                "excerpt": first(matter.get(fields.get("excerpt", ""))) or first(matter.get(fields["description"])),
                "category": category,
                "date": day,
                "modified": iso_date(first(matter.get(fields.get("modified", "")))) if fields.get("modified") else "",
                "path": encode_path(own) if re.match(r"^/[^:]*$", own) else self._path(slug, day, category, every),
                "file": path.relative_to(self.dir).as_posix(),
            })
        self.delimiter = delimiters.most_common(1)[0][0] if delimiters else "---"
        self.heading_in_body = bool(posts) and headings * 2 > len(posts)
        return sorted(posts, key=lambda p: p["date"], reverse=True)

    def _profile(self) -> Dict[str, Any]:
        """`vca.json` en la raíz del repositorio (opcional): servicios, proyectos, páginas y categorías."""
        path = self.dir / self.profile_file
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise SiteError(f"{self.profile_file} no es un JSON válido: {exc}") from None
        if not isinstance(data, dict):
            raise SiteError(f"{self.profile_file} debe ser un objeto JSON")
        for section in ("services", "projects"):
            for item in data.get(section) or []:
                if not isinstance(item, dict) or not item.get("slug") or not item.get("name"):
                    raise SiteError(f"{self.profile_file}: cada elemento de «{section}» necesita slug y name")
        return data

    def load(self) -> SiteData:
        posts = self._posts()
        profile = self._profile()
        used = [name for name, _ in Counter(p["category"] for p in posts if p["category"]).most_common()]
        categories = self.extra_categories or profile.get("categories") or used or ["Blog"]
        pages: Dict[str, str] = {"/": "Inicio"}
        for url in self.sitemap() if self.sitemap else []:
            pages[url] = clean_path(url).rsplit("/", 1)[-1].replace("-", " ").capitalize() or "Inicio"
        pages.update({str(p): "" for p in profile.get("pages") or []})
        services = [self._catalog_item(s) for s in profile.get("services") or []]
        projects = [self._catalog_item(p) for p in profile.get("projects") or []]
        pages.update({item["url"]: item["name"] for item in services + projects if item.get("url")})
        known = {clean_path(p["path"]) for p in posts}
        pages = {path: title for path, title in pages.items() if clean_path(path) not in known}
        pages.update({p["path"]: p["title"] for p in posts})
        return SiteData(posts, list(categories), services, projects, pages)

    @staticmethod
    def _catalog_item(item: Mapping[str, Any]) -> Dict[str, Any]:
        """Un servicio o proyecto del perfil con los campos que usa el agente."""
        summary = str(item.get("description") or "")
        return {"group": "", "lead": summary, "tagline": summary, "summary_card": summary, "bullets": [], **item}

    def _path(self, slug: str, day: str, category: str, every: Iterable[str]) -> str:
        return encode_path(fill(self.preset.post_url, slug, day, category, every))

    def article_path(self, slug: str, day: str, category: str = "") -> str:
        if not self.used_keys and (self.dir / self.preset.content_dir).is_dir():
            self._posts()  # recién arrancado: hay que ver si esa web usa categorías
        written = self._wants("category") and self.preset.fields["category"] in CATEGORY_KEYS
        return self._path(slug, day, category, [category] if category and written else [])

    def _post(self, slug: str) -> Dict[str, Any]:
        post = next((p for p in self._posts() if p["slug"] == slug), None)
        if post is None:
            raise SiteError(f"No encuentro el artículo {slug}")
        return post

    def path_of(self, slug: str) -> str:
        return str(self._post(slug)["path"])

    def files(self, slug: str, kind: str, day: str) -> List[str]:
        if kind == "improve":
            return [self._post(slug)["file"]]
        return [f"{self.preset.content_dir}/{fill(self.preset.content_file, slug, day)}"]

    def _read(self, text: str, path: str) -> FrontMatter:
        matter = frontmatter.parse(text)
        if matter is None:
            raise SiteError(f"{path} no tiene front matter")
        return matter

    def _article(self, text: str, path: str) -> Tuple[Article, str, str]:
        return read_body(self._read(text, path).body, mdx=path.endswith(".mdx"))

    def read_article(self, slug: str) -> Article:
        path = self._post(slug)["file"]
        return self._article((self.dir / path).read_text(encoding="utf-8"), path)[0]

    def unsupported(self, post: Mapping[str, Any]) -> List[str]:
        return self._article((self.dir / post["file"]).read_text(encoding="utf-8"), post["file"])[0].unsupported

    def source(self, slug: str) -> str:
        path: Path = self.dir / self._post(slug)["file"]
        return path.read_text(encoding="utf-8")

    def _branch_file(self, ref: str, slug: str) -> str:
        """El archivo del artículo en el PR: su nombre puede llevar la fecha en que se redactó."""
        found = []
        for name in self.changed_files(ref):
            if Path(name).suffix not in EXTENSIONS:
                continue
            try:
                matter = frontmatter.parse(self.read_at(ref, name))
            except SiteError:  # borrado en la rama
                continue
            if self._slug(Path(name), matter) == slug:
                found.append(name)
        if len(found) != 1:
            raise ManualChanges(f"No encuentro el artículo {slug} en la rama {ref}")
        return found[0]

    def read_branch(self, branch: str, slug: str) -> Article:
        path = self._branch_file(branch, slug)
        return self._article(self.read_at(branch, path), path)[0]

    def besides_text(self, ref: str, slug: str) -> str:
        path = self._branch_file(ref, slug)
        matter = self._read(self.read_at(ref, path), path)
        article, modules, title = self._article(self.read_at(ref, path), path)
        dates = {self.preset.fields.get(name) for name in ("date", "modified")}
        return "\n".join([
            Path(path).parent.as_posix(), DATE_PREFIX_RE.sub("", Path(path).name), modules, title,
            *(line for entry in matter.entries if entry.key not in dates for line in entry.lines),
            *(m.group(0) for m in COMMENT_RE.finditer(matter.body) if m.group("skip") is None),
            *sorted(k["raw"] for k in article.kept)])

    # --- escritura -----------------------------------------------------------------

    def check(self, draft: Mapping[str, Any], data: SiteData) -> List[str]:
        errors = [f"{key} no puede contener <, >, {{, }} ni comillas dobles rectas"
                  for key in METADATA_KEYS if METADATA_RE.search(draft[key])]
        if any(METADATA_RE.search(k) for k in draft["keywords"]):
            errors.append("Las palabras clave no pueden contener <, >, {, } ni comillas dobles rectas")
        body = render_body(draft, self.links(data, errors), self.preset.jekyll)
        for fragment in draft.get("kept") or []:
            body = body.replace(fragment["raw"], "")  # viene del propio artículo publicado, no de la IA
        prose = strip_code(body)
        if re.search(r"[<{}`]", prose):
            errors.append("Queda HTML o sintaxis de plantilla fuera del código")
        found = [mark for mark in self.preset.templates if mark in body]
        if found:
            errors.append(f"El código contiene {' y '.join(found)}: el generador de la web lo interpretaría")
        return errors

    def _wants(self, name: str) -> bool:
        """Si hay que escribir un campo: los básicos siempre; los demás, si esa web ya los usa o se han pedido."""
        key = self.preset.fields.get(name, "")
        return bool(key) and (name in REQUIRED_FIELDS or name in self.configured or bool(self.used_keys[key]))

    def _set(self, matter: FrontMatter, name: str, value: Any) -> None:
        if not self._wants(name) or not value:
            return
        key = self.preset.fields[name]
        if key in LIST_KEYS and not isinstance(value, list):
            value = [value]
        matter.set(key, value, literal=name in ("date", "modified"))

    def write_article(self, slug: str, draft: Mapping[str, Any], entry: Mapping[str, Any], kind: str,
                      data: SiteData) -> List[str]:
        day = entry["date"]
        path = self.files(slug, kind, day)[0]
        target = self.dir / path
        body = render_body(draft, self.links(data), self.preset.jekyll)
        modules, title = "", "# …" if self.heading_in_body else ""
        if kind == "new":
            if target.exists():  # un borrador sin publicar, por ejemplo
                raise SiteError(f"Ya existe el archivo {path}")
            matter = FrontMatter(self.delimiter)
            self._set(matter, "date", day)
        else:
            original = target.read_text(encoding="utf-8")
            matter = self._read(original, path)
            _, modules, title = self._article(original, path)
            self._set(matter, "modified", entry.get("modified"))
        self._set(matter, "title", draft["headline"])
        self._set(matter, "description", draft["description"])
        self._set(matter, "excerpt", draft["excerpt"])
        if kind == "new":
            self._set(matter, "category", draft["category"])
            self._set(matter, "keywords", draft["keywords"])
            for key, value in self.preset.extra.items():
                matter.set(key, value)
        title = f"# {escape(draft['headline'])}" if title else ""
        matter.body = "\n\n".join(part for part in (modules, title, body) if part)
        write_lf(target, matter.dump())
        return [path]

    def check_branch(self, branch: str, slug: str) -> None:
        self.check_only(branch, [self._branch_file(branch, slug)])

    def adopt(self, branch: str, slug: str, kind: str, day: str) -> List[str]:
        self.check_branch(branch, slug)
        path = self._branch_file(branch, slug)
        matter = self._read(self.read_at(branch, path), path)
        if kind == "new" and path == self.files(slug, kind, iso_date(first(matter.get(self.preset.fields["date"]))))[0]:
            path = self.files(slug, kind, day)[0]  # sigue donde lo puso el agente: con la fecha nueva, si va en el nombre
        key = self.preset.fields.get("date" if kind == "new" else "modified")
        if key and matter.has(key):
            matter.set(key, day, literal=True)
        write_lf(self.dir / path, matter.dump())
        return [path]

    def lint(self, paths: List[str]) -> None:
        for path in paths:
            matter = frontmatter.parse((self.dir / path).read_text(encoding="utf-8"))
            if matter is None or not matter.get(self.preset.fields["title"]):
                raise SiteError(f"El front matter de {path} no se puede leer")
