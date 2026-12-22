"""Después de publicar: recordatorios, indexación, mediciones y copias de seguridad."""

import json
from datetime import date

from tests.helpers import PNPM, SITE_URL, AppCase
from vca import learning
from vca.article import Article
from vca.http import HttpError


class RemindTest(AppCase):
    def sent(self, action="learn"):
        """Los mensajes que provoca un trabajo."""
        before = len(self.tg.messages)
        self.do(action)
        return "\n".join(text for text, _ in self.tg.messages[before:])

    def test_undecided_proposals_are_remembered_once(self):
        self.planned()
        self.wait(days=2)
        self.assertEqual(self.sent(), "")
        self.wait(days=1)
        text = self.sent()
        self.assertIn("🔔 Te quedan propuestas por decidir", text)
        self.assertEqual(text.count("• "), 2)
        self.wait(days=1)
        self.assertEqual(self.sent(), "")

    def test_forgotten_draft_is_remembered_every_week(self):
        pid = self.drafted()
        self.press("reject:2")
        self.say("/cancelar")
        self.wait(days=3)
        self.assertIn("espera a que lo revises desde hace 3 días", self.sent())
        self.assertIn(f"discard:{pid}", self.tg.buttons())
        self.wait(days=6)
        self.assertEqual(self.sent(), "")
        self.wait(days=1)
        self.assertIn("desde hace 10 días", self.sent())

    def test_merged_article_nobody_deploys(self):
        self.merged()
        self.press("reject:2")
        self.assertEqual(self.sent(), "")
        self.wait(days=1)
        text = self.sent()
        self.assertIn("lleva 1 día fusionado y todavía no lo veo", text)
        self.assertIn("bash deploy.sh", text)

    def test_article_rewritten_in_main_before_the_deploy(self):
        pid = self.merged()
        self.site.main["software-gestion-a-medida"] = Article(
            "Otra entradilla, escrita después de fusionar.",
            "## Todo nuevo\n\nUn texto reescrito en la rama principal de principio a fin, sin nada del borrador aprobado.")
        self.deploy()
        self.do("live")
        self.assertEqual(self.status(pid), "merged")  # no está ninguna de las frases que esperaba
        self.wait(days=1)
        self.assertNotIn("todavía no lo veo", self.sent())
        self.assertEqual(self.status(pid), "live")

    def test_failed_article_keeps_its_buttons(self):
        pid = self.planned()
        self.press("reject:2")
        self.llm.fail("draft", RuntimeError("roto"))
        self.press(f"draft:{pid}")
        self.work()
        self.wait(days=3)
        self.assertIn("sigue con error desde hace 3 días", self.sent())
        self.assertIn(f"retry:{pid}", self.tg.buttons(len(self.tg.messages) - 1))


class NoRemindersTest(AppCase):
    ENV = {"VCA_REMIND_DAYS": "0"}

    def test_reminders_can_be_disabled(self):
        self.drafted()
        self.wait(days=30)
        self.do("learn")
        self.assertNotIn("🔔", self.tg.text())


class TokenTest(AppCase):
    def warnings(self):
        return self.tg.text().count("🔑")

    def test_expiry_is_announced_two_weeks_before_and_then_weekly(self):
        self.github.expires = date(2026, 11, 20)
        self.do("learn")
        self.assertEqual(self.warnings(), 0)
        self.wait(days=5)
        self.do("learn")
        self.assertIn("caduca en 13 días", self.tg.text())
        self.assertIn("El token de GitHub caduca el 20-11-2026", self.app.status_text())
        self.wait(days=1)
        self.do("learn")
        self.assertEqual(self.warnings(), 1)
        self.wait(days=6)
        self.do("learn")
        self.assertEqual(self.warnings(), 2)

    def test_token_without_date_or_unreadable_is_not_a_problem(self):
        self.do("learn")
        self.github.fail("token_expires", HttpError(500, "", "https://api.github.com"))
        self.do("learn")
        self.assertEqual(self.tg.text(), "")


