"""Lo que se rompía en la 0.2.0: errores a medias, reinicios, cortes de red y cambios hechos a mano en GitHub."""

import json
import threading
import unittest
from dataclasses import replace
from datetime import timedelta

from tests.helpers import API, PNPM, AppCase, good_draft
from vca.article import Article
from vca.http import HttpError
from vca.llm import LLMError
from vca.sites import SiteError
from vca.telegram import TelegramError

BUSY = LLMError("Claude Code ha fallado: overloaded", transient=True)
BROKEN = LLMError("Claude Code ha fallado: sesión no válida")
NO_NETWORK = SiteError("git fetch ha fallado: could not resolve host", transient=True)
OFFLINE = TelegramError("sin red", transient=True)
BRANCH = "contenido/software-gestion-a-medida"
NEWER = Article("Lo he reescrito yo de arriba abajo.", "## Otra sección\n\nCon otro texto.")


class RetryTest(AppCase):
    def test_transient_error_is_retried_alone_and_announced_once(self):
        pid = self.planned()
        self.llm.fail("draft", BUSY, times=2)
        self.press(f"draft:{pid}")
        self.work()
        self.assertEqual(self.status(pid), "drafting")
        self.assertIn("Lo reintento solo dentro de 2 min", self.tg.text())
        self.wait(minutes=3)
        self.work()
        self.wait(minutes=16)
        self.work()
        self.assertEqual(self.status(pid), "review")
        self.assertEqual(self.tg.text().count("Lo reintento solo"), 1)

    def test_permanent_error_leaves_buttons_to_retry(self):
        pid = self.planned()
        self.llm.fail("draft", BROKEN)
        self.press(f"draft:{pid}")
        self.work()
        self.assertEqual(self.status(pid), "failed")
        self.assertIn(f"retry:{pid}", self.tg.buttons())

        before = len(self.tg.messages)
        self.say("/plan")
        self.assertIn(f"retry:{pid}", self.tg.buttons(since=before))
        self.press(f"retry:{pid}")
        self.work()
        self.assertEqual(self.status(pid), "review")

    def test_gives_up_after_four_attempts(self):
        pid = self.planned()
        self.llm.fail("draft", BUSY, times=4)
        self.press(f"draft:{pid}")
        for _ in range(4):
            self.work()
            self.wait(hours=2)
        self.assertEqual(self.status(pid), "failed")
        self.assertEqual(self.app.tasks.pending(), [])

    def test_network_failure_while_publishing_is_retried(self):
        pid = self.drafted()
        self.site.fail("sync", NO_NETWORK)
        self.press_publish(pid)
        self.work()
        self.assertEqual((self.status(pid), self.proposal(pid)["publishing_since"]), ("publishing", None))
        self.do("ci")  # la rama no está al día: todavía no hay nada que fusionar
        self.assertNotIn("⚠️", self.tg.text())
        self.wait(minutes=3)
        self.work()
        self.assertEqual(self.github.merges, [])
        self.do("ci")
        self.assertEqual(self.status(pid), "merged")

    def test_failed_upload_does_not_write_the_article_again(self):
        pid = self.planned()
        self.site.fail("push", NO_NETWORK)
        self.press(f"draft:{pid}")
        self.work()
        self.wait(minutes=3)
        self.work()
        self.assertEqual(self.status(pid), "review")
        self.assertEqual(self.llm.tasks().count("draft"), 1)

    def test_github_failure_after_the_push_is_not_taken_for_a_manual_change(self):
        pid = self.planned()
        self.github.fail("open_pr", HttpError(502, "bad gateway", API))
        self.press(f"draft:{pid}")
        self.work()
        self.wait(minutes=3)
        self.work()
        p = self.proposal(pid)
        self.assertEqual((p["status"], p["manual"]), ("review", 0))

    def test_periodic_checks_do_not_nag_about_network_failures(self):
        self.publishing()
        self.github.fail("checks", HttpError(503, "unavailable", API), times=3)
        count = len(self.tg.messages)
        for _ in range(3):
            self.do("ci")
        self.assertEqual(len(self.tg.messages), count)

    def test_one_broken_proposal_does_not_stop_the_others(self):
        ids = [self.db.add_proposal(self.clock, {
            "kind": "new", "slug": f"articulo-{i}", "title": f"Artículo {i}", "category": "Negocio", "intent": "commercial",
            "status": "live", "live_at": (self.clock - timedelta(days=20)).isoformat(), "features": {},
            "target_keyword": "x", "indexed_at": self.clock.isoformat()}) for i in range(3)]
        self.gsc.fail("page_totals", HttpError(500, "x", API))
        self.do("learn")
        self.assertEqual([o["proposal_id"] for o in self.db.outcomes()], ids[1:])
        self.wait(minutes=3)
        self.work()  # y la que falló se mide en el reintento
        self.assertEqual(len(self.db.outcomes()), 3)


