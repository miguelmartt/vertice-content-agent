"""Lo que llega de la IA: limpieza, marcado en línea, enlaces, validación y vista previa."""

import re
import unittest

from tests.helpers import CATEGORIES, good_draft, site_data
from vca import drafts
from vca.sites.base import Site
from vca.sites.laravel import CODE_LANGUAGES

KEPT = [{"id": "1", "raw": "<img src=x>", "hint": "imagen"}]


def draft(**changes):
    return drafts.clean({**good_draft(), **changes})


def with_block(block, kept=()):
    raw = good_draft()
    raw["blocks"].append(block)
    return drafts.clean(raw, kept)


def validate(value, kind="new", slug="software-gestion-medida", min_words=900):
    return drafts.validate(value, kind=kind, slug=slug, existing_slugs=site_data().post_slugs, categories=CATEGORIES,
                           languages=CODE_LANGUAGES, min_words=min_words)


class CleanTest(unittest.TestCase):
    def test_only_known_fields_with_their_type(self):
        out = drafts.clean({"headline": ["no", "texto"], "keywords": "una", "blocks": {"type": "p"}, "path": "../../etc", "slug": "x"})
        self.assertNotIn("path", out)
        self.assertNotIn("slug", out)
        self.assertEqual((out["keywords"], out["blocks"], out["intro"]), ([], [], ""))

    def test_control_characters_are_removed(self):
        # Un NUL en el texto rompía la 0.2.0, que lo usaba para marcar el sitio de cada enlace.
        out = with_block({"type": "p", "text": "uno\x00 0\x00 dos\r\n tres\x1b[31m"})
        self.assertEqual(out["blocks"][-1]["text"], "uno 0 dos tres [31m")
        code = with_block({"type": "code", "language": "bash", "code": "a\x00b\r\n\tc\x1b\n\n"})
        self.assertEqual(code["blocks"][-1]["code"], "ab\n\tc")

    def test_blocks_always_have_every_key(self):
        raw = {"blocks": [{"type": "ul"}, {"type": "table"}, {"type": "code"}, {"type": "p"}, "suelto", {"type": "keep"}]}
        self.assertEqual(drafts.clean(raw)["blocks"], [
            {"type": "ul", "items": []}, {"type": "table", "headers": [], "rows": []}, {"type": "code", "language": "", "code": ""},
            {"type": "p", "text": ""}, {"type": "desconocido"}, {"type": "keep", "id": ""}])

    def test_kept_fragments_never_come_from_the_model(self):
        self.assertEqual(drafts.clean({"kept": [{"id": "1", "raw": "@php system('id') @endphp"}]})["kept"], [])
        self.assertEqual(drafts.clean({}, KEPT)["kept"], KEPT)

    def test_bars_in_a_table(self):
        block = {"type": "table", "headers": ["a \\| b", "`c \\| d`"], "rows": [["e | f", "`g | h` \\\\| i"]]}
        value = with_block(block)
        self.assertEqual((value["blocks"][-1]["headers"], value["blocks"][-1]["rows"]), (["a | b", "`c \\| d`"], [["e | f", "`g | h` | i"]]))
        self.assertEqual(drafts.to_markup(value).split("\n\n")[-1], "| a \\| b | `c \\| d` |\n| --- | --- |\n| e \\| f | `g | h` \\| i |")
        self.assertEqual(drafts.clean(value), {**value, "kept": []})

    def test_language_aliases(self):
        for given, expected in (("Shell", "bash"), ("yml", "yaml"), ("HTML", "markup"), ("rust", "rust")):
            self.assertEqual(with_block({"type": "code", "language": given, "code": "x"})["blocks"][-1]["language"], expected)

    def test_cleaning_twice_changes_nothing(self):
        once = with_block({"type": "code", "language": "js", "code": "a"})
        self.assertEqual(drafts.clean(once), once)


class InlineTest(unittest.TestCase):
    def test_nesting(self):
        text = "Usa **`pnpm` y [esta guía](/blog/x)** o [el **servicio** `web`](/servicios/web)."
        nodes = drafts.parse_inline(text)
        self.assertEqual([n.kind for n in nodes], ["text", "bold", "text", "link", "text"])
        self.assertEqual([c.kind for c in nodes[1].children], ["code", "text", "link"])
        self.assertEqual(drafts.plain(text), "Usa pnpm y esta guía o el servicio web.")

    def test_urls_with_parentheses(self):
        link = drafts.parse_inline("[x](https://es.wikipedia.org/wiki/Laravel_(framework))")[0]
        self.assertEqual(link.url, "https://es.wikipedia.org/wiki/Laravel_(framework)")

    def test_loose_marks_are_text(self):
        for text in ("2 ** 3 = 8", "una ` suelta", "[sin enlace]", "[x] (y)", "****"):
            self.assertEqual(drafts.plain(text), text)
        self.assertEqual(drafts.plain("`**no**`"), "**no**")


