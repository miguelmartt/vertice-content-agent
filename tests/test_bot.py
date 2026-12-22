"""La conversación por Telegram: órdenes, botones y respuestas."""

import threading

from tests.helpers import CHAT, PLAN, AppCase
from vca.bot import COMMANDS, VALID_IN
from vca.telegram import TelegramError


class CommandsTest(AppCase):
    def reply(self, text):
        before = len(self.tg.messages)
        self.say(text)
        return "\n".join(message for message, _ in self.tg.messages[before:])

    def test_every_command_of_the_menu_answers(self):
        for name, _ in COMMANDS:
            self.assertNotIn("No conozco esa orden", self.reply(f"/{name}"), name)
        self.assertIn("No conozco esa orden", self.reply("/borrar"))

    def test_help_lists_the_menu(self):
        text = self.reply("/start")
        for name, _ in COMMANDS:
            self.assertIn(f"/{name}", text)

    def test_menu_is_registered_when_starting(self):
        self.app.greet(["redactar «x»"])
        self.assertEqual(self.tg.commands, COMMANDS)
        self.assertIn("Retomo lo que quedó pendiente: redactar «x».", self.tg.text())

    def test_asking_twice_does_not_queue_twice(self):
        self.assertIn("Apuntado", self.reply("/investigar"))
        self.assertIn("Ya lo tengo en la cola", self.reply("/investigar@mi_bot"))
        self.assertEqual(len(self.app.tasks.pending()), 1)

    def test_plan_shows_what_depends_on_you_with_its_buttons(self):
        self.assertIn("No hay nada abierto", self.reply("/plan"))
        pid = self.drafted()
        self.llm.fail("draft", RuntimeError("roto"))
        self.press("draft:2")
        self.work()
        before = len(self.tg.messages)
        text = self.reply("/plan")
        self.assertIn("borrador por revisar", text)
        self.assertIn("con error", text)
        actions = {b.split(":")[0] for b in self.tg.buttons(before)}
        self.assertEqual(actions, {"publish", "changes", "discard", "retry"})
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "publishing")


    def test_plan_shows_what_is_being_published_with_its_stop_button(self):
        pid = self.drafted()
        self.press_publish(pid)
        self.assertIn("se está publicando: pongo la rama al día", self.reply("/plan"))
        self.work()
        before = len(self.tg.messages)
        self.assertIn("se está publicando: espero a que CI pase", self.reply("/plan"))
        self.assertEqual([b for b in self.tg.buttons(before) if b.endswith(str(pid))], [f"stop:{pid}"])
        self.press(f"stop:{pid}")
        self.assertEqual(self.status(pid), "review")
        self.assertIn(f"publish:{pid}:", self.tg.buttons()[-3])


class AnswersTest(AppCase):
    def test_text_without_a_question_suggests_a_topic(self):
        self.say("Docker <b>en casa</b>")
        self.assertIn("/tema Docker &lt;b&gt;en casa&lt;/b&gt;", self.tg.text())

    def test_late_answer_is_not_taken_for_a_reason(self):
        self.planned()
        self.press("reject:1")
        self.wait(hours=25)
        self.say("mañana te cuento")
        self.assertIsNone(self.proposal(1)["rejection"])
        self.assertIn("No estoy esperando ninguna respuesta", self.tg.text())

    def test_each_question_takes_one_answer(self):
        self.planned()
        self.press("reject:1")
        self.say("Ya tengo uno")
        self.say("Otra cosa")
        self.assertEqual(self.proposal(1)["rejection"], "Ya tengo uno")

    def test_answer_that_arrives_too_late_for_its_proposal(self):
        pid = self.drafted()
        self.press(f"changes:{pid}")
        self.press_publish(pid)
        self.work()
        self.say("Cambia el título")
        self.assertEqual(self.status(pid), "publishing")
        self.assertIn("ya no espera esa respuesta: está publicándose", self.tg.text())

    def test_cancel(self):
        self.planned()
        self.press("adjust:1")
        self.say("/cancelar")
        self.say("esto ya no es un ajuste")
        self.assertEqual(self.status(1), "proposed")


class ButtonsTest(AppCase):
    def test_every_button_of_the_agent_is_known(self):
        self.live()
        self.press("draft:2")
        self.work()
        sent = {data.split(":")[0] for data in self.tg.buttons()}
        self.assertLessEqual(sent, set(VALID_IN))

    def test_invented_or_old_buttons_do_nothing(self):
        self.planned()
        for data in ("", "borrar:1", "draft:", "draft:x", "draft:99", "draft:1;2", "publish:1", "stop:1", "retry:1"):
            self.press(data)
        self.assertEqual(self.status(1), "proposed")
        self.assertEqual(self.app.tasks.pending(), [])
        self.assertIn("Ese botón ya no vale", self.tg.answers)
        self.assertIn("Ya no toca: está por decidir", self.tg.answers)

    def test_one_article_at_a_time(self):
        """Dos propuestas del mismo artículo compartirían rama."""
        self.drafted("improve")
        again = self.db.add_proposal(self.app.now(), {**self.app.proposal_fields(PLAN["proposals"][1], self.site.data), "notes": []})
        self.press(f"draft:{again}")
        self.assertEqual(self.status(again), "proposed")
        self.assertIn("Ya tengo en marcha otra propuesta para ese mismo artículo", self.tg.answers)

    def test_answers_teach_what_you_like(self):
        self.planned()
        self.press("draft:1")
        self.press("reject:2")
        self.assertEqual(self.db.prefs()[("kind", "new")], (1, 0))
        self.assertEqual(self.db.prefs()[("kind", "improve")], (0, 1))


class PollTest(AppCase):
    def poll(self, *answers):
        """Ejecuta el bucle del bot con esas respuestas de Telegram y para después."""
        pending, offsets = list(answers), []

        def updates(offset):
            offsets.append(offset)
            if not pending:
                self.app.stop.set()
                return []
            answer = pending.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.tg.updates = updates
        self.app.stop.wait = lambda seconds: self.waits.append(seconds)  # type: ignore[method-assign]
        self.waits = []
        thread = threading.Thread(target=self.app.run_thread, args=(self.bot.poll_forever,))
        thread.start()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        return offsets

    def message(self, number, text):
        return {"update_id": number, "message": {"chat": {"id": int(CHAT)}, "from": {"id": int(CHAT)}, "text": text}}

    def test_a_message_that_breaks_the_bot_is_not_repeated(self):
        broken = {"update_id": 5, "message": {"chat": {"id": int(CHAT)}, "from": {"id": int(CHAT)}, "text": 7}}
        offsets = self.poll([broken, self.message(6, "/estado")])
        self.assertEqual(offsets, [None, 7])
        self.assertIn("Estado", self.tg.text())
        self.assertEqual(self.db.get_meta("tg_offset"), 7)

    def test_waits_longer_each_time_telegram_fails(self):
        self.poll(TelegramError("caído", transient=True), ValueError("raro"), [self.message(1, "/ayuda")], TelegramError("otra vez"))
        self.assertEqual(self.waits, [5, 10, 5])
        self.assertIn("Agente de contenido", self.tg.text())