class TelegramDownTest(AppCase):
    def test_approval_survives_and_messages_arrive_later_in_order(self):
        pid = self.planned()
        self.tg.fail("send", OFFLINE, times=3)
        self.press(f"draft:{pid}")
        self.work()
        self.assertEqual(self.status(pid), "review")
        self.app.flush_outbox()
        self.assertEqual(self.db.outbox(), [])
        texts = [text for text, _ in self.tg.messages[-3:]]
        self.assertIn("Apuntado", texts[0])
        self.assertIn("Redactando", texts[1])
        self.assertIn("Borrador listo", texts[2])
        self.assertIn(f"publish:{pid}:", str(self.tg.messages[-1][1]))
        self.assertEqual(len(self.tg.docs), 1)

    def test_a_message_telegram_rejects_does_not_block_the_rest(self):
        self.tg.fail("send", TelegramError("Bad Request: message is too long"))
        self.app.notify("uno")
        self.app.notify("dos")
        self.assertEqual([text for text, _ in self.tg.messages], ["dos"])
        self.assertEqual(self.db.outbox(), [])

    def test_worker_survives_telegram_and_task_failing_at_once(self):
        def boom():
            raise RuntimeError("fallo")

        self.app.actions["plan"] = boom
        self.tg.fail("send", OFFLINE, times=5)
        self.do("plan")  # no debe propagar
        self.assertEqual(len(self.db.outbox()), 1)


class RestartTest(AppCase):
    def test_queue_survives_a_restart(self):
        pid = self.planned()
        self.press(f"draft:{pid}")
        self.start()
        self.assertEqual(self.app.resume(), ["redactar «Cómo elegir software de gestión a medida»"])
        self.work()
        self.assertEqual(self.status(pid), "review")

    def test_interrupted_task_is_resumed(self):
        pid = self.planned()
        self.press(f"draft:{pid}")
        self.app.tasks.next()  # empieza y el servicio se para
        self.db.update_proposal(pid, self.clock, status="drafting")
        self.start()
        self.app.resume()
        self.work()
        self.assertEqual(self.status(pid), "review")

    def test_approved_without_task_is_queued_again(self):
        # Así se quedaban en la 0.2.0, que guardaba la cola en memoria.
        pid = self.planned()
        self.db.update_proposal(pid, self.clock, status="approved")
        self.start()
        self.app.resume()
        self.work()
        self.assertEqual(self.status(pid), "review")

    def test_publication_without_task_is_queued_again(self):
        pid = self.drafted()
        self.press_publish(pid)
        self.db.execute("DELETE FROM tasks")
        self.start()
        self.assertEqual(self.app.resume(), ["publicar «Cómo elegir software de gestión a medida»"])
        self.work()
        self.start()
        self.assertEqual(self.app.resume(), [])  # ya solo falta la CI
        self.do("ci")
        self.assertEqual(self.status(pid), "merged")

    def test_task_that_keeps_killing_the_service_is_dropped(self):
        pid = self.planned()
        self.press(f"draft:{pid}")
        for _ in range(4):
            self.start()
            self.app.resume()
            self.app.tasks.next()
        self.start()
        self.app.resume()
        self.assertEqual(self.app.tasks.pending(), [])
        self.assertEqual(self.status(pid), "failed")
        self.assertIn("se ha parado varias veces", self.tg.text())


