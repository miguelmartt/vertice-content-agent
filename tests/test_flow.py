"""El recorrido completo: plan → aprobar → borrador y PR → publicar → CI → producción → medición."""

import unittest

from tests.helpers import PNPM, AppCase, good_draft
from vca import cards
from vca.http import HttpError


class FlowTest(AppCase):
    def test_full_cycle(self):
        self.do("plan")
        new, improve = self.db.proposals()
        self.assertEqual([new["slug"], improve["slug"]], ["software-gestion-a-medida", PNPM])
        self.assertIn("Plan de la semana", self.tg.text())
        self.assertIn("apps-medida tiene demanda", self.tg.text())
        self.assertGreater(new["predicted"], 0)

        self.press(f"draft:{new['id']}")
        self.work()
        p = self.proposal(new["id"])
        self.assertEqual((p["status"], p["pr_number"]), ("review", 7))
        self.assertEqual(self.tg.docs[0][0], "software-gestion-a-medida.html")
        self.assertEqual(self.site.written[-1]["entry"]["date"], self.app.today().isoformat())
        self.assertEqual(self.llm.tasks(), ["plan", "draft"])  # un borrador sin avisos no gasta una segunda llamada

        self.press_publish(new["id"])
        self.work()
        self.assertEqual(self.status(new["id"]), "publishing")

        self.do("ci")
        p = self.proposal(new["id"])
        self.assertEqual(p["status"], "merged")
        self.assertEqual(self.github.merges, [(7, p["head_sha"], "merge")])
        self.assertEqual(self.github.deleted, ["contenido/software-gestion-a-medida"])
        self.assertIn("bash deploy.sh", self.tg.text())

        self.do("live")
        self.assertEqual(self.status(new["id"]), "merged")  # fusionado, pero sin desplegar
        self.deploy()
        self.do("live")
        self.assertEqual(self.status(new["id"]), "live")

        self.wait(days=60)
        self.do("learn")
        self.assertEqual([o["day"] for o in self.db.outcomes()], [14, 28, 56])
        self.assertEqual(self.status(new["id"]), "measured")
        self.assertTrue(self.db.weights())
        self.assertIn("a los 56 días", self.tg.text())

    def test_publishing_rebuilds_the_branch_with_the_date_of_that_day(self):
        pid = self.drafted()
        self.wait(days=2)
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.site.written[-1]["entry"]["date"], "2026-11-04")
        self.assertEqual(len(self.proposal(pid)["commits"]), 2)

    def test_reject_with_reason_teaches_preferences(self):
        pid = self.planned()
        self.press(f"reject:{pid}")
        self.say("No quiero artículos de precios todavía")
        p = self.proposal(pid)
        self.assertEqual((p["status"], p["rejection"]), ("rejected", "No quiero artículos de precios todavía"))
        self.assertEqual(self.db.prefs()[("category", "Negocio")], (0, 1))

    def test_changes_redraft_with_feedback_and_previous_draft(self):
        pid = self.drafted()
        self.press(f"changes:{pid}")
        self.say("Añade una tabla de costes por fases")
        self.work()
        p = self.proposal(pid)
        self.assertEqual((p["status"], p["feedback"]), ("review", ["Añade una tabla de costes por fases"]))
        prompt = self.llm.calls[-1][1]
        self.assertIn("Añade una tabla de costes por fases", prompt)
        self.assertIn("borrador_anterior", prompt)
        self.assertEqual(p["pr_number"], 7)  # el mismo PR

    def test_adjust_drafts_with_the_answer(self):
        pid = self.planned()
        self.press(f"adjust:{pid}")
        self.assertEqual(self.status(pid), "proposed")
        self.say("Céntralo en pymes de Murcia")
        self.work()
        self.assertEqual(self.status(pid), "review")
        self.assertIn("Céntralo en pymes de Murcia", self.llm.calls[-1][1])

    def test_improve_keeps_date_and_sets_modified(self):
        pid = self.drafted("improve")
        entry = self.site.written[-1]["entry"]
        self.assertEqual((entry["date"], entry["modified"]), ("2026-05-26", self.app.today().isoformat()))
        prompt = next(p for t, p in self.llm.calls if t == "draft")
        self.assertIn("articulo_actual", prompt)
        self.assertIn("Texto publicado hace meses", prompt)
        self.assertIn("Qué cambia", self.tg.text())
        self.assertTrue(self.proposal(pid)["draft"]["changes"])

    def test_ci_failure_returns_to_review_with_buttons(self):
        pid = self.publishing()
        self.github.ci = {"total": 3, "pending": [], "failed": ["php-tests"], "ok": False}
        self.do("ci")
        self.assertEqual(self.status(pid), "review")
        self.assertEqual(self.github.merges, [])
        text, buttons = self.tg.messages[-1]
        self.assertIn("CI ha fallado", text)
        self.assertIn(f"publish:{pid}:", str(buttons))

    def test_unreadable_ci_is_reported_after_timeout(self):
        pid = self.publishing()
        self.github.fail("checks", HttpError(403, "Resource not accessible", "https://api.github.com/x"), times=2)
        self.do("ci")
        self.assertEqual(self.status(pid), "publishing")
        self.wait(minutes=self.app.cfg.ci_timeout_minutes + 1)
        self.do("ci")
        self.assertEqual(self.status(pid), "review")
        self.assertEqual(self.github.merges, [])
        self.assertIn("pueda leer Actions", self.tg.text())

    def test_everything_that_is_published_is_seen_before_approving(self):
        for own in (("seoTitle", "cta"), ()):  # las webs en Markdown no publican ni title propio ni cierre
            self.site.own_metadata = own
            pid = self.drafted()
            draft = self.proposal(pid)["draft"]
            card = next(text for text, _ in reversed(self.tg.messages) if "Borrador listo" in text)
            for text in (card, self.github.prs[max(self.github.prs)]["body"], self.tg.docs[-1][1].decode("utf-8")):
                for value in (draft["description"], draft["excerpt"], "software a medida, gestión"):
                    self.assertIn(value, text)
                for value in (draft["seoTitle"], draft["cta"]):
                    self.assertEqual(value in text, bool(own), value)
            self.press(f"discard:{pid}")
            self.work()
            self.wait(days=60)

    def test_github_never_notifies_anyone_nor_closes_issues(self):
        self.llm.drafts["new"].update(headline="Fixes #3, closes GH-4 y avisa a @octocat")
        self.publishing()
        self.do("ci")
        pr = self.github.prs[7]
        for text in (pr["title"], pr["body"], *self.github.titles):
            self.assertNotRegex(text, r"@\w|#\d|GH-\d")
        self.assertIn("octocat", self.github.titles[0])

    def test_improvement_that_would_break_the_article_is_not_written(self):
        pid = self.planned("improve")
        self.site.main[PNPM].unsupported = ["[^1]"]
        self.press(f"draft:{pid}")
        self.work()
        self.assertEqual((self.status(pid), self.llm.tasks()), ("failed", ["plan"]))
        self.assertIn(f"No puedo mejorar {PNPM} sin romper algo: usa [^1]", self.tg.text())

    def test_old_slug_that_git_or_the_agent_would_not_accept(self):
        slug = "Qué-es-PHP_8.3-y-para-qué-sirve-de-verdad-en-un-proyecto-que-ya-tiene-unos-cuantos-años"
        self.site.data.posts.append({**self.site.data.posts[0], "slug": slug, "path": f"/blog/{slug}"})
        self.site.main[slug] = self.site.main[PNPM]
        self.llm.plan["proposals"] = [{**self.llm.plan["proposals"][1], "slug": slug, "existing_slug": slug}]
        pid = self.drafted("improve")
        self.assertEqual(self.proposal(pid)["branch"], "contenido/Que-es-PHP_8-3-y-para-que-sirve-de-verdad-en-un-proyecto-"
                                                       "que-ya-tiene-unos-cuantos-anos")

    def test_other_chats_are_ignored(self):
        pid = self.planned()
        count = len(self.tg.messages)
        self.press(f"draft:{pid}", chat="999")
        self.say("/estado", chat="999")
        self.assertEqual((len(self.tg.messages), self.tg.answers), (count, []))
        self.assertEqual(self.status(pid), "proposed")

    def test_other_members_of_the_chat_are_ignored(self):
        # Si el bot acabara en un grupo con el id configurado, solo el dueño puede actuar.
        pid = self.planned()
        count = len(self.tg.messages)
        self.press(f"draft:{pid}", sender="777")
        self.say("/investigar", sender="777")
        self.assertEqual(len(self.tg.messages), count)
        self.assertEqual(self.status(pid), "proposed")

    def test_publish_button_of_an_old_draft_does_nothing(self):
        pid = self.drafted()
        self.press(f"publish:{pid}:{cards.draft_version({'otro': 'borrador'})}")
        self.press(f"publish:{pid}")
        self.assertEqual(self.app.tasks.pending(), [])
        self.assertEqual(self.status(pid), "review")
        self.assertIn("borrador anterior", self.tg.answers[-1])

    def test_double_press_is_harmless(self):
        pid = self.planned()
        self.press(f"draft:{pid}")
        self.press(f"draft:{pid}")
        self.assertEqual(len(self.app.tasks.pending()), 1)

    def test_discard_closes_the_pr_and_deletes_the_branch(self):
        pid = self.drafted()
        self.press(f"discard:{pid}")
        self.work()
        self.assertEqual(self.status(pid), "discarded")
        self.assertFalse(self.github.prs[7]["open"])
        self.assertEqual(self.github.deleted, ["contenido/software-gestion-a-medida"])

    def test_invalid_draft_gets_one_chance_to_be_fixed(self):
        broken = good_draft()
        broken["description"] = "Demasiado corta"
        self.llm.drafts["new"], self.llm.fixed = broken, good_draft()
        self.drafted()
        self.assertEqual(self.llm.tasks(), ["plan", "draft", "draft-fix"])
        self.assertIn("description tiene 15 caracteres", self.llm.calls[-1][1])

    def test_draft_that_never_validates_is_reported_with_buttons(self):
        self.llm.drafts["new"] = good_draft(words_per_paragraph=5)
        pid = self.planned()
        self.press(f"draft:{pid}")
        self.work()
        self.assertEqual(self.status(pid), "failed")
        self.assertIn("mínimo 900", self.tg.text())
        self.assertIn(f"retry:{pid}", self.tg.buttons())
        self.assertEqual(self.github.prs, {})

    def test_editorial_notes_are_fixed_or_shown_but_do_not_block(self):
        noisy = good_draft()
        noisy["blocks"].append({"type": "p", "text": "Cabe destacar que ahorra un 73 % del tiempo."})
        clean = good_draft()
        clean["blocks"].append({"type": "p", "text": "Ahorra un 73 % del tiempo."})
        self.llm.drafts["new"], self.llm.fixed = noisy, clean
        pid = self.drafted()
        self.assertIn("Frases de relleno", self.llm.calls[-1][1])
        self.assertNotIn("Cifras", self.llm.calls[-1][1].split("borrador")[0])  # eso no lo puede arreglar la IA
        self.assertEqual(self.proposal(pid)["notes"], ["Cifras que no salen de tus datos, confírmalas: 73 %"])
        self.assertIn("73 %", self.tg.text())

    def test_second_pass_never_replaces_a_valid_draft_with_a_broken_one(self):
        noisy = good_draft()
        noisy["blocks"].append({"type": "p", "text": "Cabe destacar este punto."})
        self.llm.drafts["new"], self.llm.fixed = noisy, good_draft(words_per_paragraph=5)
        pid = self.drafted()
        self.assertEqual(self.proposal(pid)["draft"]["blocks"][-1]["text"], "Cabe destacar este punto.")


class DryRunTest(AppCase):
    ENV = {"VCA_DRY_RUN": "1"}

    def test_nothing_leaves_the_machine(self):
        pid = self.drafted()
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "review")  # no se ha fusionado nada: no puede figurar como fusionado
        self.assertEqual((self.github.prs, self.site.branches), ({}, {}))
        self.assertIn("aquí esperaría a CI y fusionaría", self.tg.text())


if __name__ == "__main__":
    unittest.main()
