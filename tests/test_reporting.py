"""Informe mensual, memoria de aprendizajes, /estado y /aprendizaje."""

import json
from unittest import mock

from tests.helpers import AppCase
from vca.learning import DEFAULT_WEIGHTS
from vca.llm import LLMError

BUSY = LLMError("saturado", transient=True)


class MonthlyTest(AppCase):
    def test_searches_are_assigned_to_each_service(self):
        self.do("report")
        context = json.loads(self.llm.calls[0][1])
        self.assertEqual(context["busquedas_por_servicio"]["apps-medida"]["impresiones"], 140)
        self.assertEqual(context["consultas_sin_servicio"], [{"consulta": "npm o pnpm", "impresiones": 75}])
        self.assertIn("🟡 <b>apps-medida</b> · reforzar", self.tg.text())

    def test_memory_needs_data(self):
        self.do("report")
        self.assertIn("Aún no hay datos suficientes", self.tg.text())
        self.assertEqual(self.llm.tasks(), ["report"])

    def test_memory_is_used_by_the_next_plan(self):
        self.live()
        self.wait(days=17)
        self.do("learn")
        self.do("report")
        self.assertEqual(self.db.latest_insight(), ["Los temas comerciales aún no tienen datos."])
        self.do("plan")
        self.assertIn("🧠 Lo que tengo en cuenta: Los temas comerciales aún no tienen datos.", self.tg.text())
        self.assertIn("Los temas comerciales aún no tienen datos.", self.llm.calls[-1][1])

    def test_the_report_is_not_sent_twice_when_the_memory_fails(self):
        self.live()
        self.wait(days=17)
        self.do("learn")
        self.llm.fail("report", BUSY)
        self.llm.fail("insights", BUSY)
        for _ in range(3):  # falla el informe, falla la memoria y sale todo
            self.do("report")
            self.wait(minutes=20)
        self.assertEqual([t for t in self.llm.tasks() if t in ("report", "insights")], ["report", "report", "insights", "insights"])
        self.assertEqual(self.tg.text().count("Informe mensual de servicios"), 1)
        self.assertEqual(self.tg.text().count("Lo que he aprendido"), 1)
        self.wait(days=30)
        self.do("report")
        self.assertEqual(self.tg.text().count("Informe mensual de servicios"), 2)

    def test_site_without_services(self):
        self.site.data.services = []
        self.do("report")
        self.assertIn("No conozco tus servicios", self.tg.text())
        self.assertEqual(self.llm.calls, [])


class StatusTest(AppCase):
    def test_first_day(self):
        text = self.app.status_text()
        self.assertIn("sin propuestas todavía", text)
        self.assertIn("Plan: el próximo, el 09-11 a las 08:00", text)
        self.assertNotIn("el último", text)

    def test_what_is_open_running_and_waiting(self):
        self.drafted()
        self.app.enqueue("report")
        self.app.busy = "redactar «x»"
        text = self.app.status_text()
        self.assertIn("• 1 borrador por revisar", text)
        self.assertIn("• 1 por decidir", text)
        self.assertIn("Ahora mismo: redactar «x»", text)
        self.assertIn("En cola: informe mensual", text)
        self.assertIn("Plan: el próximo, el 09-11 a las 08:00; el último, el 02-11 ✅", text)

    def test_counts_agree_in_number(self):
        counts = {"proposed": 3, "review": 2, "live": 4, "measured": 1, "expired": 12}
        with mock.patch.object(self.db, "status_counts", return_value=counts):
            text = self.app.status_text()
        self.assertIn("• 3 por decidir\n• 2 borradores por revisar\n• 4 en producción, en medición\n• 1 medido\n• 12 caducados\n", text)

    def test_last_run_that_failed(self):
        self.gsc.fail("query", RuntimeError("sin permiso"))
        self.do("plan")
        self.assertIn("el último, el 02-11 ❌", self.app.status_text())

    def test_use_of_claude(self):
        self.db.log_llm(self.app.now(), "plan", True, 1000, 0.125, None)
        self.assertIn("En 30 días, 1 llamada (≈0,12 $ a precio de API", self.app.status_text())


class LearningTextTest(AppCase):
    def test_words_instead_of_internal_names(self):
        self.planned()
        self.press("reject:1")
        text = self.app.learning_text()
        self.assertIn("• impresiones en Google: 0,30", text)
        self.assertIn("• categoría «Negocio»: 0 / 1", text)
        self.assertIn("• tipo «Artículo nuevo»: 0 / 1", text)
        for name in DEFAULT_WEIGHTS:
            self.assertNotIn(f"• {name}:", text)