class ButtonsTest(AppCase):
    def test_asking_for_changes_and_cancelling_keeps_the_publish_button(self):
        pid = self.drafted()
        edited = self.tg.edited
        self.press(f"changes:{pid}")
        self.say("/cancelar")
        self.assertEqual(self.tg.edited, edited)  # los botones del borrador siguen en su mensaje
        before = len(self.tg.messages)
        self.say("/plan")
        self.assertTrue(any(b.startswith(f"publish:{pid}:") for b in self.tg.buttons(since=before)))
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "publishing")

    def test_stop_before_the_merge(self):
        pid = self.publishing()
        self.assertIn(f"stop:{pid}", self.tg.buttons())
        self.press(f"stop:{pid}")
        self.do("ci")
        self.assertEqual((self.status(pid), self.github.merges), ("review", []))

    def test_stopping_while_ci_is_being_read_prevents_the_merge(self):
        pid = self.publishing()
        p = self.proposal(pid)
        self.press(f"stop:{pid}")
        self.app.check_ci(p)  # el trabajador ya había leído la propuesta como «publishing»
        self.assertEqual(self.github.merges, [])


class StopTest(AppCase):
    """«No lo publiques» vale en cualquier momento, también mientras el agente está en ello."""

    def stopped(self, pid):
        self.wait(hours=3)
        self.work()
        self.do("ci")
        self.assertEqual((self.status(pid), self.github.merges, self.app.tasks.pending()), ("review", [], []))

    def test_while_it_waits_for_the_network(self):
        pid = self.drafted()
        self.site.fail("sync", NO_NETWORK)
        self.press_publish(pid)
        self.work()
        self.press(f"stop:{pid}")
        self.assertEqual(self.app.tasks.pending(), [])
        self.stopped(pid)
        self.press(f"changes:{pid}")  # y lo que se redacte después tampoco se publica solo
        self.say("Otro enfoque")
        self.work()
        self.stopped(pid)

    def test_while_the_branch_is_pushed(self):
        pid = self.drafted()
        self.press_publish(pid)
        self.before(self.site, "push", lambda: self.press(f"stop:{pid}"))
        self.work()
        self.stopped(pid)
        self.assertNotIn("Espero a que CI pase", self.tg.text())

    def test_while_the_branch_is_rebuilt_after_a_conflict(self):
        pid = self.publishing()
        self.github.fail("merge", HttpError(405, '{"message":"Pull Request is not mergeable"}', API))
        self.before(self.site, "push", lambda: self.press(f"stop:{pid}"))
        self.do("ci")
        self.stopped(pid)

    def test_an_error_after_stopping_is_not_announced(self):
        pid = self.drafted()
        for error in (SiteError("git push ha fallado: permiso denegado"), NO_NETWORK):
            self.press_publish(pid)
            self.before(self.site, "push", lambda: self.press(f"stop:{pid}"))
            self.site.fail("push", error)
            self.work()
            self.stopped(pid)
        self.assertNotIn("❌", self.tg.text())
        self.assertNotIn("Lo reintento", self.tg.text())

    def stop_during_the_merge(self, lose_the_answer):
        """Pulsa mientras GitHub está fusionando: el botón tiene que esperar a saber cómo acaba."""
        pid = self.publishing()
        merge = self.github.merge
        button = threading.Thread(target=self.app.run_thread, args=(lambda: self.press(f"stop:{pid}"),))

        def slow(*args):
            button.start()
            button.join(0.3)
            self.assertTrue(button.is_alive())
            merge(*args)
            if lose_the_answer:
                raise HttpError(0, "timed out", API)

        self.github.merge = slow
        self.do("ci")
        button.join(10)
        self.assertEqual(self.status(pid), "merged")
        self.assertIn("Llego tarde: «Cómo elegir software de gestión a medida» ya está fusionado", self.tg.text())
        self.assertNotIn("Parado", self.tg.text())

    def test_during_the_merge(self):
        self.stop_during_the_merge(lose_the_answer=False)

    def test_during_a_merge_whose_answer_is_lost(self):
        self.stop_during_the_merge(lose_the_answer=True)


