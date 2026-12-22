"""Web en Laravel: registro PHP y vista Blade. Lo que escribe la IA nunca puede ejecutarse en el servidor."""

import re
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.helpers import good_draft, site_data
from vca import drafts
from vca.article import Article
from vca.sites import ManualChanges, SiteError, laravel
from vca.sites.laravel import LaravelSite

BLOG_PHP = r"""<?php

namespace App\Support;

class Blog
{
    public const CATEGORIES = ['DevOps', 'Negocio'];

    public static function all(): array
    {
        return self::posts();
    }

    /**
     * Artículos.
     */
    private static function posts(): array
    {
        return [
            // El primero es el destacado ] [
            ['slug' => 'uno', 'title' => 'Uno: [guía] d\'or', 'excerpt' => 'Primero', 'category' => 'DevOps', 'date' => '2026-01-01', 'reading' => '4 min'],
            [
                'slug' => 'dos',
                'title' => "Dos ] 'raro'",
                'excerpt' => 'Segundo',
                'category' => 'Negocio',
                'date' => '2025-12-01',
                'reading' => '5 min',
                'image' => '/img/dos.png',
                'tags' => ['a', 'b'],
                'featured' => true,
            ],
        ];
    }
}
"""
SERVICES_PHP = r"""<?php

namespace App\Support;

class Services
{
    private static function services(): array
    {
        return [['slug' => 'web', 'name' => 'Webs', 'group' => 'software', 'seo' => ['title' => 'Webs']]];
    }
}
"""
PORTFOLIO_PHP = r"""<?php

namespace App\Support;

class Portfolio
{
    private static function projects(): array
    {
        return [['slug' => 'arraystock', 'name' => 'ArrayStock']];
    }
}
"""
VIEW = r"""@extends('layouts.article', [
    'headline' => 'Dos',
])

@section('intro')
    Hola <strong>mundo</strong> &amp; compañía
@endsection

@section('body')
    {{-- nota para mí --}}
    <h2>Qué es</h2>

    <p>Ver <a href="{{ url('/blog/uno') }}">esto</a> y <a href="https://laravel.com" target="_blank">Laravel</a> con <code>composer</code>.</p>

    <figure><img src="/img/a.png" alt="Panel de &quot;stock&quot;"><figcaption>Pie</figcaption></figure>

    @include('partials.demo', ['id' => (1 + 2)])

    <ul>
        <li>a</li>
        <li>b</li>
    </ul>

    <pre><code class="language-php">$x = '&lt;img src="ejemplo"&gt;';</code></pre>

    <div class="callout callout-accent">
        <p>Ojo</p>
    </div>
@endsection
"""

# Todo lo que Blade compila: directivas, ecos, comentarios, y los trucos para colarlos.
PAYLOADS = (
    "{{ system('id') }}", "{!! system('id') !!}", "{{{ system('id') }}}", "@php system('id') @endphp", "@php(system('id'))",
    "está@php(system('id'))", "nº@include('x')", "x {{--a--}}php(system('id'))", "@{{ x }}", "@@php", "<?php system('id'); ?>",
    "<?= `id` ?>", "@endsection @section('x')", "@endverbatim {{ x }}", "<x-alert/>", "{ {x} }", "@\u200bphp",
)


def links(errors=None):
    return drafts.Links(site_data().paths, LaravelSite.safe_path, errors)


def every_block(text):
    return [{"type": "h2", "text": text}, {"type": "p", "text": f"**{text}** y [{text}](/blog/pnpm-vs-npm-ventajas)"},
            {"type": "ul", "items": [text]}, {"type": "code", "language": "php", "code": text}, {"type": "callout", "text": text},
            {"type": "table", "headers": [text, "b"], "rows": [[text, "c"]]}]


def laravel_site(directory="."):
    return LaravelSite(Path(directory), "o/r", "", "main", "git", "Bot", "bot@example.com", php_bin="php")