class IndexTest(AppCase):
    PATH = "/blog/software-gestion-a-medida"

    def follow(self, days):
        """Pasan los días de uno en uno, como en producción."""
        for _ in range(days):
            self.wait(days=1)
            self.do("learn")

    def test_indexed_is_said_once(self):
        self.live()
        self.follow(8)
        self.assertEqual(self.tg.text().count("Google ya tiene indexado"), 1)
        self.assertIn("(3 días después de publicarlo)", self.tg.text())
        self.assertEqual(self.gsc.inspected.count(SITE_URL + self.PATH), 1)

    def test_page_google_never_visits(self):
        self.gsc.status[self.PATH] = {"verdict": "NEUTRAL", "coverage": "URL desconocida para Google", "last_crawl": ""}
        self.live()
        self.follow(6)
        self.assertNotIn("Google todavía no ha pasado", self.tg.text())
        self.follow(15)
        self.assertEqual(self.tg.text().count("Google todavía no ha pasado"), 1)

    def test_page_google_visits_but_does_not_want(self):
        self.gsc.status[self.PATH] = {"verdict": "NEUTRAL", "coverage": "Rastreada: sin indexar", "last_crawl": "2026-11-05"}
        self.live()
        self.follow(13)
        self.assertNotIn("no le ve valor suficiente", self.tg.text())
        self.follow(15)
        self.assertEqual(self.tg.text().count("no le ve valor suficiente"), 1)


class MeasureTest(AppCase):
    def test_new_article_is_measured_three_times_and_teaches(self):
        pid = self.live()
        self.assertEqual(self.db.weights(), {})
        self.wait(days=17)
        self.do("learn")
        self.assertEqual(self.db.weights(), {})  # a los 14 días solo se informa
        self.wait(days=14)
        self.do("learn")
        after_28 = self.db.weights()
        self.assertNotEqual(after_28, learning.DEFAULT_WEIGHTS)
        self.wait(days=28)
        self.do("learn")
        self.assertNotEqual(self.db.weights(), after_28)
        self.assertEqual(self.status(pid), "measured")
        self.assertEqual([o["day"] for o in self.db.outcomes()], [14, 28, 56])
        self.assertIn("a los 56 días: 250 impresiones, 3 clics, posición 12,0", self.tg.text())

    def test_service_stopped_for_weeks_catches_up(self):
        pid = self.live()
        self.wait(days=70)
        self.do("learn")
        self.assertEqual(([o["day"] for o in self.db.outcomes()], self.status(pid)), ([14, 28, 56], "measured"))

    def test_improvement_is_compared_with_the_same_days_before(self):
        self.live("improve")
        periods = []

        def page_totals(url, start, end):
            periods.append((url, start.isoformat(), end.isoformat()))
            before = end < date(2026, 11, 2)
            return {"clicks": 1 if before else 4, "impressions": 100 if before else 180, "position": 8.0}

        self.gsc.page_totals = page_totals
        self.wait(days=17)
        self.do("learn")
        url = f"{SITE_URL}/blog/{PNPM}"
        self.assertEqual(periods, [(url, "2026-11-02", "2026-11-15"), (url, "2026-10-19", "2026-11-01")])
        self.assertIn("180 impresiones (antes: 100)", self.tg.text())
        self.assertGreater(self.db.outcomes()[0]["score"], 0.5)

    def test_what_moves_the_weights_is_written_down(self):
        self.live()
        self.wait(days=31)
        self.do("learn")
        events = [json.loads(e["detail"]) for e in self.db.query("SELECT detail FROM events WHERE kind = 'weights'")]
        self.assertEqual([e["day"] for e in events], [28])
        self.assertEqual(events[0]["after"], learning.merged_weights(self.db.weights()))


class MaintenanceTest(AppCase):
    ENV = {"VCA_BACKUPS": "2"}

    def test_daily_copy_and_rotation(self):
        for _ in range(4):
            self.do("learn")
            self.wait(days=1)
        self.assertEqual([p.name for p in sorted(self.db.backup_dir.iterdir())], ["vca-2026-11-04.sqlite3", "vca-2026-11-05.sqlite3"])


class NoBackupsTest(AppCase):
    ENV = {"VCA_BACKUPS": "0"}

    def test_copies_can_be_disabled(self):
        self.do("learn")
        self.assertFalse(self.db.backup_dir.exists())


class NoSearchConsoleTest(AppCase):
    def test_reminders_work_without_search_console(self):
        self.live()
        self.app.gsc = None
        self.wait(days=60)
        self.do("learn")
        self.assertEqual(self.db.outcomes(), [])
        self.assertNotIn("Error", self.tg.text())