class ProductionTest(AppCase):
    def test_improvement_with_the_same_title_is_not_live_until_deployed(self):
        pid = self.merged("improve")
        self.do("live")
        self.assertEqual(self.status(pid), "merged")
        self.deploy()
        self.do("live")
        self.assertEqual(self.status(pid), "live")

    def test_failing_to_delete_the_branch_does_not_undo_a_merge(self):
        pid = self.publishing()
        self.github.fail("delete_branch", HttpError(500, "x", API))
        self.do("ci")
        self.assertEqual(self.status(pid), "merged")

    def test_new_version_ends_the_measurement_of_the_previous_one(self):
        first = self.live("improve")
        self.wait(days=40)
        self.do("learn")
        self.llm.drafts["improve"]["intro"] = "Si dudas entre npm o pnpm, mira primero cuántos proyectos tienes en la misma máquina."
        second = self.live("improve")
        self.assertEqual((self.status(first), self.status(second)), ("measured", "live"))


class MergeTest(AppCase):
    def test_merge_whose_answer_got_lost_is_recognized(self):
        pid = self.publishing()
        merge = self.github.merge

        def merge_and_drop(*args):
            merge(*args)
            raise HttpError(0, "timed out", API)

        self.github.merge = merge_and_drop
        self.do("ci")
        self.assertEqual(self.status(pid), "merged")

    def test_conflict_rebuilds_the_branch_and_waits_again(self):
        pid = self.publishing()
        self.github.fail("merge", HttpError(405, '{"message":"Pull Request is not mergeable"}', API))
        self.do("ci")
        self.assertEqual(self.status(pid), "publishing")
        self.assertIn("rehago la rama", self.tg.text())
        self.do("ci")
        self.assertEqual(self.status(pid), "merged")

    def test_conflict_that_never_ends_is_handed_over(self):
        pid = self.publishing()
        self.github.fail("merge", HttpError(405, '{"message":"Pull Request is not mergeable"}', API), times=3)
        for _ in range(3):
            self.do("ci")
        self.assertEqual(self.status(pid), "review")
        self.assertIn("GitHub no me deja fusionar", self.tg.text())

    def test_refused_merge_returns_to_review(self):
        pid = self.publishing()
        self.github.fail("merge", HttpError(405, '{"message":"At least 1 approving review is required"}', API))
        self.do("ci")
        self.assertEqual(self.status(pid), "review")
        self.assertIn("approving review", self.tg.text())

    def test_repository_without_checks_is_explained(self):
        pid = self.publishing()
        self.github.ci = {"total": 0, "pending": [], "failed": [], "ok": False}
        self.do("ci")
        self.assertEqual(self.status(pid), "publishing")
        self.wait(minutes=31)
        self.do("ci")
        self.assertEqual(self.status(pid), "review")
        self.assertIn("VCA_REQUIRE_CI=0", self.tg.text())


class NoCiTest(AppCase):
    ENV = {"VCA_REQUIRE_CI": "0", "VCA_MERGE_METHOD": "squash"}

    def test_merges_without_checks_with_the_configured_method(self):
        pid = self.publishing()
        self.github.ci = {"total": 0, "pending": [], "failed": [], "ok": False}
        self.do("ci")
        self.assertEqual(self.status(pid), "merged")
        self.assertEqual(self.github.merges[0][2], "squash")

    def test_a_failing_check_still_blocks(self):
        pid = self.publishing()
        self.github.ci = {"total": 1, "pending": [], "failed": ["build"], "ok": False}
        self.do("ci")
        self.assertEqual(self.status(pid), "review")


