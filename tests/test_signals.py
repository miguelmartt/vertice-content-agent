"""Señales de Search Console y revisión editorial: reglas fijas, sin IA."""

import unittest

from tests.helpers import PNPM, PNPM_TITLE, good_draft, site_data
from vca import drafts, editorial, signals
from vca.signals import PageStats


def row(page, impressions, clicks=0, position=8.0, query="npm o pnpm"):
    return {"query": query, "page": page, "impressions": impressions, "clicks": clicks, "position": position}


class SignalsTest(unittest.TestCase):
    def test_variants_of_a_page_are_one_page(self):
        pages = signals.by_page([row("https://a.es/blog/x", 30, 1, 10.0), row("https://a.es/blog/x/#tabla", 10, 0, 2.0),
                                 row("https://www.a.es/blog/x", 0, 0, 0.0)])
        self.assertEqual(pages, {"/blog/x": PageStats(40, 1, 8.0)})

    def test_low_ctr_needs_position_and_enough_data(self):
        self.assertTrue(signals.low_ctr(219, 3, 7.2))
        self.assertFalse(signals.low_ctr(219, 7, 7.2))
        self.assertFalse(signals.low_ctr(40, 0, 7.2))     # con tan pocas puede ser casualidad
        self.assertFalse(signals.low_ctr(5000, 0, 25.0))  # en la tercera página lo raro es que entre alguien
        self.assertFalse(signals.low_ctr(5000, 0, None))

    def test_rivals_share_a_query(self):
        site = site_data()
        other = "laravel-queues-horizon-produccion"
        rows = [row(f"https://a.es/blog/{PNPM}", 60), row(f"https://a.es/blog/{other}", 40), row("https://a.es/servicios", 500),
                row(f"https://a.es/blog/{PNPM}", 90, query="pnpm"), row(f"https://a.es/blog/{other}", 9, query="pnpm")]
        self.assertEqual(signals.rivals(rows, site.slug_at),
                         [{"consulta": "npm o pnpm", "impresiones": 100, "articulos": {PNPM: 60, other: 40}}])

    def test_falling_needs_a_real_fall(self):
        before = {"/a": PageStats(100), "/b": PageStats(100), "/c": PageStats(40), "/d": PageStats(80)}
        now = {"/a": PageStats(50), "/b": PageStats(70), "/c": PageStats(0)}
        self.assertEqual(signals.falling(now, before), {"/a": (100, 50), "/d": (80, 0)})


class EditorialTest(unittest.TestCase):
    P = {"kind": "new", "target_keyword": "software de gestion a medida", "service": "apps-medida"}

    def notes(self, changes=None, p=None, known=""):
        draft = good_draft()
        for key, value in (changes or {}).items():
            draft[key] = value
        return editorial.review(drafts.clean(draft), {**self.P, **(p or {})}, site_data(), known)

    def texts(self, *args, **kwargs):
        return " | ".join(note.text for note in self.notes(*args, **kwargs))

    def test_good_draft_has_nothing_to_say(self):
        self.assertEqual(self.notes(), [])

    def test_missing_keyword_says_where(self):
        self.assertIn("no aparece en: el title, la entradilla",
                      self.texts({"seoTitle": "Cómo elegir bien", "intro": "Otra cosa distinta."}))

    def test_keyword_counts_in_plural_and_with_accents(self):
        self.assertNotIn("palabra clave", self.texts({"headline": "Softwares de gestión a medida: guía"}))

    def test_missing_links(self):
        text = self.texts({"blocks": [b for b in good_draft()["blocks"] if "](" not in b.get("text", "")]})
        self.assertIn("Enlaza al menos 2 páginas internas", text)
        self.assertIn("Falta un enlace al servicio relacionado: /servicios/apps-medida", text)

    def test_filler_and_endless_paragraphs(self):
        blocks = [*good_draft()["blocks"], {"type": "p", "text": "En la era digital, " + "palabra " * 130}]
        text = self.texts({"blocks": blocks})
        self.assertIn("«en la era digital»", text)
        self.assertIn("1 párrafo de más de 120 palabras", text)

    def test_figures_must_come_from_somewhere(self):
        blocks = [*good_draft()["blocks"],
                  {"type": "p", "text": "Ahorra un 73 % del tiempo y 1.200 € en 3 meses. Desde 2024 lo usan 45 bares."}]
        notes = self.notes({"blocks": blocks}, known="tarda 3 meses")
        self.assertEqual([(n.text, n.fixable) for n in notes],
                         [("Cifras que no salen de tus datos, confírmalas: 73 %, 1.200 €", False)])

    def test_title_too_close_to_another_article(self):
        self.assertIn("podrían competir entre sí", self.texts({"headline": PNPM_TITLE.replace("reales", "de verdad")}))
        self.assertNotIn("podrían competir", self.texts({"headline": PNPM_TITLE}, {"kind": "improve"}))


if __name__ == "__main__":
    unittest.main()