class BladeTest(unittest.TestCase):
    def test_nothing_from_the_model_reaches_blade(self):
        for payload in PAYLOADS:
            raw = good_draft()
            raw["intro"] += " " + payload
            raw["blocks"] += every_block(payload)
            value = drafts.clean(raw)
            view = laravel.render_view(value, links())
            rest = laravel.TEMPLATE_RE.sub("", view)
            self.assertNotRegex(rest, r"[@{}]", payload)
            self.assertNotIn("<?", view, payload)
            self.assertNotIn("<x-", view, payload)
            self.assertEqual(laravel_site().check(value, site_data()), [], payload)

    def test_metadata_never_carries_code(self):
        # Los metadatos van dentro de @extends: un «<?= … ?>» en el título lo ejecuta PHP aunque esté entre comillas.
        for payload in PAYLOADS:
            for key in ("headline", "seoTitle", "description", "excerpt", "cta", "keywords"):
                text = f"Guía {payload}"
                value = drafts.clean({**good_draft(), key: ["guía", text] if key == "keywords" else text})
                errors = "\n".join(laravel_site().check(value, site_data()))
                self.assertIn("palabras clave no pueden" if key == "keywords" else f"{key} no puede contener", errors, payload)

    def test_the_whole_view_is_checked_again_at_the_end(self):
        for payload, found in (("<?=PHP_VERSION;__halt_compiler();", "código PHP"), ("<x-alert>", "un componente de Blade"),
                               ("</X-slot:a>", "un componente de Blade"), ("{{ x }}", "sintaxis de Blade")):
            value = drafts.clean({**good_draft(), "cta": f"¿Hablamos? {payload}"})
            self.assertIn(f"La vista contiene {found}", "\n".join(laravel_site().check(value, site_data())))

    def test_quotes_in_metadata_do_not_close_the_php_string(self):
        value = drafts.clean({**good_draft(), "cta": "It's \\ ok"})
        self.assertEqual(laravel_site().check(value, site_data()), [])
        self.assertIn(r"'cta' => 'It\'s \\ ok',", laravel.render_view(value, links()))

    def test_what_the_ci_of_the_site_rejects(self):
        for code, reason in (("dd($user);", "dd("), ("print_r ($x);", "print_r("), ('<p style="x">', "atributo style"),
                             ("console.log(1)", "console.log(")):
            raw = good_draft()
            raw["blocks"].append({"type": "code", "language": "php", "code": code})
            self.assertIn(reason, "\n".join(laravel_site().check(drafts.clean(raw), site_data())))

    def test_links(self):
        errors = []
        out = laravel.inline("[a](/servicios/apps-medida/?a=1&b={{x}}#x) [b](https://laravel.com/docs?a=1&b=2) [c](/no-existe)", links(errors))
        self.assertIn("""<a href="{{ url('/servicios/apps-medida') }}?a=1&amp;b=%7B%7Bx%7D%7D#x">a</a>""", out)
        self.assertIn('<a href="https://laravel.com/docs?a=1&amp;b=2" target="_blank" rel="nofollow noopener noreferrer">b</a>', out)
        self.assertTrue(out.endswith(" c"))
        self.assertEqual(errors, ["Enlace interno a una página que no existe: /no-existe"])

    def test_view_structure(self):
        view = laravel.render_view(drafts.clean(good_draft()), links())
        self.assertTrue(view.startswith("@extends('layouts.article', [\n    'headline' => 'Cómo elegir"))
        self.assertIn("'keywords' => ['software a medida', 'gestión'],", view)
        self.assertNotIn("<h1", view)
        table = laravel.render_blocks({"blocks": [{"type": "table", "headers": ["Aspecto", "npm"], "rows": [["Disco", "**mucho**"]]}]}, links())
        self.assertIn('<table class="table-stack">', table)
        self.assertIn('<td data-label="npm"><strong>mucho</strong></td>', table)

    def test_what_is_written_is_read_back(self):
        raw = good_draft()
        raw["blocks"] += every_block("a < b & c @foreach {x}")
        value = drafts.clean(raw)
        article = laravel.read_view(laravel.render_view(value, links()))
        self.assertEqual(article, Article.from_draft(value))


class ReadViewTest(unittest.TestCase):
    def test_markup_and_kept_fragments(self):
        article = laravel.read_view(VIEW)
        self.assertEqual(article.intro, "Hola **mundo** & compañía")
        self.assertEqual(article.body, (
            "## Qué es\n\nVer [esto](/blog/uno) y [Laravel](https://laravel.com) con `composer`.\n\n"
            "[[conservar:1]]\n\n[[conservar:2]]\n\n- a\n- b\n\n```php\n$x = '<img src=\"ejemplo\">';\n```\n\n> Ojo"))
        self.assertEqual([k["hint"] for k in article.kept], ['imagen «Panel de "stock"»', "elemento include"])
        self.assertEqual(article.kept[1]["raw"], "@include('partials.demo', ['id' => (1 + 2)])")

    def test_kept_fragments_go_back_untouched(self):
        kept = laravel.read_view(VIEW).kept
        raw = good_draft()
        raw["blocks"] += [{"type": "keep", "id": "1"}, {"type": "keep", "id": "2"}]
        value = drafts.clean(raw, kept)
        view = laravel.render_view(value, links())
        for fragment in kept:
            self.assertIn(fragment["raw"], view)
        self.assertEqual(laravel_site().check(value, site_data()), [])