class ByHandTest(AppCase):
    """El dueño también trabaja en GitHub: lo que haga allí manda."""

    def test_pr_merged_by_hand_is_noticed(self):
        # En producción, una mejora fusionada a mano se quedó en «por revisar» para siempre.
        pid = self.drafted("improve")
        self.github.merge_by_hand(7)
        self.do("live")
        p = self.proposal(pid)
        self.assertEqual((p["status"], p["merged_at"][:16]), ("merged", "2026-11-02T14:04"))
        self.assertIn("He visto que has fusionado", self.tg.text())
        self.deploy()
        self.do("live")
        self.assertEqual(self.status(pid), "live")

    def test_merged_and_deployed_by_hand_counts_from_the_merge(self):
        pid = self.drafted("improve")
        self.github.merge_by_hand(7)
        self.deploy()
        self.wait(days=1)
        self.do("live")
        p = self.proposal(pid)
        self.assertEqual((p["status"], p["live_at"][:10]), ("live", "2026-11-02"))

    def test_pressing_publish_after_merging_by_hand(self):
        pid = self.drafted()
        self.github.merge_by_hand(7)
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "merged")
        self.assertEqual(self.github.merges, [])

    def test_text_changed_before_merging_by_hand_is_recognized_in_production(self):
        pid = self.drafted("improve")
        self.site.edit_branch(f"contenido/{PNPM}", "## Otra cosa\n\nUn texto escrito a mano de principio a fin, sin nada del borrador.")
        self.github.merge_by_hand(7)
        self.do("live")
        self.assertEqual(self.status(pid), "merged")
        self.deploy()
        self.do("live")
        self.assertEqual(self.status(pid), "live")

    def test_discarding_what_you_have_merged_by_hand(self):
        pid = self.drafted()
        self.github.merge_by_hand(7)
        self.press(f"discard:{pid}")
        self.work()
        self.assertEqual(self.status(pid), "merged")
        self.assertNotIn("Descartado", self.tg.text())

    def test_pr_that_cannot_be_closed_is_told(self):
        pid = self.drafted()
        self.github.fail("close", HttpError(403, "prohibido", API))
        self.press(f"discard:{pid}")
        self.work()
        self.assertEqual(self.status(pid), "discarded")
        self.assertIn("GitHub no me deja cerrar el", self.tg.text())

    def test_pr_closed_by_hand_is_a_discard(self):
        pid = self.drafted()
        self.github.prs[7]["open"] = False
        self.do("live")
        self.assertEqual(self.status(pid), "discarded")

    def test_edits_in_the_pr_are_published(self):
        pid = self.drafted()
        self.site.edit_branch("contenido/software-gestion-a-medida", "## Corregido\n\nTexto corregido por el autor en GitHub.")
        self.press_publish(pid)
        self.work()
        self.assertIn("con los cambios que has hecho en el PR", self.tg.text())
        self.do("ci")
        self.assertIn("corregido por el autor", self.site.main["software-gestion-a-medida"].body)

    def test_edits_in_other_files_are_never_overwritten(self):
        pid = self.drafted()
        self.site.edit_branch("contenido/software-gestion-a-medida", "Texto")
        self.site.other_files = ["routes/web.php"]
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "failed")
        self.assertIn("routes/web.php", self.tg.text())
        self.assertIn("Fusiona tú el PR", self.tg.text())
        self.press(f"changes:{pid}")
        self.say("Otro enfoque")
        self.work()
        self.assertEqual(self.status(pid), "failed")
        self.assertEqual(self.site.remote_head("contenido/software-gestion-a-medida"), "sha-a-mano")

    def test_redraft_starts_from_the_text_edited_by_hand(self):
        pid = self.drafted()
        self.site.edit_branch("contenido/software-gestion-a-medida", "## Corregido\n\nTexto corregido por el autor en GitHub.")
        self.press(f"changes:{pid}")
        self.say("Añade un ejemplo")
        self.work()
        self.assertIn("corregido_a_mano_por_el_autor", self.llm.calls[-1][1])
        self.assertIn("Texto corregido por el autor", self.llm.calls[-1][1])
        self.press_publish(pid)
        self.work()
        self.do("ci")
        self.assertNotIn("corregido por el autor", self.site.main["software-gestion-a-medida"].body)  # ya manda el nuevo

    def test_article_already_in_main_is_treated_as_merged(self):
        pid = self.drafted("improve")
        self.site.main[PNPM] = self.site.branches[f"contenido/{PNPM}"][2]
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "merged")

    def test_improvement_never_overwrites_newer_changes_in_main(self):
        pid = self.drafted("improve")
        self.site.main[PNPM] = NEWER
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "failed")
        self.assertIn("ha cambiado en main", self.tg.text())
        self.press(f"retry:{pid}")  # reintentar es rehacerla con lo que hay ahora
        self.work()
        self.assertEqual(self.status(pid), "review")
        self.assertIn("Lo he reescrito yo", self.llm.calls[-1][1])

    def test_changes_in_main_while_claude_writes_are_noticed(self):
        pid = self.planned("improve")
        self.before(self.llm, "run", lambda: self.site.main.update({PNPM: NEWER}))
        self.press(f"draft:{pid}")
        self.work()
        self.assertEqual((self.status(pid), self.site.branches), ("failed", {}))
        self.assertIn("ha cambiado en main", self.tg.text())
        self.press(f"retry:{pid}")
        self.work()
        self.assertEqual(self.status(pid), "review")
        self.assertIn("Lo he reescrito yo", self.llm.calls[-1][1])

    def test_a_commit_made_while_claude_rewrites_is_kept(self):
        pid = self.drafted()
        self.press(f"changes:{pid}")
        self.say("Otro enfoque")
        self.before(self.llm, "run", lambda: self.site.edit_branch(BRANCH, "## Mío\n\nTexto escrito por el autor."))
        self.work()
        p = self.proposal(pid)
        self.assertEqual((p["status"], p["manual"], len(self.tg.docs)), ("review", 1, 1))  # sin vista previa: confundiría
        self.assertIn("El PR lleva tu versión", self.tg.messages[-1][0])
        self.press_publish(pid)
        self.work()
        self.do("ci")
        self.assertIn("Texto escrito por el autor", self.site.main["software-gestion-a-medida"].body)

    def test_your_version_is_not_rewritten_if_something_would_break(self):
        pid = self.drafted()
        self.site.edit_branch(BRANCH, "Con una nota al pie[^1].")
        self.site.branches[BRANCH][2].unsupported = ["[^1]"]
        self.press(f"changes:{pid}")
        self.say("Más corto")
        self.work()
        self.assertEqual((self.status(pid), self.site.remote_head(BRANCH)), ("review", "sha-a-mano"))
        self.assertIn("tu versión usa [^1], y al rehacerla se rompería. Tu versión sigue en el PR", self.tg.text())
        self.assertEqual(self.llm.tasks().count("draft"), 1)

    def ask_for_changes(self, pid):
        self.press(f"changes:{pid}")
        self.say("Más corto")
        self.work()

    def test_own_title_or_images_are_not_lost_by_asking_for_changes(self):
        pid = self.drafted()
        self.site.edit_branch(BRANCH, "## Mío\n\nTexto escrito por el autor.", besides="title: Mi título")
        self.ask_for_changes(pid)
        self.assertEqual((self.status(pid), self.site.remote_head(BRANCH)), ("review", "sha-a-mano"))
        self.assertIn("has cambiado algo más que el texto", self.tg.messages[-1][0])
        self.assertEqual(self.llm.tasks().count("draft"), 1)
        self.press_publish(pid)
        self.work()
        self.do("ci")
        self.assertIn("Texto escrito por el autor", self.site.main["software-gestion-a-medida"].body)

    def test_own_title_that_the_agent_has_already_brought_up_to_date(self):
        pid = self.drafted()
        self.site.edit_branch(BRANCH, "## Mío\n\nTexto escrito por el autor.", besides="title: Mi título")
        self.press_publish(pid)
        self.work()
        self.press(f"stop:{pid}")
        head = self.site.remote_head(BRANCH)
        self.assertNotEqual(head, "sha-a-mano")  # el commit ya es del agente, con el título del autor
        self.ask_for_changes(pid)
        self.assertEqual((self.status(pid), self.site.remote_head(BRANCH)), ("review", head))

    def test_kept_fragments_go_with_their_number_in_the_published_article(self):
        # En el PR se numeran según salen: con esos números, la IA pondría una imagen en el sitio de otra.
        a, b = {"id": "1", "raw": "![a](a.png)", "hint": "imagen «a»"}, {"id": "2", "raw": "![b](b.png)", "hint": "imagen «b»"}
        self.site.main[PNPM] = replace(self.site.main[PNPM], kept=[a, b])
        self.llm.drafts["improve"]["blocks"] += [{"type": "keep", "id": "2"}, {"type": "keep", "id": "1"}]
        pid = self.drafted("improve")
        self.site.edit_branch(f"contenido/{PNPM}", "[[conservar:1]]\n\nTexto escrito por el autor.\n\n[[conservar:2]]")
        self.site.branches[f"contenido/{PNPM}"][2].kept = [{**b, "id": "1"}, {**a, "id": "2"}]
        self.ask_for_changes(pid)
        previous = json.loads(self.llm.calls[-1][1])["borrador_anterior"]
        self.assertTrue(previous["texto"].endswith("[[conservar:2]]\n\nTexto escrito por el autor.\n\n[[conservar:1]]"), previous["texto"])
        self.site.main[PNPM] = replace(self.site.main[PNPM], kept=[{"id": "1", "raw": "![c](c.png)", "hint": ""}, {**a, "id": "2"}])
        self.llm.drafts["improve"]["blocks"][-2:] = [{"type": "keep", "id": "1"}, {"type": "keep", "id": "2"}]
        self.ask_for_changes(pid)  # ahora el artículo publicado tiene otra imagen antes y ya no tiene la segunda
        previous = json.loads(self.llm.calls[-1][1])["borrador_anterior"]
        self.assertEqual([b["id"] for b in previous["blocks"] if b["type"] == "keep"], ["2"])

    def test_own_title_in_a_proposal_of_020(self):
        for besides, status, calls in (("title: Mi título", "review", 1), ("", "review", 2)):
            with self.subTest(besides=besides):
                self.setUp()
                pid = self.drafted()
                self.db.update_proposal(pid, self.clock, frame=None, commits=None)
                self.site.edit_branch(BRANCH, "## Mío\n\nTexto escrito por el autor.", besides=besides)
                self.ask_for_changes(pid)
                self.assertEqual((self.status(pid), self.llm.tasks().count("draft")), (status, calls))
        self.setUp()
        pid = self.drafted()
        self.db.update_proposal(pid, self.clock, frame=None, commits=None)
        self.site.edit_branch(BRANCH, "## Mío\n\nTexto escrito por el autor.", besides="title: Mi título")
        self.press_publish(pid)  # el agente la pone al día con un commit suyo, que ya lleva el título del autor
        self.work()
        self.press(f"stop:{pid}")
        self.ask_for_changes(pid)
        self.assertEqual((self.status(pid), self.llm.tasks().count("draft")), ("review", 1))

    def test_slug_taken_meanwhile_is_reported(self):
        pid = self.drafted()
        self.site.data.posts.insert(0, {**self.site.data.posts[0], "slug": "software-gestion-a-medida",
                                        "path": "/blog/software-gestion-a-medida"})
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "failed")
        self.assertIn("Ya hay un artículo con el slug", self.tg.text())


