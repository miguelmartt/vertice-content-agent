"""Web en Laravel con el blog en un registro PHP y una vista Blade por artículo (como verticedev.es).

- El registro es `App\\Support\\Blog::posts()`, junto a `Services` y `Portfolio`. Se lee con PHP por
  reflexión, sin arrancar Laravel, así que solo hace falta el binario de PHP.
- Cada artículo es `resources/views/blog/<slug>.blade.php` y extiende `layouts.article`.

Blade compila a PHP, así que un texto que cuele una directiva ejecuta código en el servidor. Por eso no se
«escapa Blade», que tiene demasiados casos raros: @, {, }, < y > se escriben como entidades HTML, el navegador los
pinta igual y Blade no ve ninguna directiva, eco, comentario ni etiqueta. Los metadatos van dentro de @extends,
donde no valen las entidades: ahí esos caracteres se rechazan, porque PHP ejecuta un «<?» aunque esté en una
cadena. `check` comprueba al final que en la vista no queda nada de eso fuera de la plantilla.
"""

from __future__ import annotations

import html
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Sequence, Tuple

from ..article import Article, extract_kept
from ..drafts import KEEP, Links, inline_html
from ..markup import html_to_markup
from ..util import child_env, collapse
from .base import ManualChanges, Site, SiteData, SiteError, write_lf

REGISTRY = "app/Support/Blog.php"
INDENT = "    "

DUMP_PHP = r"""
$root = $argv[1];
foreach (['Blog', 'Services', 'Portfolio'] as $class) {
    require $root.'/app/Support/'.$class.'.php';
}
$call = function ($class, $method) {
    return (new ReflectionMethod($class, $method))->invoke(null);
};
echo json_encode([
    'posts' => $call(App\Support\Blog::class, 'posts'),
    'categories' => App\Support\Blog::CATEGORIES,
    'services' => $call(App\Support\Services::class, 'services'),
    'projects' => $call(App\Support\Portfolio::class, 'projects'),
], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
"""

STATIC_PAGES = {
    "/": "Inicio", "/servicios": "Servicios", "/blog": "Blog", "/portfolio": "Portfolio",
    "/identidad": "Sobre mí", "/ahora": "Ahora",
}
REGISTRY_KEYS = ("slug", "title", "excerpt", "category", "date", "modified", "reading")

# Los que carga resources/js/prism.js (más los que trae el núcleo de Prism).
CODE_LANGUAGES = {"php", "bash", "sql", "yaml", "json", "ini", "python", "docker", "javascript", "css", "markup"}

BLADE_CHARS_RE = re.compile(r"[@{}]")
BLADE_ENTITIES = {"@": "&#64;", "{": "&#123;", "}": "&#125;"}
# Lo único de Blade que puede haber en la vista: la plantilla y los url() de enlaces internos ya comprobados.
TEMPLATE_RE = re.compile(
    r"@extends\('layouts\.article', \[|@section\('(?:intro|body)'\)|@endsection"
    r"|\{\{ url\('/(?:[a-z0-9][a-z0-9-]*(?:/[a-z0-9][a-z0-9-]*)*)?'\) \}\}"
)
# Campos que van como parámetros de @extends: ahí no sirven entidades, así que se rechazan.
METADATA_KEYS = ("headline", "seoTitle", "description", "excerpt", "cta")
METADATA_RE = re.compile(r"[@{}<>]")
EXTENDS_RE = re.compile(r"@extends\('layouts\.article',\s*\[")
OWN_PARAM_RE = re.compile(
    r"(?:(?://|#)[^\n]*\n\s*|/\*.*?\*/\s*)*['\"](?:headline|seoTitle|description|keywords|cta)['\"]\s*=>", re.S)
OWN_SECTION_RE = re.compile(r"@section\('(?:intro|body)'\).*?@endsection", re.S)

# El job check-debug de CI rechaza esto en cualquier .blade.php, también dentro de un bloque de código.
DEBUG_RE = re.compile(r"\b(dd|dump|var_dump|print_r)\s*\(")
FORBIDDEN_RENDERED = [
    (re.compile(r"style\s*=", re.I), "atributo style"),
    (re.compile(r"<style", re.I), "etiqueta <style>"),
    (re.compile(r"<script", re.I), "etiqueta <script>"),
    (re.compile(r"console\.log\s*\("), "console.log("),
    (re.compile(r"<\?"), "código PHP"),
    (re.compile(r"</?(?:x[-:]|livewire:)", re.I), "un componente de Blade"),
]

