"""De HTML a texto, y qué se saca en claro de dos versiones de un artículo."""

import unittest

from tests.helpers import good_draft, improved_draft
from vca import article, util
from vca.article import Article
from vca.markup import html_to_markup, page_text


class MarkupTest(unittest.TestCase):
    def test_everything_a_draft_can_have(self):
        source = """
        <h2>Qué <em>cambia</em></h2>
        <p>Usa <strong>pnpm</strong> con <code>pnpm add</code> o mira
           <a href="/servicios">mis servicios</a>.</p>
        <ul><li>Uno</li><li>Dos <a href="https://a.es/?a=1&amp;b=2">fuente</a></li></ul>
        <ol><li>Primero</li><li>Segundo</li></ol>
        <pre><code class="language-bash">pnpm add &lt;paquete&gt;
  --save</code></pre>
        <div class="callout"><p>Ojo con esto</p></div>
        <blockquote><p>Una cita</p></blockquote>
        <div class="table-wrap"><table><thead><tr><th>Qué</th><th>Cuánto</th></tr></thead>
        <tbody><tr><td>npm</td><td></td></tr></tbody></table></div>
        <h3>Final</h3>
        """
        self.assertEqual(html_to_markup(source), "\n\n".join([
            "## Qué cambia",
            "Usa **pnpm** con `pnpm add` o mira [mis servicios](/servicios).",
            "- Uno\n- Dos [fuente](https://a.es/?a=1&b=2)",
            "1. Primero\n1. Segundo",
            "```bash\npnpm add <paquete>\n  --save\n```",
            "> Ojo con esto",
            "> Una cita",
            "| Qué | Cuánto |\n| --- | --- |\n| npm |  |",
            "### Final",
        ]))

    def test_page_text_skips_what_is_not_read(self):
        source = "<style>a{}</style><script>var x = '<p>no</p>'</script><p>S&iacute;,&nbsp;<b>esto</b></p>"
        self.assertEqual(util.collapse(page_text(source)), "Sí, esto")
        self.assertEqual(page_text("<pre>id < 5 && a <=> b</pre><!-- no --> fin"), "id < 5 && a <=> b fin")


class ArticleTest(unittest.TestCase):
    def test_changes_in_words(self):
        before = Article("Entradilla.", "## Uno\n\nTexto con [un enlace](/servicios).\n\n## Dos\n\nMás.")
        after = Article("Entradilla.", "## Uno\n\nTexto.\n\n```bash\n## esto es un comentario\n```\n\n## Tres\n\nMás texto.")
        self.assertEqual(article.changes(before, after), [
            "Palabras: 8 → 6", "Secciones nuevas: Tres", "Secciones que desaparecen: Dos", "Enlaces que se pierden: /servicios"])

    def test_probes_are_only_in_the_new_version(self):
        same = "Esta frase es larga de sobra y ya estaba en la versión publicada."
        new = "Esta otra frase también es larga y solo está en la versión nueva."
        probe = article.probes(Article(same, "Corta."), Article(same, f"{new}\n\nCorta."))
        self.assertEqual(probe, [util.comparable(new)])
        self.assertTrue(article.is_live(f"<p>{new.replace('también', '<em>también</em>')}</p>", probe, "Título"))
        self.assertFalse(article.is_live(f"<h1>Título</h1><p>{same}</p>", probe, "Título"))

    def test_half_of_the_probes_is_enough(self):
        probe = ["una frase", "otra frase", "la tercera", "la cuarta"]
        self.assertTrue(article.is_live("<p>Una frase. Otra frase.</p>", probe, ""))
        self.assertFalse(article.is_live("<p>Una frase.</p>", probe, ""))

    def test_without_probes_the_headline_decides(self):
        self.assertTrue(article.is_live("<h1>npm&nbsp;o <span>pnpm</span></h1>", [], "npm o pnpm"))
        self.assertFalse(article.is_live("<h1>Otra cosa</h1>", [], "npm o pnpm"))

    def test_a_new_draft_always_leaves_probes(self):
        for draft in (good_draft(), improved_draft()):
            self.assertTrue(article.probes(Article(), Article.from_draft(draft)))


class FormatTest(unittest.TestCase):
    def test_spanish_numbers_and_plurals(self):
        self.assertEqual((util.fmt_num(1234567), util.fmt_num(7.25, 1), util.fmt_num(1234.5, 2)), ("1.234.567", "7,2", "1.234,50"))
        self.assertEqual((util.plural(1, "clic", "clics"), util.plural(0, "clic", "clics")), ("1 clic", "0 clics"))
        self.assertEqual((util.days_ago(0), util.days_ago(1), util.days_ago(9)), ("hoy", "hace 1 día", "hace 9 días"))
        self.assertEqual([util.fmt_delay(s) for s in (10, 900, 7200, 172800)], ["1 min", "15 min", "2 h", "2 días"])

    def test_long_messages_are_split_without_losing_anything(self):
        text = "\n".join(f"línea {n} " + "x" * 90 for n in range(120)) + "\n" + "y" * 9000
        parts = util.split_message(text)
        self.assertTrue(all(len(p) <= 3900 for p in parts))
        self.assertEqual("".join(parts).replace("\n", ""), text.replace("\n", ""))

    def test_slugs(self):
        self.assertEqual(util.slugify("¿Cuánto cuesta una app? Precios (2027)"), "cuanto-cuesta-una-app-precios-2027")
        self.assertRegex(util.slugify("a" * 80 + " b"), util.SLUG_RE)


if __name__ == "__main__":
    unittest.main()