class LeftoverBranchTest(AppCase):
    """Una rama que se quedó en GitHub no impide volver a mejorar el artículo, salvo que no sea del agente."""

    IMPROVE = f"contenido/{PNPM}"

    def improve_again(self):
        self.assertIn(self.IMPROVE, self.site.branches)
        self.wait(days=60)
        self.llm.drafts["improve"]["intro"] = "Si dudas entre npm o pnpm, mira primero cuántos proyectos tienes en la misma máquina."
        pid = self.drafted("improve")
        p = self.proposal(pid)
        self.assertEqual((p["manual"], p["head_sha"]), (0, self.site.remote_head(self.IMPROVE)))
        self.assertIn("cuántos proyectos tienes", self.site.branches[self.IMPROVE][2].intro)
        self.press_publish(pid)
        self.work()
        self.do("ci")
        self.assertEqual(self.status(pid), "merged")

    def test_pr_closed_by_hand(self):
        self.drafted("improve")
        self.github.prs[7]["open"] = False
        self.do("live")
        self.improve_again()

    def test_branch_not_deleted_after_the_merge(self):
        self.github.fail("delete_branch", HttpError(500, "x", API))
        self.live("improve")
        self.improve_again()

    def test_discarding_deletes_a_branch_without_pr(self):
        pid = self.planned("improve")
        self.github.fail("open_pr", HttpError(422, "Validation Failed", API))
        self.press(f"draft:{pid}")
        self.work()
        self.assertEqual((self.status(pid), list(self.site.branches)), ("failed", [self.IMPROVE]))
        self.press(f"discard:{pid}")
        self.work()
        self.assertEqual((self.status(pid), self.site.branches), ("discarded", {}))

    def test_a_branch_of_somebody_else_is_never_overwritten(self):
        pid = self.planned("improve")
        self.site.branches[self.IMPROVE] = ("sha-ajeno", PNPM, NEWER)
        self.press(f"draft:{pid}")
        self.work()
        self.assertEqual((self.status(pid), self.site.remote_head(self.IMPROVE)), ("failed", "sha-ajeno"))
        self.assertIn(f"una rama {self.IMPROVE} con commits que no son míos", self.tg.text())
        del self.site.branches[self.IMPROVE]
        self.press(f"retry:{pid}")
        self.work()
        self.assertEqual((self.status(pid), self.llm.tasks().count("draft")), ("review", 1))  # solo faltaba subirlo

    def test_nor_is_a_branch_of_the_agent_with_changes_nobody_has_read(self):
        self.drafted("improve")
        self.github.prs[7]["open"] = False
        self.do("live")
        self.site.edit_branch(self.IMPROVE, "## Mío\n\nLo que escribí en la rama después de cerrar el PR.")
        self.wait(days=60)
        pid = self.planned("improve")
        self.press(f"draft:{pid}")
        self.work()
        self.assertEqual((self.status(pid), self.site.remote_head(self.IMPROVE)), ("failed", "sha-a-mano"))


class UpgradeTest(AppCase):
    def test_improvement_of_020_does_not_overwrite_newer_changes(self):
        # La 0.2.0 no guardaba qué versión leyó: se mira si el archivo ha cambiado desde que salió la rama.
        pid = self.drafted("improve")
        self.db.update_proposal(pid, self.clock, source=None, page=None, commits=None)
        self.site.base_changed = True
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "failed")
        self.assertIn("ha cambiado en main", self.tg.text())

    def test_draft_written_by_020_can_be_published(self):
        # La 0.2.0 guardaba la respuesta de la IA sin limpiar: bloques sin todos sus campos y sin «kept».
        pid = self.drafted()
        old = {**good_draft(), "reading": "5 min"}
        old["blocks"].append({"type": "code", "code": "ls", "language": "Shell"})
        old["blocks"].append({"type": "ul", "items": ["uno", ""]})
        self.db.update_proposal(pid, self.clock, draft=old, probe=None, page=None, commits=None)
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "publishing", self.tg.text())
        self.assertEqual(self.site.written[-1]["draft"]["blocks"][-2]["language"], "bash")


if __name__ == "__main__":
    unittest.main()