# Lo que un borrador no sabe escribir y se conserva tal cual al mejorar un artículo (fuera de los bloques de código).
KEPT_RE = re.compile(
    r"(?P<skip><pre\b.*?</pre>)"
    r"|<(?P<tag>figure|picture|video|audio|iframe|svg|details|object)\b.*?</(?P=tag)\s*>|<img\b[^>]*>"
    r"|@include(?:If|When|Unless|First)?\s*\((?:[^()]|\([^()]*\))*\)",
    re.S | re.I,
)


# --- Blog.php: funciones puras, con tests ---------------------------------------------


def php_str(value: str) -> str:
    """Literal de cadena PHP entre comillas simples."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def php_value(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return json.dumps(value)
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, dict):
        return "[" + ", ".join(f"{php_value(k)} => {php_value(v)}" for k, v in value.items()) + "]"
    if isinstance(value, list):
        return "[" + ", ".join(php_value(v) for v in value) + "]"
    return php_str(str(value))


def registry_line(post: Mapping[str, Any]) -> str:
    """Entrada de Blog::posts() en una línea: primero los campos de siempre y luego los que añada esa web."""
    keys = [k for k in REGISTRY_KEYS if post.get(k)] + [k for k in post if k not in REGISTRY_KEYS]
    return " " * 12 + "[" + ", ".join(f"{php_str(k)} => {php_value(post[k])}" for k in keys) + "],"


def _skip_string(source: str, start: int) -> int:
    """Posición de la comilla que cierra la cadena que empieza en `start`."""
    i = start + 1
    while i < len(source) and source[i] != source[start]:
        i += 2 if source[i] == "\\" else 1
    return i


def _code(source: str, start: int) -> Iterator[Tuple[int, str]]:
    """Recorre código PHP saltándose las cadenas y los comentarios."""
    i = start
    while i < len(source):
        char = source[i]
        if char in "'\"":
            i = _skip_string(source, i)
        elif char == "#" or source.startswith("//", i):
            i = source.find("\n", i) if "\n" in source[i:] else len(source)
        elif source.startswith("/*", i):
            i = source.find("*/", i) + 1 if "*/" in source[i:] else len(source)
        else:
            yield i, char
        i += 1


def _posts_start(source: str) -> int:
    match = re.search(r"private static function posts\(\)[^{]*\{\s*return \[\n", source)
    if not match:
        raise SiteError("No encuentro 'return [' de Blog::posts()")
    return match.end()


def entries(source: str) -> List[Tuple[int, int]]:
    """Principio y final de cada entrada de Blog::posts(), esté en una línea o en varias."""
    spans: List[Tuple[int, int]] = []
    depth, opened = 0, 0
    for i, char in _code(source, _posts_start(source)):
        if char == "[":
            opened = opened if depth else i
            depth += 1
        elif char == "]":
            if depth == 0:
                return spans
            depth -= 1
            if depth == 0:
                spans.append((opened, i + 1))
    raise SiteError("No encuentro el final de la lista de Blog::posts()")


def find_entry(source: str, slug: str) -> Tuple[int, int]:
    pattern = re.compile(r"['\"]slug['\"]\s*=>\s*['\"]" + re.escape(slug) + r"['\"]")
    found = [span for span in entries(source) if pattern.search(source[slice(*span)])]
    if len(found) != 1:
        raise SiteError(f"Esperaba una entrada con el slug {slug} en Blog.php y hay {len(found)}")
    return found[0]


def insert_post(source: str, line: str) -> str:
    """Añade una entrada al principio de Blog::posts() (el primero es el destacado)."""
    start = _posts_start(source)
    return source[:start] + line + "\n" + source[start:]


def replace_post(source: str, slug: str, line: str) -> str:
    start, end = find_entry(source, slug)
    return source[:start] + line.strip().rstrip(",") + source[end:]


def without_entry(source: str, slug: str) -> str:
    """El registro sin la entrada de un artículo y en una sola línea, para comparar lo demás."""
    try:
        start, end = find_entry(source, slug)
    except SiteError:
        return collapse(source)
    return collapse(source[:start] + source[end:].lstrip().removeprefix(","))


def with_date(entry: str, key: str, day: str) -> str:
    return re.sub(r"(['\"]" + key + r"['\"]\s*=>\s*['\"])\d{4}-\d{2}-\d{2}", lambda m: m.group(1) + day, entry, count=1)


# --- Vista Blade ------------------------------------------------------------------------


def blade_safe(text: str) -> str:
    """Escapa HTML y codifica @, { y } como entidades: Blade no encuentra nada que compilar."""
    return BLADE_CHARS_RE.sub(lambda m: BLADE_ENTITIES[m.group(0)], html.escape(text, quote=True))


def inline(text: str, links: Links) -> str:
    return inline_html(text, links, blade_safe, lambda href: "{{ url('" + href + "') }}")


def _table(block: Mapping[str, Any], links: Links) -> List[str]:
    i2, i3, i4, i5 = INDENT * 2, INDENT * 3, INDENT * 4, INDENT * 5
    lines = [f'{INDENT}<div class="table-wrap">', f'{i2}<table class="table-stack">', f"{i3}<thead>", f"{i4}<tr>"]
    lines += [f'{i5}<th scope="col">{inline(h, links)}</th>' for h in block["headers"]]
    lines += [f"{i4}</tr>", f"{i3}</thead>", f"{i3}<tbody>"]
    for row in block["rows"]:
        lines.append(f"{i4}<tr>")
        for header, cell in zip(block["headers"], row):
            lines.append(f'{i5}<td data-label="{blade_safe(header)}">{inline(cell, links)}</td>')
        lines.append(f"{i4}</tr>")
    return [*lines, f"{i3}</tbody>", f"{i2}</table>", f"{INDENT}</div>"]


def render_blocks(draft: Mapping[str, Any], links: Links) -> str:
    kept = {k["id"]: k["raw"] for k in draft.get("kept") or []}
    chunks: List[List[str]] = []
    for block in draft["blocks"]:
        kind = block["type"]
        if kind in ("h2", "h3", "p"):
            chunks.append([f"{INDENT}<{kind}>{inline(block['text'], links)}</{kind}>"])
        elif kind in ("ul", "ol"):
            items = [f"{INDENT * 2}<li>{inline(i, links)}</li>" for i in block["items"]]
            chunks.append([f"{INDENT}<{kind}>", *items, f"{INDENT}</{kind}>"])
        elif kind == "code":
            code = blade_safe(block["code"])
            chunks.append([f'{INDENT}<pre><code class="language-{blade_safe(block["language"])}">{code}</code></pre>'])
        elif kind == "callout":
            chunks.append([f'{INDENT}<div class="callout callout-accent">',
                           f"{INDENT * 2}<p>{inline(block['text'], links)}</p>", f"{INDENT}</div>"])
        elif kind == "table":
            chunks.append(_table(block, links))
        elif kind == KEEP and block["id"] in kept:
            chunks.append([INDENT + kept[block["id"]]])
    return "\n\n".join("\n".join(c) for c in chunks)


def view_extras(view: str) -> Tuple[List[str], str]:
    """Lo que hay en una vista además de lo que escribe el agente: parámetros como 'ctaLabel' y otras secciones."""
    match = EXTENDS_RE.search(view)
    if not match:
        return [], ""
    params: List[str] = []
    depth, start = 0, match.end()
    for i, char in _code(view, start):
        if char in "[(":
            depth += 1
        elif char in "])" and depth:
            depth -= 1
        elif char in ",]" and not depth:
            params.append(view[start:i].strip())
            start = i + 1
            if char == "]":
                break
    rest = OWN_SECTION_RE.sub("", re.sub(r"^\s*\)", "", view[start:]))
    return [p for p in params if p and not OWN_PARAM_RE.match(p)], re.sub(r"\n{3,}", "\n\n", rest).strip()


def render_view(draft: Mapping[str, Any], links: Links, params: Sequence[str] = (), rest: str = "") -> str:
    """Vista Blade completa para resources/views/blog/<slug>.blade.php."""
    keywords = ", ".join(php_str(k) for k in draft["keywords"])
    lines = [
        f"{INDENT}'headline' => {php_str(draft['headline'])},",
        f"{INDENT}'seoTitle' => {php_str(draft['seoTitle'])},",
        f"{INDENT}'description' => {php_str(draft['description'])},",
        f"{INDENT}'keywords' => [{keywords}],",
        f"{INDENT}'cta' => {php_str(draft['cta'])},",
        *(f"{INDENT}{param}," for param in params),
    ]
    return (
        "@extends('layouts.article', [\n" + "\n".join(lines) + "\n])\n\n"
        f"@section('intro')\n{INDENT}{inline(draft['intro'], links)}\n@endsection\n\n"
        f"@section('body')\n{render_blocks(draft, links)}\n@endsection\n" + (f"\n{rest}\n" if rest else "")
    )


def _markup(source: str) -> str:
    source = re.sub(r"\{\{--.*?--\}\}", "", source, flags=re.S)
    source = re.sub(r"\{\{\s*url\('([^']+)'\)\s*\}\}", r"\1", source)
    return html_to_markup(re.sub(r"@(?:end)?verbatim\b", "", source))


def _hint(raw: str) -> str:
    alt = re.search(r"\balt=\"([^\"]+)\"", raw)
    if alt:
        return f"imagen «{html.unescape(alt.group(1))}»"
    tag = re.match(r"<(\w+)|@(\w+)", raw)
    return f"elemento {tag.group(1) or tag.group(2)}" if tag else "elemento"


def read_view(view: str) -> Article:
    """El artículo de una vista Blade, en el marcado de los borradores."""
    sections: Dict[str, str] = {}
    for name in ("intro", "body"):
        match = re.search(r"@section\('" + name + r"'\)(.*?)@endsection", view, re.S)
        sections[name] = match.group(1) if match else ""
    source, kept = extract_kept(sections["body"], KEPT_RE, _hint)
    body = re.sub(r"\s*(\[\[conservar:\d+\]\])\s*", r"\n\n\1\n\n", _markup(source)).strip()
    return Article(intro=_markup(sections["intro"]), body=re.sub(r"\n{3,}", "\n\n", body), kept=kept)


class LaravelSite(Site):
    code_languages = CODE_LANGUAGES
    own_metadata = ("seoTitle", "cta")

    def __init__(self, *args: Any, php_bin: str = "php", **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.php_bin = php_bin

    def prompt_rules(self) -> str:
        return (
            "- En el código no uses nunca dd(, dump(, var_dump(, print_r( ni console.log( (la CI de la web lo rechaza): "
            "usa Log::debug(), logger() o un comentario. Tampoco etiquetas <script> o <style> ni atributos style=.\n"
            "- En headline, seoTitle, description, excerpt, cta y keywords no uses nunca los caracteres @, {, }, < ni >.\n"
            "- El código solo puede ir en estos lenguajes: " + ", ".join(sorted(CODE_LANGUAGES)) + "."
        )

    def load(self) -> SiteData:
        proc = subprocess.run(
            [self.php_bin, "-r", DUMP_PHP, "--", str(self.dir)],
            capture_output=True, text=True, encoding="utf-8", timeout=60, env=child_env(),
        )
        if proc.returncode != 0:
            raise SiteError(f"PHP no ha podido leer los registros: {(proc.stderr or proc.stdout).strip()[-500:]}")
        data = json.loads(proc.stdout)
        posts = [{**p, "path": self.article_path(p["slug"], p["date"])} for p in data["posts"]]
        services = [{**s, "url": f"/servicios/{s['slug']}"} for s in data["services"]]
        projects = [{**p, "url": f"/portfolio/{p['slug']}"} for p in data["projects"]]
        pages = {**STATIC_PAGES, **{p["path"]: p["title"] for p in posts},
                 **{item["url"]: item["name"] for item in services + projects}}
        return SiteData(posts, data["categories"], services, projects, pages)

    def article_path(self, slug: str, day: str, category: str = "") -> str:
        return f"/blog/{slug}"

    def path_of(self, slug: str) -> str:
        return self.article_path(slug, "")

    def files(self, slug: str, kind: str, day: str) -> List[str]:
        return [REGISTRY, f"resources/views/blog/{slug}.blade.php"]

    def view_file(self, slug: str) -> Path:
        return self.dir / "resources" / "views" / "blog" / f"{slug}.blade.php"

    def view(self, slug: str) -> str:
        path = self.view_file(slug)
        if not path.is_file():
            raise SiteError(f"No encuentro la vista del artículo {slug}")
        return path.read_text(encoding="utf-8")

    def read_article(self, slug: str) -> Article:
        return read_view(self.view(slug))

    def source(self, slug: str) -> str:
        registry = (self.dir / REGISTRY).read_text(encoding="utf-8")
        return registry[slice(*find_entry(registry, slug))] + "\n" + self.view(slug)

    def read_branch(self, branch: str, slug: str) -> Article:
        return read_view(self.read_at(branch, f"resources/views/blog/{slug}.blade.php"))

    def _entry_at(self, ref: str, slug: str) -> str:
        """La entrada del artículo en Blog.php, tal como está en una rama o en un commit."""
        registry = self.read_at(ref, REGISTRY)
        try:
            return registry[slice(*find_entry(registry, slug))]
        except SiteError as exc:
            raise ManualChanges(str(exc)) from None

    def besides_text(self, ref: str, slug: str) -> str:
        view = self.read_at(ref, self.files(slug, "", "")[1])
        entry = re.sub(r"(['\"](?:date|modified)['\"]\s*=>\s*)(['\"])[\d-]*\2", r"\1", self._entry_at(ref, slug))
        comments = re.findall(r"\{\{--.*?--\}\}", view, re.S)
        return "\n".join([entry, OWN_SECTION_RE.sub("", view), *comments, *sorted(k["raw"] for k in read_view(view).kept)])

    def check(self, draft: Mapping[str, Any], data: SiteData) -> List[str]:
        errors = [f"{key} no puede contener @, {{, }}, < ni > (la plantilla los interpretaría)"
                  for key in METADATA_KEYS if METADATA_RE.search(draft[key])]
        if any(METADATA_RE.search(k) for k in draft["keywords"]):
            errors.append("Las palabras clave no pueden contener @, {, }, < ni >")
        view = render_view(draft, self.links(data, errors))
        for fragment in draft.get("kept") or []:
            view = view.replace(fragment["raw"], "")  # viene del propio artículo publicado, no de la IA
        if DEBUG_RE.search(view):
            errors.append("Contiene dd(, dump(, var_dump( o print_r(: CI lo rechaza incluso dentro de un bloque de código")
        errors += [f"La vista contiene {label}" for pattern, label in FORBIDDEN_RENDERED if pattern.search(view)]
        if BLADE_CHARS_RE.search(TEMPLATE_RE.sub("", view)):
            errors.append("La vista contiene sintaxis de Blade fuera de la plantilla")
        return errors

    def _write(self, slug: str, kind: str, line: str, view: str) -> List[str]:
        registry = self.dir / REGISTRY
        source = registry.read_text(encoding="utf-8")
        source = insert_post(source, line) if kind == "new" else replace_post(source, slug, line)
        write_lf(registry, source)
        write_lf(self.view_file(slug), view)
        return self.files(slug, kind, "")

    def write_article(self, slug: str, draft: Mapping[str, Any], entry: Mapping[str, Any], kind: str,
                      data: SiteData) -> List[str]:
        original: Dict[str, Any] = (data.post(slug) or {}) if kind == "improve" else {}
        post = {k: v for k, v in {**original, **entry}.items() if k != "path"}
        extras = view_extras(self.view(slug)) if kind == "improve" else ([], "")
        return self._write(slug, kind, registry_line(post), render_view(draft, self.links(data), *extras))

    def check_branch(self, branch: str, slug: str) -> None:
        self.check_only(branch, self.files(slug, "", ""))
        # El artículo es solo una entrada de Blog.php: al rehacer la rama se perdería lo que hayas cambiado en las demás.
        before = self._git("show", f"{self.fork(branch)}:{REGISTRY}")
        if without_entry(self.read_at(branch, REGISTRY), slug) != without_entry(before, slug):
            raise ManualChanges(f"El PR tiene cambios tuyos en otras partes de {REGISTRY}")

    def adopt(self, branch: str, slug: str, kind: str, day: str) -> List[str]:
        self.check_branch(branch, slug)
        entry = with_date(self._entry_at(branch, slug), "date" if kind == "new" else "modified", day)
        return self._write(slug, kind, " " * 12 + entry + ",", self.read_at(branch, self.files(slug, kind, day)[1]))

    def lint(self, paths: List[str]) -> None:
        for path in paths:
            if path.endswith(".php") and not path.endswith(".blade.php"):
                proc = subprocess.run([self.php_bin, "-l", str(self.dir / path)],
                                      capture_output=True, text=True, timeout=60, env=child_env())
                if proc.returncode != 0:
                    raise SiteError(f"Error de sintaxis PHP en {path}: {proc.stdout.strip()[-300:]}")
