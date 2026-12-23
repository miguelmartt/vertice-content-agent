"""Web en Markdown (Astro, Hugo, Jekyll…): front matter, formato y lo que nunca puede ejecutar el generador."""

import re
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.helpers import good_draft
from vca import drafts
from vca.article import Article
from vca.config import Config, ConfigError
from vca.sites import SiteError, build_site, frontmatter, markdown, sitemap
from vca.sites.markdown import PRESETS, MarkdownSite

PATHS = {"/": "/", "/blog/uno": "/blog/uno/", "/servicios/web": "/servicios/web/"}

# HTML, MDX, shortcodes de Hugo, Liquid, y Markdown que cambiaría el sentido de una línea.
PAYLOADS = (
    "<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "{alert(1)}", "{{< readfile file=\"/etc/passwd\" >}}",
    "{{% include x %}}", "{% include x %}", "{{ site.github.token }}", "${process.env.TOKEN}", "import x from './x'", "export const x = 1",
    "<!-- x -->", "&lt;script&gt;", "# título", "- lista", "1. lista", "> cita", "---", "===", "+++", "***", "~~~", ":::note", "| a | b |",
    "[x]: https://evil.example", "![x](https://evil.example/x.png)", "<https://evil.example>", "\\<script>", "`` ` <b> ``", "__x__", "a | b",
)


def links(errors=None):
    return drafts.Links(PATHS, MarkdownSite.safe_path, errors)


def every_block(text):
    return [{"type": "h2", "text": text}, {"type": "h3", "text": f"{text} #"}, {"type": "p", "text": text},
            {"type": "p", "text": f"**{text}** [{text}](/blog/uno/)"}, {"type": "ul", "items": [text]}, {"type": "ol", "items": [text, text]},
            {"type": "callout", "text": text}, {"type": "table", "headers": [text, "b"], "rows": [[text, "c"]]}]


class FrontMatterTest(unittest.TestCase):
    YAML = ('---\ntitle: "Uno: \\"dos\\""\n# comentario\ndate: 2026-01-02 # el día\ntags: [a, "b, c", \'d\']\ncategories:\n  - Uno\n  - Dos\n'
            "draft: false\nnested:\n  a: 1\nsummary: >\n  en dos\n  líneas\nempty:\nlong: una\n  línea seguida\n---\n\nCuerpo\n")
    TOML = ('+++\ntitle = "Uno"\ndate = 2026-01-02T10:00:00Z\ntags = ["a", "b"]\ncategories = [\n  "Uno",\n  "Dos",\n]\ndraft = true\n'
            "[params]\ntitle = 'otro'\n+++\nCuerpo\n")

    def test_reads_yaml(self):
        m = frontmatter.parse(self.YAML)
        self.assertEqual([m.get(k) for k in ("title", "date", "tags", "categories", "draft", "summary", "empty", "long", "nada")],
                         ['Uno: "dos"', "2026-01-02", ["a", "b, c", "d"], ["Uno", "Dos"], False, "en dos líneas", None, "una línea seguida", None])
        self.assertEqual(m.body, "Cuerpo")

    def test_reads_toml(self):
        m = frontmatter.parse(self.TOML)
        self.assertEqual([m.get(k) for k in ("title", "date", "tags", "categories", "draft")],
                         ["Uno", "2026-01-02T10:00:00Z", ["a", "b"], ["Uno", "Dos"], True])

    def test_changing_a_key_leaves_the_rest_as_it_was(self):
        for source, line, new in ((self.YAML, 'title: "Uno: \\"dos\\""', 'title: "Dos"'), (self.TOML, 'title = "Uno"', 'title = "Dos"')):
            m = frontmatter.parse(source)
            m.set("title", "Dos")
            self.assertEqual(m.dump().replace("\n\nCuerpo", "\nCuerpo"), source.replace(line, new, 1).replace("\n\nCuerpo", "\nCuerpo"))

    def test_new_keys_go_before_the_first_toml_table(self):
        m = frontmatter.parse(self.TOML)
        m.set("lastmod", "2026-03-03", literal=True)
        self.assertIn("draft = true\nlastmod = 2026-03-03\n[params]", m.dump())

    def test_values_cannot_break_out(self):
        for value in ('a"\n---\nb: 1', "a\u2028b", "a: b # c", "[x]", "'", "\\"):
            m = frontmatter.FrontMatter()
            m.set("title", value)
            text = m.dump()
            self.assertEqual(frontmatter.parse(text).get("title"), value)
            self.assertEqual(text.count("\n"), 5, value)

    def test_files_without_front_matter(self):
        for text in ("", "Hola", "---\ntitle: x\n", "# Título\n---\n"):
            self.assertIsNone(frontmatter.parse(text))


class RenderTest(unittest.TestCase):
    def test_nothing_from_the_model_is_interpreted(self):
        data = _data()
        for site, payload in ((markdown_site(".", name), payload) for name in ("markdown", "jekyll") for payload in PAYLOADS):
            value = drafts.clean({**good_draft(), "intro": payload, "blocks": every_block(payload)})
            body = markdown.render_body(value, links(), site.preset.jekyll)
            prose = markdown.strip_code(body)
            self.assertNotRegex(prose, r"[<{}]", payload)
            self.assertNotRegex(prose, r"(?m)^(?:import|export|:::|===|\+\+\+|---)", payload)
            self.assertNotRegex(prose, r"!\[|(?<!\\)\]: ", payload)
            self.assertEqual(site.check({**value, "headline": "Título"}, data), [], payload)

    def test_what_is_written_is_read_back(self):
        for jekyll, payload in ((jekyll, payload) for jekyll in (False, True) for payload in ("a < b & c {x} * _y_ | z", *PAYLOADS)):
            value = drafts.clean({**good_draft(), "blocks": every_block(payload)})
            written = markdown.render_body(value, links(), jekyll)
            for mdx in (False, True):  # lo que escribe el agente siempre se puede volver a mejorar
                self.assertEqual(markdown.read_body(written, mdx)[0].unsupported, [], payload)
            article = markdown.read_body(written)[0]
            text, expected = re.sub(r"(?m)^\d+\. ", "1. ", article.text), Article.from_draft(value).text
            if payload == "***":  # asteriscos sueltos pegados a una negrita: cambia dónde caen los espacios
                text, expected = (re.sub(r"[* ]", "", t) for t in (text, expected))
            if "``" in payload:  # dos trozos de código pegados se escriben como uno
                text, expected = (t.replace("`", "") for t in (text, expected))
            text = re.sub(r"\[(https://[^\]]+)\]\(\1\)", r"\1", text)  # una dirección con algo pegado detrás se escribe como enlace
            self.assertEqual(text, expected, payload)

    def test_blocks(self):
        out = markdown.render_body({"intro": "Hola", "kept": [{"id": "1", "raw": "![x](y.png)", "hint": ""}], "blocks": [
            {"type": "ol", "items": ["uno", "dos"]},
            {"type": "code", "language": "markup", "code": "```\n{{ x }}\n```"},
            {"type": "table", "headers": ["a", "b"], "rows": [["`x|y`", "[z](/blog/uno#p)"]]},
            {"type": "keep", "id": "1"}, {"type": "callout", "text": "Ojo"},
        ]}, links())
        self.assertEqual(out, (
            "Hola\n\n1. uno\n2. dos\n\n````html\n```\n{{ x }}\n```\n````\n\n| a | b |\n| --- | --- |\n| `x\\|y` | [z](/blog/uno/#p) |\n\n"
            "![x](y.png)\n\n> Ojo\n"))

    def test_plain_text_code_is_not_called_text(self):
        # El resaltador oficial de Eleventy pone en la página, tal cual, lo que lleve un bloque «text».
        out = markdown.render_body({"intro": "Hola", "blocks": [{"type": "code", "language": "text", "code": "Copia del <día>"}]}, links())
        self.assertEqual(out, "Hola\n\n```plaintext\nCopia del <día>\n```\n")
        self.assertEqual(markdown.read_body(out)[0].kept, [])  # y se puede volver a mejorar

    def test_tables_in_jekyll(self):
        # kramdown enseña la barra que protege una tubería dentro del código y se salta las filas que solo llevan guiones.
        block = {"type": "table", "headers": ["Qué", "Orden"], "rows": [["**Procesos**", "`ps aux | grep nginx`"], ["-", "--"], ["=", ":"], ["", "a-b"]]}
        rows = [markdown.render_body({"intro": "Hola", "blocks": [block]}, links(), jekyll).split("\n")[4:-1] for jekyll in (False, True)]
        self.assertEqual(rows[0], ["| **Procesos** | `ps aux \\| grep nginx` |", "| - | -- |", "| = | : |", "|  | a-b |"])
        self.assertEqual(rows[1], ["| **Procesos** | ps aux &#124; grep nginx |", "| &#45; | &#45;&#45; |", "| &#61; | &#58; |", "|  | a-b |"])
        # Como texto, la tipografía cambiaría «--» por una raya y las comillas por otras: copiado, no funcionaría.
        self.assertEqual(markdown.inline("`ls --all | grep 'a.b'`", links(), cell=True, jekyll=True),
                         "ls &#45;&#45;all &#124; grep &#39;a&#46;b&#39;")

    def test_code_never_leaves_the_cell_of_a_table(self):
        # Con un acento grave de más, la barra partía el código en dos celdas y el HTML de dentro quedaba vivo.
        image = "<img src=x onerror=alert(1)>"
        for cell, expected in ((f"[x](/blog/uno#`b) `c|{image}>`", f"[x](/blog/uno/#%60b) `c\\|{image}>`"),
                               (f"`a\\|{image}`", "a\\\\&#124;&lt;img src=x onerror=alert(1)&gt;"),  # cada generador lo leería de una forma
                               ("`grep 'a|b'` | `c`", "`grep 'a\\|b'` &#124; `c`")):
            value = drafts.clean({**good_draft(), "blocks": [{"type": "table", "headers": [cell, "b"], "rows": [[cell, "c"]]}]})
            body = markdown.render_body(value, links())
            self.assertEqual(body.split("\n")[-2], f"| {expected} | c |")
            self.assertNotRegex(markdown.strip_code(body), "[<{}`]")
        self.assertIn("<img", markdown.strip_code(f"| [x](/#`b) `c|{image}>` | c |"))  # así salía

    def test_backticks_next_to_code(self):
        for text, expected in (("\\``<i>``", "\\\\&#96;`<i>`&#96;"), ("```<i>`` y `x`", "&#96;&#96;`<i> y `x&#96;"), ("un ` suelto", "un &#96; suelto"),
                               ("`a``b`", "`ab`"), ("**`a`**`b`", "**`a`**`b`")):
            self.assertEqual(markdown.inline(text, links()), expected)

    def test_bare_addresses_lead_where_they_say(self):
        for text, expected in (
            ("Mira https://e.com/mi_guia_v2.", "Mira [https://e.com/mi\\_guia\\_v2](https://e.com/mi_guia_v2)."),
            ("(https://e.com/a_(b)) y https://e.com/a_b), fin", "([https://e.com/a\\_(b)](https://e.com/a_%28b%29)) y [https://e.com/a\\_b](https://e.com/a_b)), fin"),
            ("https://e.com/?a=1&b=2", "[https://e.com/?a=1&amp;b=2](https://e.com/?a=1&b=2)"),
            ("¡Ojo!https://e.com/a_b", "¡Ojo&#33;[https://e.com/a\\_b](https://e.com/a_b)"),
            ("https://e.com/guia sin nada que proteger", "https://e.com/guia sin nada que proteger"),
            ("http://localhost:8000/a_b y www.e.com/a_b", "http&#58;//localhost:8000/a\\_b y www&#46;e.com/a\\_b"),
            ("[https://e.com/a_b](https://e.com/a_b)", "[https://e.com/a\\_b](https://e.com/a_b)"),
            ("**https://e.com/a_b**", "**[https://e.com/a\\_b](https://e.com/a_b)**"),
            ("Ver (https://e.com/a), https://e.com/b: y https://e.com/c.", "Ver (https://e.com/a), https://e.com/b: y https://e.com/c."),
            ("«https://e.com/a» y https://e.com/a_", "«[https://e.com/a](https://e.com/a)» y [https://e.com/a](https://e.com/a)\\_"),
            ("**https://e.com/a**https://e.com/b`x`", "**[https://e.com/a](https://e.com/a)**[https://e.com/b](https://e.com/b)`x`"),
        ):
            self.assertEqual(markdown.inline(text, links()), expected)

    def test_bold_next_to_spaces_does_not_join_words(self):
        self.assertEqual(markdown.inline("hola** mundo **cruel y ** **", links()), "hola **mundo** cruel y  ")

    def test_links_never_change_the_syntax(self):
        self.assertEqual(markdown.inline("¡Mira![aquí](https://a.example/x.png)", links()), "¡Mira&#33;[aquí](https://a.example/x.png)")
        out = markdown.inline("[a](https://es.wikipedia.org/wiki/Laravel_(framework)?a=1&b={x}) [b](javascript:alert(1))", links())
        self.assertEqual(out, "[a](https://es.wikipedia.org/wiki/Laravel_%28framework%29?a=1&b=%7Bx%7D) b")
        self.assertEqual(markdown.inline("[a](/servicios/web?a=1&b={{x}}#p(1))", links()), "[a](/servicios/web/?a=1&b=%7B%7Bx%7D%7D#p%281%29)")

    def test_the_parameters_of_a_link_reach_the_page(self):
        # Hugo no deshace la entidad de una dirección: con &amp; el enlace perdía todos los parámetros menos el primero.
        url = "https://www.boe.es/buscar/act.php?id=BOE-A-2018-16673&p=20230509&tn=1#a13"
        self.assertEqual(markdown.inline(f"[el BOE]({url})", links()), f"[el BOE]({url})")
        self.assertEqual(markdown.safe_url("https://e.com/?a=1&copy=2&lt;3&#35;4"), "https://e.com/?a=1&copy=2&amp;lt;3&amp;#35;4")

    def test_templates_inside_code_depend_on_the_generator(self):
        for name, code, valid in (("jekyll", "{{ x }}", False), ("jekyll", "{% raw %}", False), ("astro", "{{ x }}", True),
                                  ("hugo", "{{ .Title }}", True), ("hugo", '{{< x >}}', False), ("markdown", "`{{ x }}`", False),
                                  ("markdown", "echo ${#copias[@]}", False), ("jekyll", "echo ${#copias[@]}", True)):
            raw = good_draft()
            raw["blocks"].append({"type": "code", "language": "text", "code": code})
            errors = markdown_site(".", name).check(drafts.clean(raw), _data())
            self.assertEqual(errors == [], valid, (name, code, errors))

    def test_metadata_with_html_is_rejected(self):
        value = drafts.clean({**good_draft(), "headline": "<script>", "keywords": ['a"b']})
        errors = "\n".join(markdown_site(".").check(value, _data()))
        self.assertIn("headline no puede contener", errors)
        self.assertIn("palabras clave", errors)


class ReadBodyTest(unittest.TestCase):
    BODY = ("import Demo from '../Demo.astro'\nimport { x } from 'y'\n\n# Título\n\nEntrada con [enlace][uno] y *cursiva*:\n![logo][logo]\n\n"
            "<!-- nota -->\n\n<Demo client:load />\n\n```js\nimport no from 'tocar'\n![tampoco](x)\n```\n\n"
            "{{< youtube abc >}}\n\n<details>\n<summary>Más</summary>\n\ntexto\n\n</details>\n\n[uno]: https://uno.example \"Uno\"\n[logo]: /logo.png\n")

    def test_markdown_becomes_markup_and_the_rest_is_kept(self):
        article, modules, title = markdown.read_body(self.BODY, mdx=True)
        self.assertEqual(title, "# Título")
        self.assertEqual(modules, "import Demo from '../Demo.astro'\nimport { x } from 'y'")
        self.assertEqual([k["hint"] for k in article.kept],
                         ["imagen «logo»", "elemento Demo", "elemento youtube", "elemento details"])
        self.assertIn("[enlace](https://uno.example)", article.body)
        self.assertIn("```js\nimport no from 'tocar'\n![tampoco](x)\n```", article.body)
        self.assertEqual(article.unsupported, [])
        for gone in ("# Título", "nota", "[uno]:", "<Demo", "*cursiva*"):
            self.assertNotIn(gone, article.body)

    def test_a_block_is_kept_whole(self):
        for raw in ("{% highlight ruby %}\nputs *1*\n{% endhighlight %}", "{% if a %}\n{% if b %}\nx\n{% endif %}\n\ny\n{% endif %}",
                    "{{< note >}}\n**Ojo**\n\n{{< note >}}\ndentro\n{{< /note >}}\n{{< /note >}}", "{{% aviso %}}\ntexto\n{{% /aviso %}}",
                    "<div>\n\n<div>\n\ntexto\n\n</div>\n\n</div>", "<details>\n\n```html\n</details>\n```\n\n</details>",
                    "<Image\n  src={foto}\n  alt=\"y\"\n/>", "<!--more-->", "![a](a.png) [![b](b_(1).png)](/b)", "<hr>",
                    "<pre>\n    a\n\n    b\n</pre>"):
            article = markdown.read_body(f"Antes\n\n{raw}\n\nDespués")[0]
            self.assertEqual(([k["raw"] for k in article.kept], article.body, article.unsupported),
                             ([raw], "Antes\n\n[[conservar:1]]\n\nDespués", []), raw)

    def test_blocks_that_only_make_sense_as_they_are(self):
        for raw, hint in (("```js title=\"app.js\" {1,3}\nlet a = 1;\n```", "código js que empieza por «let a = 1;»"),
                          ("```mermaid\ngraph TD\n\n  A --> B\n```", "código mermaid que empieza por «graph TD»"),
                          ("~~~ {.python}\nx\n~~~", "código que empieza por «x»"),
                          ("> [!NOTE]\n> Esto **importa**.\n>\n> Mucho.", "aviso «Esto **importa**. Mucho.»"),
                          (":::tip[Consejo]\nHaz copias.\n\n- Cada día\n:::", "aviso «tip[Consejo] Haz copias. - Cada día»"),
                          ("::youtube{#x1}", "elemento youtube"), ("$$\nx_{1} * y_{2}\n$$", "fórmula"),
                          ("!!! note \"Ojo\"\n    Haz copias.\n\n    Cada día.", "aviso «note \"Ojo\" Haz copias. Cada día.»")):
            article = markdown.read_body(f"Antes\n\n{raw}\n\nDespués")[0]
            self.assertEqual((article.kept, article.body, article.unsupported),
                             ([{"id": "1", "raw": raw, "hint": hint}], "Antes\n\n[[conservar:1]]\n\nDespués", []))
        for plain in ("```js\nx\n```", "```Bash\nx\n```", "~~~python\nx\n~~~", "```\n:::tip\n:::\n```", "````text\n```js {1}\n```\n````", "> Una cita"):
            self.assertEqual((markdown.read_body(plain)[0].kept, markdown.read_body(plain)[0].body), ([], plain))

    def test_headings(self):
        for text, expected in (
            ("Título\n===\n\nTexto\n\nOtro título\n---\n\nx", "Texto\n\n## Otro título\n\nx"),
            ("Un título\nen dos líneas\n---", "## Un título en dos líneas"), ("*Énfasis*\n---", "## Énfasis"),
            ("#### Cuatro\n\n###### Seis ######\n\n## C# y F# ##", "### Cuatro\n\n### Seis\n\n## C# y F#"),
            ("uno\n\n---\n\ndos\n***\ntres\n\n* * *\n\n_____", "uno\n\ndos\n\ntres"), ("Texto:\n- a\n- b\n---\nc", "Texto:\n- a\n- b\n\nc"),
            ("> cita\n---\n\n| a |\n|---|\n| b |", "> cita\n\n| a |\n|---|\n| b |"), ("```\na\n---\n#### b\n***\n```", "```\na\n---\n#### b\n***\n```"),
        ):
            self.assertEqual(markdown.read_body(text)[0].body, expected)

    def test_emphasis_is_dropped_but_never_its_words(self):
        for text, expected in (
            ("*uno* _dos_ y *Nota: es **importante***", "uno dos y Nota: es **importante**"), ("***uno*** y ***uno** dos*", "**uno** y **uno** dos"),
            ("los *framework*s y _snake_case_x_", "los frameworks y snake_case_x"), ("*una frase\nen dos líneas*", "una frase\nen dos líneas"),
            ("2 * 3 * 4, a_b_c, \\*no\\* y `*x*`", "2 * 3 * 4, a_b_c, *no* y `*x*`"), ("* uno\n* *dos*", "* uno\n* dos"), ("__uno__\\\ndos", "**uno**\ndos"),
        ):
            self.assertEqual(markdown.read_body(text)[0].body, expected)

    def test_tables(self):
        article = markdown.read_body("| a \\| b | c |\n|---|:-:|\n| `d \\| e` | f &#124; g &amp; h |\n\nUno \\| dos\n\na | b\n--- | ---\n`c \\| d` | e \\| f\n")[0]
        self.assertEqual((article.body, article.unsupported), (
            "| a \\| b | c |\n|---|:-:|\n| `d | e` | f \\| g & h |\n\nUno | dos\n\na | b\n--- | ---\n`c | d` | e \\| f", []))

    def test_formatting_html_becomes_markup(self):
        article = markdown.read_body("Pulsa <kbd>Ctrl</kbd> en <a class=\"x\" href=\"https://a.es/?a=1&amp;b=2\">la <b>web</b></a>,<br>"
                                     "<https://b.es> y [c](/c_d_ \"Título\"). __Fin__ de _x_ y a_b_c.<a id=\"z\"></a>")[0]
        self.assertEqual((article.body, article.unsupported), (
            "Pulsa `Ctrl` en [la **web**](https://a.es/?a=1&b=2), [https://b.es](https://b.es) y [c](/c_d_). **Fin** de x y a_b_c.", []))

    def test_what_a_rewrite_would_break_is_reported(self):
        for text, found in (("m<sup>2</sup>", ["<sup>", "</sup>"]), ("una ![x](y) dentro", ["![x](y)"]), ("| ![x](y) | b |", ["![x](y)"]),
                            ("[a]({{< ref \"b.md\" >}})", ['{{< ref "b.md" >}}']), ("[a]({% post_url b %}) ya", ["{% post_url b %}"]),
                            ("nota[^1]\n\n[^1]: pie", ["[^1]"]), ("## T {#ancla}", ["{#ancla}"]), ("~~no~~", ["~~no~~"]),
                            ("Hola {{ site.title }}", ["{{ site.title }}"]), ("<div>\nsin cerrar", ["<div>"]),
                            ("- [ ] uno\n- [x] dos", ["- [ ] uno", "- [x] dos"]), ("H~2~O", ["~2~"]), ("ver [[Otra página]]", ["[[Otra página]]"]),
                            ("Término\n: Su definición", [": Su definición"]), ("Pulsa :kbd[Ctrl]{.x}", [":kbd[Ctrl]", "{.x}"]),
                            ("La suma $\\sum_{i=1}^{n} x_i$ crece", ["$\\sum_{i=1}^{n} x_i$"]), ("Si $$a_1$$ sube", ["$$a_1$$"]),
                            ("- uno\n\n  :::tip\n  dos\n  :::", [":::tip", ":::"]), ("- uno\n  > [!NOTE]\n  > dos", ["> [!NOTE]"]),
                            ("1. uno\n\n   ```js {1}\n   x_1\n   ```", ["```js {1}"])):
            self.assertEqual(markdown.read_body(text)[0].unsupported, found, text)
        self.assertEqual(markdown.read_body("Hay {datos.length} cosas", mdx=True)[0].unsupported, ["{datos.length}"])
        for fine in ("si a < b {x}", "`<sup>` y `{{ x }}`", "```\n<sup>\n```", "\\<sup>", "&lt;sup&gt;", "```\nsin cerrar <b", "De ~5 a ~10 min",
                     "Cuesta $5 o $10 con a_b, 5$ o 6$", "$user_id y $post_id", "**${A_B}** y [${C}](/x)", "Son las 12:30, nota: [x](/y)", "[x] y [ ]",
                     "1. uno\n\n   ```js\n   x\n   ```"):
            self.assertEqual(markdown.read_body(fine)[0].unsupported, [], fine)

    def test_indented_code_is_code(self):
        article = markdown.read_body("Así:\n\n    npm i\n    <sup>\n\n    fin\n\n- uno\n\n    sigue\n\n      ```js\n      x\n      ```\n")[0]
        self.assertTrue(article.body.startswith("Así:\n\n```\nnpm i\n<sup>\n\nfin\n```\n\n- uno\n\n    sigue"), article.body)
        self.assertEqual(article.unsupported, [])

    def test_comments_are_not_published_by_accident(self):
        article = markdown.read_body("Uno\n\n<!-- pendiente:\n<div>\nborrador\n</div>\n{{< oculto >}} -->\n\nDos")[0]
        self.assertEqual((article.body, article.kept), ("Uno\n\nDos", []))

    def test_escapes_are_undone_outside_code(self):
        article = markdown.read_body("a \\* b &lt; c &copy; `\\* &lt;`\n\n&#45; no es lista")[0]
        self.assertEqual(article.body, "a * b < c © `\\* &lt;`\n\n- no es lista")

    def test_dates(self):
        for text, expected in (("2026-01-02T10:00:00+01:00", "2026-01-02"), ("Jul 08 2022", "2022-07-08"), ("8 July 2022", "2022-07-08"),
                               ("08/07/2022", "2022-07-08"), ("ayer", ""), (None, "")):
            self.assertEqual(markdown.iso_date(text), expected)


POST = "---\ntitle: {title}\ndescription: Descripción de {title}\n{extra}---\n\n{body}\n"


class BesidesTextTest(unittest.TestCase):
    """Lo que se perdería al redactar otra vez si se ha cambiado a mano en el PR."""

    TEXT = "---\ntitle: Uno\npubDate: 2026-11-02\n# mi nota\ntags: [a]\n---\n\nimport A from './A'\n\n# Uno\n\nHola\n\n![a](a.png)\n\nAdiós\n\n![b](b.png)\n"

    def frame(self, old="", new="", path="src/content/blog/2026-11-02-uno.mdx"):
        self.assertIn(old, self.TEXT)
        site = markdown_site(".", "astro")
        site.changed_files = lambda ref: [path]
        site.read_at = lambda ref, name: self.TEXT.replace(old, new, 1)
        return site.frame("contenido/uno", "uno")

    def test_only_the_text_and_the_date_can_change(self):
        same = self.frame()
        self.assertEqual(self.frame(path="src/content/blog/2026-11-09-uno.mdx"), same)
        for old, new in (("Hola", "Buenas"), ("2026-11-02", "2026-11-09"), ("Hola\n\n![a](a.png)", "![a](a.png)\n\nHola")):
            self.assertEqual(self.frame(old, new), same, new)
        self.assertNotEqual(self.frame(path="src/content/blog/guias/uno.mdx"), same)
        for old, new in (("title: Uno", "title: Dos"), ("tags: [a]", "tags: [a]\nheroImage: ./x.png"), ("# Uno", "# Dos"), ("# Uno", "Dos\n==="), ("a.png", "c.png"),
                         ("Hola", "Hola\n\n<!-- nota -->"), ("import A", "import B")):
            self.assertNotEqual(self.frame(old, new), same, new)


def markdown_site(directory, name="markdown", **kwargs):
    return MarkdownSite(Path(directory), "o/r", "", "main", "git", "Bot", "bot@example.com", preset=PRESETS[name], **kwargs)


def _data():
    from vca.sites import SiteData
    return SiteData([], ["Negocio"], pages={"/": "", "/blog/uno/": "", "/servicios/apps-medida": "", "/blog/pnpm-vs-npm-ventajas": ""})


class MarkdownSiteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vca-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.value = drafts.finalize(drafts.clean(good_draft()))

    def write(self, path, text):
        (self.tmp / path).parent.mkdir(parents=True, exist_ok=True)
        (self.tmp / path).write_text(text, encoding="utf-8")

    def read(self, path):
        return (self.tmp / path).read_text(encoding="utf-8")

    def entry(self, slug="nuevo", day="2026-11-02", **changes):
        return {"slug": slug, "title": self.value["headline"], "excerpt": self.value["excerpt"], "category": "Negocio", "date": day,
                "reading": "5 min", **changes}

    def test_astro(self):
        folder = "src/content/blog"
        self.write(f"{folder}/uno.md", POST.format(title="Uno", extra="pubDate: 'Jul 08 2022'\nheroImage: ./a.png\n", body="Hola"))
        self.write(f"{folder}/dos/index.mdx", POST.format(title="Dos", extra="pubDate: 2026-01-01\n", body="import A from './A'\n\nHola\n\n<A />"))
        self.write(f"{folder}/oculto.md", POST.format(title="X", extra="pubDate: 2026-01-01\ndraft: true\n", body="x"))
        site = markdown_site(self.tmp, "astro")
        data = site.load()
        self.assertEqual([(p["slug"], p["date"], p["path"]) for p in data.posts],
                         [("dos", "2026-01-01", "/blog/dos/"), ("uno", "2022-07-08", "/blog/uno/")])

        self.assertEqual(site.write_article("nuevo", self.value, self.entry(), "new", data), [f"{folder}/nuevo.md"])
        text = self.read(f"{folder}/nuevo.md")
        self.assertTrue(text.startswith('---\npubDate: 2026-11-02\ntitle: "Cómo elegir software de gestión a medida"\ndescription: "Qué'))
        self.assertNotIn("category", text)  # esta web no la usa: un esquema estricto la rechazaría

        improved = drafts.clean({**good_draft(), "blocks": [*good_draft()["blocks"], {"type": "keep", "id": "1"}]},
                                site.read_article("dos").kept)
        site.write_article("dos", improved, self.entry("dos", "2026-01-01", modified="2026-11-02"), "improve", data)
        text = self.read(f"{folder}/dos/index.mdx")
        self.assertIn("pubDate: 2026-01-01\nupdatedDate: 2026-11-02\n---\n\nimport A from './A'\n\nLa respuesta corta", text)
        self.assertTrue(text.endswith("<A />\n"))

    def test_hugo_with_toml(self):
        self.write("content/posts/uno/index.md", '+++\ntitle = "Uno"\ndate = 2026-01-02T10:00:00Z\ncategories = ["Negocio"]\n+++\n\nHola\n')
        self.write("content/posts/_index.md", '+++\ntitle = "Blog"\n+++\n')
        site = markdown_site(self.tmp, "hugo")
        data = site.load()
        self.assertEqual([(p["slug"], p["category"], p["path"]) for p in data.posts], [("uno", "Negocio", "/posts/uno/")])
        site.write_article("nuevo", self.value, self.entry(), "new", data)
        text = self.read("content/posts/nuevo.md")
        self.assertIn('+++\ndate = 2026-11-02\ntitle = "Cómo elegir', text)
        self.assertIn('categories = ["Negocio"]', text)
        self.assertNotIn("keywords", text)

    def test_jekyll(self):
        self.write("_posts/2026-01-02-uno.md", POST.format(title="Uno", extra="layout: post\ncategories: [Negocio]\n", body="Hola"))
        site = markdown_site(self.tmp, "jekyll")
        data = site.load()
        self.assertEqual((data.posts[0]["date"], data.posts[0]["path"]), ("2026-01-02", "/negocio/2026/01/02/uno.html"))
        paths = site.write_article("nuevo", self.value, self.entry(), "new", data)
        self.assertEqual(paths, ["_posts/2026-11-02-nuevo.md"])
        self.assertIn('layout: "post"', self.read(paths[0]))
        self.assertEqual(site.article_path("nuevo", "2026-11-02", self.value["category"]), site.path_of("nuevo"))

    def test_jekyll_puts_the_categories_in_the_address(self):
        for extra, category, folder in (
                ("categories: [Bases de datos, IA, ia]\n", "Bases de datos", "/bases%20de%20datos/ia"), ("categories: Negocio\n", "Negocio", "/negocio"),
                ("categories: negocio facturas\n", "negocio", "/negocio/facturas"),  # para Jekyll, un texto son varias
                ("category: Bases de datos\n", "", "/bases%20de%20datos"), ("categories: [IA]\ncategory: Año nuevo\n", "IA", "/ia/a%C3%B1o%20nuevo"),
                ("categories:\n", "", ""), ("tags: [ia]\n", "", "")):
            self.write("_posts/2026-01-02-uno.md", POST.format(title="Uno", extra=extra, body="Hola"))
            post = markdown_site(self.tmp, "jekyll").load().posts[0]
            self.assertEqual((post["category"], post["path"]), (category, f"{folder}/2026/01/02/uno.html"), extra)

    def test_jekyll_only_counts_the_category_that_is_written(self):
        # Si los artículos no usan categorías, el nuevo tampoco la lleva. Recién arrancado, sin haber leído la web, lo mismo.
        for extra, options, expected in (
                ("categories: [IA]\n", {}, "/bases%20de%20datos/2026/11/02/nuevo.html"), ("tags: [ia]\n", {}, "/2026/11/02/nuevo.html"),
                ("tags: [ia]\n", {"configured": ["category"]}, "/bases%20de%20datos/2026/11/02/nuevo.html")):
            self.write("_posts/2026-01-02-uno.md", POST.format(title="Uno", extra=extra, body="Hola"))
            self.assertEqual(markdown_site(self.tmp, "jekyll", **options).article_path("nuevo", "2026-11-02", "Bases de datos"), expected, extra)
        site = markdown_site(self.tmp, "jekyll", configured=["category"])
        site.preset = replace(site.preset, fields={**site.preset.fields, "category": "tags"})
        self.assertEqual(site.article_path("nuevo", "2026-11-02", "Bases de datos"), "/2026/11/02/nuevo.html")
        shutil.rmtree(self.tmp / "_posts")
        self.assertEqual(markdown_site(self.tmp, "jekyll").article_path("nuevo", "2026-11-02", "IA"), "/2026/11/02/nuevo.html")

    def test_profile_sitemap_and_categories(self):
        self.write("content/blog/uno.md", POST.format(title="Uno", extra="date: 2026-01-01\ncategory: Sistemas\n", body="Hola"))
        self.write("vca.json", '{"services": [{"slug": "web", "name": "Webs", "url": "/servicios/web/", "description": "Webs rápidas"}], "pages": ["/hola/"]}')
        data = markdown_site(self.tmp, sitemap=lambda: ["/", "/contacto/", "/blog/uno/"]).load()
        self.assertEqual(data.categories, ["Sistemas"])
        self.assertEqual(data.services[0]["summary_card"], "Webs rápidas")
        self.assertEqual(data.paths, {"/": "/", "/contacto": "/contacto/", "/hola": "/hola/", "/servicios/web": "/servicios/web/",
                                      "/blog/uno": "/blog/uno/"})
        self.assertEqual(markdown_site(self.tmp, categories=["A"]).load().categories, ["A"])

    def test_accents_and_category_in_the_address(self):
        self.write("content/posts/año-nuevo.md", POST.format(title="Año nuevo", extra="date: 2026-01-01\ncategories: [Bases de datos]\n", body="Hola"))
        self.write("content/posts/dos.md", POST.format(title="Dos", extra="date: 2026-01-01\nurl: /días/dos/\n", body="Hola"))
        site = markdown_site(self.tmp, "hugo", sitemap=lambda: ["/bases-de-datos/a%C3%B1o-nuevo/", "/d%C3%ADas/dos/"])
        site.preset = replace(site.preset, post_url="/{category}/{slug}/")
        data = site.load()
        self.assertEqual(data.pages, {"/": "Inicio", "/bases-de-datos/a%C3%B1o-nuevo/": "Año nuevo", "/d%C3%ADas/dos/": "Dos"})
        self.assertEqual(data.slug_at("/bases-de-datos/año-nuevo"), "año-nuevo")
        self.assertEqual(markdown.inline("[a](/bases-de-datos/año-nuevo)", site.links(data)), "[a](/bases-de-datos/a%C3%B1o-nuevo/)")
        self.assertEqual(site.article_path("tres", "2026-01-02", "IA & ML"), "/ia-ml/tres/")
        self.assertEqual(site.article_path("tres", "2026-01-02"), "/tres/")

    def test_wrong_profile_is_explained(self):
        self.write("content/blog/uno.md", POST.format(title="Uno", extra="", body="Hola"))
        for text, reason in (("{", "no es un JSON"), ("[]", "debe ser un objeto"), ('{"services": [{"name": "x"}]}', "necesita slug y name")):
            self.write("vca.json", text)
            with self.assertRaisesRegex(SiteError, reason):
                markdown_site(self.tmp).load()

    def test_existing_files_are_never_overwritten_by_a_new_article(self):
        self.write("content/blog/nuevo.md", POST.format(title="Mío", extra="draft: true\n", body="Borrador"))
        site = markdown_site(self.tmp)
        with self.assertRaisesRegex(SiteError, "Ya existe el archivo"):
            site.write_article("nuevo", self.value, self.entry(), "new", site.load())

    def test_h1_in_the_text_when_the_site_does_it(self):
        self.write("content/blog/uno.md", POST.format(title="Uno", extra="date: 2026-01-01\n", body="# Uno\n\nHola"))
        site = markdown_site(self.tmp)
        site.write_article("nuevo", self.value, self.entry(), "new", site.load())
        self.assertIn("---\n\n# Cómo elegir software", self.read("content/blog/nuevo.md"))

    def test_an_improved_article_keeps_its_own_h1_or_goes_without_it(self):
        for name, body, others, expected in (  # al revés que los demás artículos
                ("uno.md", "Uno\n===\n\nHola", "Hola", "---\n\n# Cómo elegir software"),
                ("dos.md", "Hola", "# Otro\n\nHola", "---\n\nLa respuesta corta"),
                ("tres.mdx", "import A from './A'\n\n# Tres\n\nHola", "Hola", "---\n\nimport A from './A'\n\n# Cómo elegir software")):
            for number in range(5):
                self.write(f"content/blog/otro-{number}.md", POST.format(title="Otro", extra="date: 2026-01-01\n", body=others))
            self.write(f"content/blog/{name}", POST.format(title="Uno", extra="date: 2026-01-01\n", body=body))
            site = markdown_site(self.tmp)
            site.write_article(name.split(".")[0], self.value, self.entry(name.split(".")[0], "2026-01-01"), "improve", site.load())
            self.assertIn(expected, self.read(f"content/blog/{name}"))

    def test_missing_folder(self):
        with self.assertRaisesRegex(SiteError, "VCA_CONTENT_DIR"):
            markdown_site(self.tmp).load()


class BuildSiteTest(unittest.TestCase):
    def build(self, **env):
        return build_site(Config.from_env({"VCA_STATE_DIR": ".", **env}))

    def test_overrides(self):
        site = self.build(VCA_SITE_TYPE="astro", VCA_CONTENT_DIR="src/content/articulos", VCA_POST_URL="/articulos/{slug}",
                          VCA_FRONT_MATTER="date=fecha, category=", VCA_FRONT_MATTER_EXTRA='{"author": "Ana"}')
        self.assertEqual((site.preset.content_dir, site.preset.post_url), ("src/content/articulos", "/articulos/{slug}"))
        self.assertEqual(site.preset.fields["date"], "fecha")
        self.assertNotIn("category", site.preset.fields)
        self.assertEqual(site.preset.extra, {"author": "Ana"})

    def test_mistakes_are_explained(self):
        for env, reason in (({"VCA_POST_URL": "/blog/{titulo}"}, "VCA_POST_URL"), ({"VCA_POST_URL": "blog/{slug}"}, "empezar por /"),
                            ({"VCA_CONTENT_FILE": "{date}.md"}, "tiene que llevar"), ({"VCA_FRONT_MATTER": "fecha=x"}, "no conozco fecha"),
                            ({"VCA_FRONT_MATTER": "title="}, "title no puede quedarse")):
            with self.assertRaisesRegex(ConfigError, reason):
                self.build(VCA_SITE_TYPE="astro", **env)


class SitemapTest(unittest.TestCase):
    def test_follows_the_index_and_skips_listings_and_other_hosts(self):
        pages = {
            "https://a.es/robots.txt": "User-agent: *\nSitemap: https://a.es/sitemap-index.xml",
            "https://a.es/sitemap-index.xml": "<sitemapindex><loc>https://a.es/sitemap-0.xml</loc><loc>https://evil.example/s.xml</loc></sitemapindex>",
            "https://a.es/sitemap-0.xml": "<urlset><loc> https://a.es/ </loc><loc>https://a.es/a&amp;b/</loc><loc>https://a.es/tag/x/</loc>"
                                          "<loc>https://evil.example/x</loc><loc>https://a.es/blog/page/2/</loc></urlset>",
        }
        asked = []

        def fetch(url):
            asked.append(url)
            return 200, pages[url].encode()

        self.assertEqual(sitemap.sitemap_paths("https://a.es", fetch), ["/", "/a&b/"])
        self.assertNotIn("https://evil.example/s.xml", asked)

    def test_when_the_site_is_down_the_last_pages_are_still_known(self):
        from vca.http import HttpError

        cache = Path(tempfile.mkdtemp(prefix="vca-test-")) / "estado" / "sitemap.json"
        self.addCleanup(shutil.rmtree, cache.parent.parent, ignore_errors=True)

        def down(url):
            raise HttpError(503, "", url)

        def up(url):
            return 200, b"<urlset><loc>https://a.es/contacto/</loc></urlset>"

        self.assertEqual(sitemap.known_paths("https://a.es", cache, down), [])
        self.assertEqual(sitemap.known_paths("https://a.es", cache, up), ["/contacto/"])
        self.assertEqual(sitemap.known_paths("https://a.es", cache, down), ["/contacto/"])

    def test_no_sitemap_is_not_an_error(self):
        from vca.http import HttpError

        def fetch(url):
            raise HttpError(404, "", url)

        self.assertEqual(sitemap.sitemap_paths("https://a.es", fetch), [])


if __name__ == "__main__":
    unittest.main()