class RegistryTest(unittest.TestCase):
    def test_line_escapes_and_orders(self):
        line = laravel.registry_line({"reading": "6 min", "slug": "x", "title": "It's \\", "excerpt": "e", "category": "DevOps",
                                      "date": "2026-10-30", "modified": "", "tags": ["a", "b"], "featured": True, "n": 1.5,
                                      "og": {"w": 1200}})
        self.assertEqual(line, (
            "            ['slug' => 'x', 'title' => 'It\\'s \\\\', 'excerpt' => 'e', 'category' => 'DevOps', 'date' => '2026-10-30', "
            "'reading' => '6 min', 'tags' => ['a', 'b'], 'featured' => true, 'n' => 1.5, 'og' => ['w' => 1200]],"))

    def test_new_entry_goes_first(self):
        posts = laravel.insert_post(BLOG_PHP, "            ['slug' => 'nuevo'],").split("return [\n", 1)[1]
        self.assertTrue(posts.startswith("            ['slug' => 'nuevo'],\n            // El primero"))

    def test_replace_entry_in_one_or_several_lines(self):
        for slug, gone, stays in (("uno", "'Primero'", "'Segundo'"), ("dos", "'Segundo'", "'Primero'")):
            out = laravel.replace_post(BLOG_PHP, slug, f"            ['slug' => '{slug}', 'modified' => 'x'],")
            self.assertIn(f"['slug' => '{slug}', 'modified' => 'x'],\n", out)
            self.assertNotIn(gone, out)
            self.assertIn(stays, out)

    def test_missing_or_repeated_entry_is_an_error(self):
        with self.assertRaises(SiteError):
            laravel.replace_post(BLOG_PHP, "tres", "x")
        with self.assertRaises(SiteError):
            laravel.replace_post(laravel.insert_post(BLOG_PHP, "            ['slug' => 'uno'],"), "uno", "x")
        with self.assertRaises(SiteError):
            laravel.insert_post("<?php class Blog {}", "x")

    def test_with_date(self):
        entry = "['date' => '2026-01-01', 'modified' => '2026-02-02']"
        self.assertEqual(laravel.with_date(entry, "modified", "2026-03-03"), "['date' => '2026-01-01', 'modified' => '2026-03-03']")


@unittest.skipUnless(shutil.which("php"), "hace falta PHP")
class BesidesTextTest(unittest.TestCase):
    """Lo que se perdería al redactar otra vez si se ha cambiado a mano en el PR."""

    ENTRY = "            ['slug' => 'nuevo', 'title' => 'Uno', 'date' => '2026-11-02', 'reading' => '5 min'],"

    def frame(self, entry=(), view=()):
        value = drafts.clean(good_draft())
        files = {laravel.REGISTRY: laravel.insert_post(BLOG_PHP, self.ENTRY.replace(*entry) if entry else self.ENTRY),
                 "resources/views/blog/nuevo.blade.php": laravel.render_view(value, links())}
        if view:
            self.assertIn(view[0], files["resources/views/blog/nuevo.blade.php"])
            files["resources/views/blog/nuevo.blade.php"] = files["resources/views/blog/nuevo.blade.php"].replace(view[0], view[1], 1)
        site = laravel_site()
        site.read_at = lambda ref, path: files[path]
        return site.frame("contenido/nuevo", "nuevo")

    def test_only_the_text_and_the_date_can_change(self):
        same = self.frame()
        for entry, view in ((("2026-11-02", "2026-11-09"), ()), ((), ("La respuesta corta", "Mi respuesta")), ((), ("<h2>", "<h2>Mi "))):
            self.assertEqual(self.frame(entry, view), same, (entry, view))
        for entry, view in ((("'Uno'", "'Dos'"), ()), (("'reading'", "'image' => '/a.png', 'reading'"), ()), ((), ("'cta' => '", "'cta' => 'Oye: ")),
                            ((), ("<h2>", '<img src="/a.png" alt="A">\n    <h2>')), ((), ("<h2>", "{{-- nota --}}\n    <h2>")),
                            ((), ("@section('intro')", "@section('extra')\nx\n@endsection\n\n@section('intro')"))):
            self.assertNotEqual(self.frame(entry, view), same, (entry, view))

    def test_entry_removed_by_hand(self):
        with self.assertRaises(ManualChanges):
            self.frame(("'nuevo'", "'otro'"))


class LaravelSiteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vca-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for path, text in (("app/Support/Blog.php", BLOG_PHP), ("app/Support/Services.php", SERVICES_PHP),
                           ("app/Support/Portfolio.php", PORTFOLIO_PHP), ("resources/views/blog/dos.blade.php", VIEW)):
            (self.tmp / path).parent.mkdir(parents=True, exist_ok=True)
            (self.tmp / path).write_text(text, encoding="utf-8")
        self.site = laravel_site(self.tmp)
        self.value = drafts.clean(good_draft())

    def entry(self, **changes):
        return {"slug": "tres", "title": "It's new", "excerpt": "e", "category": "DevOps", "date": "2026-10-30",
                "reading": "7 min", **changes}

    def test_load_reads_private_registries(self):
        data = self.site.load()
        self.assertEqual([(p["slug"], p["path"]) for p in data.posts], [("uno", "/blog/uno"), ("dos", "/blog/dos")])
        self.assertEqual(data.categories, ["DevOps", "Negocio"])
        self.assertEqual(data.pages["/servicios/web"], "Webs")
        self.assertIn("/portfolio/arraystock", data.paths)
        self.assertEqual(data.slug_at("/blog/dos/"), "dos")

    def test_new_article(self):
        paths = self.site.write_article("tres", self.value, self.entry(), "new", self.site.load())
        self.assertEqual(paths, ["app/Support/Blog.php", "resources/views/blog/tres.blade.php"])
        self.site.lint(paths)
        posts = self.site.load().posts
        self.assertEqual([p["slug"] for p in posts], ["tres", "uno", "dos"])
        self.assertEqual(posts[0]["title"], "It's new")
        self.assertEqual(self.site.read_article("tres").intro, self.value["intro"])

    def test_improving_keeps_the_fields_the_agent_does_not_know(self):
        # La 0.2.0 rehacía la entrada solo con sus campos y se perdían, por ejemplo, la imagen y las etiquetas.
        self.site.write_article("dos", self.value, self.entry(slug="dos", date="2025-12-01", modified="2026-10-30"), "improve",
                                self.site.load())
        post = self.site.load().post("dos")
        self.assertEqual((post["title"], post["modified"], post["date"]), ("It's new", "2026-10-30", "2025-12-01"))
        self.assertEqual((post["image"], post["tags"], post["featured"]), ("/img/dos.png", ["a", "b"], True))
        self.assertNotIn("path", (self.tmp / "app/Support/Blog.php").read_text(encoding="utf-8"))

    def test_improving_keeps_what_the_view_had_besides_the_article(self):
        # El texto del botón final (ctaLabel) o una sección propia de esa web se perdían al mejorar el artículo.
        path = self.tmp / "resources/views/blog/dos.blade.php"
        path.write_text(VIEW.replace("    'headline' => 'Dos',\n", (
            "    // Título, [el H1]\n    'headline' => 'Dos',\n    'ctaLabel' => 'Hablemos, ¿no? ]',\n"
            "    'og' => ['image' => asset('a.png'), 'x' => [1, 2]]\n")) + "\n@push('head')\n    <meta name=\"a\">\n@endpush\n", encoding="utf-8")
        entry = self.entry(slug="dos", modified="2026-10-30")
        for _ in range(2):  # y la segunda mejora no lo duplica
            self.site.write_article("dos", self.value, entry, "improve", self.site.load())
            view = path.read_text(encoding="utf-8")
            self.assertEqual(laravel.view_extras(view), (
                ["'ctaLabel' => 'Hablemos, ¿no? ]'", "'og' => ['image' => asset('a.png'), 'x' => [1, 2]]"],
                "@push('head')\n    <meta name=\"a\">\n@endpush"))
            self.assertEqual((view.count("'headline'"), view.count("ctaLabel"), view.count("@push")), (1, 1, 1))
            self.assertTrue(view.endswith("@endsection\n\n@push('head')\n    <meta name=\"a\">\n@endpush\n"))
        self.site.write_article("tres", self.value, self.entry(), "new", self.site.load())
        self.assertNotIn("ctaLabel", (self.tmp / "resources/views/blog/tres.blade.php").read_text(encoding="utf-8"))

    def test_broken_php_is_detected(self):
        (self.tmp / "app/Support/Blog.php").write_text("<?php class {", encoding="utf-8")
        with self.assertRaises(SiteError):
            self.site.lint(["app/Support/Blog.php"])
        with self.assertRaises(SiteError):
            self.site.load()

    def test_missing_view(self):
        with self.assertRaises(SiteError):
            self.site.read_article("uno")


class TemplateTest(unittest.TestCase):
    def test_only_the_template_itself_is_allowed(self):
        for text in ("{{ url('/blog/x') }}", "@section('body')", "@endsection"):
            self.assertEqual(laravel.TEMPLATE_RE.sub("", text), "")
        for text in ("{{ url('/blog/'.system('id')) }}", "{{ url($x) }}", "@section('scripts')", "{{ url('/Blog') }}"):
            self.assertTrue(re.search(r"[@{}]", laravel.TEMPLATE_RE.sub("", text)), text)


if __name__ == "__main__":
    unittest.main()