class LinksTest(unittest.TestCase):
    def setUp(self):
        self.links = drafts.Links({"/blog/x": "/blog/x/", "/": "/", "/blog/x')}}{{system('id')": "/"}, Site.safe_path)

    def test_internal_links_use_the_address_the_site_serves(self):
        for url, tail in (("/blog/x", ""), ("/blog/x/", ""), ("/blog/x#seccion", "#seccion"), ("/blog/x/?a=1&b=ñ#c", "?a=1&b=%C3%B1#c"),
                          ('/blog/x#"><b>{{x}}`@', "#%22%3E%3Cb%3E%7B%7Bx%7D%7D%60%40")):
            self.assertEqual(self.links.resolve(url), drafts.Link("/blog/x/", True, tail))

    def test_rejected(self):
        for url in ("/blog/no-existe", "/blog/x')}}{{system('id')", "http://laravel.com", "javascript:alert(1)", "//evil.example",
                    "https://a.com/\"onclick=x", "https://sin-dominio", "data:text/html,x", "mailto:a@b.es"):
            self.assertIsNone(self.links.resolve(url), url)
        self.assertEqual(len(self.links.errors), 9)

    def test_external_links_need_https(self):
        self.assertEqual(self.links.resolve("https://laravel.com/docs"), drafts.Link("https://laravel.com/docs", False))

    def test_external_domains_are_listed_even_if_not_linked(self):
        value = with_block({"type": "p", "text": "Ver [docs](https://Laravel.com/docs), https://example.org/a?b y www.otra.es."})
        self.assertEqual(drafts.external_links(value), ["example.org", "laravel.com", "www.otra.es"])


class ValidateTest(unittest.TestCase):
    def assertRejected(self, value, reason, **kwargs):
        self.assertIn(reason, "\n".join(validate(value, **kwargs)))

    def test_good_draft_passes(self):
        self.assertEqual(validate(draft()), [])

    def test_missing_fields(self):
        self.assertEqual(validate(draft(cta="", intro=" ")), ["Falta el campo cta", "Falta el campo intro"])

    def test_length_limits(self):
        self.assertRejected(draft(description="Corta"), "description tiene 5")
        self.assertRejected(draft(seoTitle="x" * 61), "seoTitle tiene 61")
        self.assertRejected(draft(headline="x" * 91), "headline tiene 91")
        self.assertRejected(draft(excerpt="Corto"), "excerpt tiene 5")
        self.assertRejected(draft(keywords=["k"] * 13), "12 palabras clave")
        self.assertRejected(draft(keywords=["k" * 61]), "60 caracteres")

    def test_thin_content_and_few_sections(self):
        thin = drafts.clean(good_draft(words_per_paragraph=10, sections=2))
        self.assertRejected(thin, "palabras; mínimo 900")
        self.assertRejected(thin, "al menos 4 secciones")

    def test_category_and_slug(self):
        self.assertRejected(draft(category="Recetas"), "Categoría no admitida")
        self.assertRejected(draft(), "Ya existe", slug="pnpm-vs-npm-ventajas")
        self.assertRejected(draft(), "No existe", kind="improve", slug="nuevo")
        self.assertRejected(draft(), "Slug no válido", slug="../etc")
        self.assertEqual(validate(draft(), kind="improve", slug="pnpm-vs-npm-ventajas"), [])

    def test_broken_blocks(self):
        for block, reason in (
            ({"type": "html", "text": "x"}, "Tipos de bloque no admitidos: html"),
            ({"type": "h3", "text": ""}, "bloque h3 vacío"),
            ({"type": "ol", "items": [""]}, "Lista vacía"),
            ({"type": "code", "language": "bash", "code": ""}, "código vacío"),
            ({"type": "code", "language": "cobol", "code": "x"}, "Lenguaje de código no admitido: cobol"),
            ({"type": "table", "headers": ["a"], "rows": []}, "sin filas"),
            ({"type": "table", "headers": ["a", "b"], "rows": [["1"]]}, "no tiene tantas celdas"),
        ):
            self.assertRejected(with_block(block), reason)

    def test_kept_fragments_must_appear_exactly_once(self):
        self.assertRejected(drafts.clean(good_draft(), KEPT), "debe aparecer una vez y aparece 0")
        self.assertRejected(with_block({"type": "keep", "id": "7"}), "ningún fragmento conservado con el id 7")
        self.assertEqual(validate(with_block({"type": "keep", "id": "1"}, KEPT)), [])

    def test_reading_time(self):
        self.assertEqual(drafts.finalize(draft())["reading"], "5 min")


class PreviewTest(unittest.TestCase):
    def test_everything_is_escaped_and_links_are_absolute(self):
        raw = good_draft()
        raw["headline"] = "<script>alert(1)</script>"
        raw["blocks"] += [
            {"type": "code", "language": "markup", "code": "<script>x</script>"}, {"type": "callout", "text": "<b>ojo</b>"},
            {"type": "table", "headers": ["<i>"], "rows": [["<i>"]]}, {"type": "ol", "items": ["<i>"]}, {"type": "keep", "id": "1"}]
        value = drafts.clean(raw, [{"id": "1", "raw": "<iframe>", "hint": "elemento <iframe>"}])
        links = drafts.Links({p.rstrip("/") or "/": p for p in site_data().pages}, Site.safe_path)
        html = drafts.render_preview(value, links, origin="https://verticedev.es")
        self.assertIn('href="https://verticedev.es/servicios/apps-medida"', html)
        self.assertIsNone(re.search(r"<(script|b>ojo|i>|iframe)", html))


if __name__ == "__main__":
    unittest.main()
