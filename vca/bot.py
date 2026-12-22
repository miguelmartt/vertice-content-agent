"""Conversación con el dueño por Telegram: órdenes, botones y respuestas de texto.

Solo atiende a VCA_TELEGRAM_CHAT_ID en su chat privado con el bot: el chat y el remitente tienen que ser
ese id (en un chat privado coinciden). Así, aunque el bot acabe en un grupo, nadie más puede aprobar ni
publicar. El resto se ignora.

Lo rápido (estado, ayuda) se responde aquí; lo pesado va a la cola del trabajador para no bloquear el bot.
Cada decisión se guarda y se pone en la cola antes de hablar con Telegram: si la red falla justo entonces,
se pierde como mucho un mensaje, no la decisión.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Dict, Optional

from . import cards
from .telegram import esc

if TYPE_CHECKING:
    from .app import App

log = logging.getLogger("vca.bot")

COMMANDS = [
    ("plan", "Propuestas y borradores abiertos, con sus botones"),
    ("tema", "Proponer un tema tuyo: /tema copias de seguridad en un VPS"),
    ("investigar", "Hacer la investigación y el plan ahora"),
    ("estado", "Qué estoy haciendo y qué tengo pendiente"),
    ("aprendizaje", "Qué he aprendido y cómo puntúo"),
    ("informe", "Informe de servicios ahora"),
    ("cancelar", "Olvidar la respuesta que estoy esperando"),
    ("ayuda", "Cómo funciono"),
]

HELP = """🤖 <b>Agente de contenido</b>

Cada semana investigo qué se busca (Search Console y autocompletado de Google), te propongo temas y, si apruebas uno, lo redacto y abro el PR. Al pulsar «Publicar» espero a que CI pase y lo fusiono; el despliegue lo lanzas tú. Si corriges el artículo en el PR, publico tu versión.

""" + "\n".join(f"/{name} · {esc(text)}" for name, text in COMMANDS)

ASK = {
    "adjust": "💬 ¿Qué quieres cambiar del enfoque? Escríbemelo y lo redacto con eso en cuenta.",
    "reason": "🗑 Descartada. ¿Por qué? Una frase me sirve para aprender (o /cancelar).",
    "changes": "✏️ ¿Qué cambio? Escríbemelo y rehago el borrador.",
    "topic": "💡 ¿Sobre qué quieres escribir? Cuéntamelo en una frase.",
}
ANSWER_HOURS = 24

# Estados en los que vale cada botón. Una propuesta caducada se puede rescatar.
VALID_IN = {
    "draft": ("proposed", "expired"),
    "adjust": ("proposed", "expired"),
    "reject": ("proposed", "expired"),
    "publish": ("review",),
    "changes": ("review", "failed"),
    "discard": ("review", "failed", "proposed"),
    "retry": ("failed",),
    "stop": ("publishing",),
}
# Botones que solo preguntan: los del mensaje se quedan, por si al final no respondes.
ASKING = ("adjust", "changes")


class Bot:
    def __init__(self, app: "App"):
        self.app = app
        self.db = app.db
        self.tg = app.tg
        self.chat_id = str(app.cfg.telegram_chat_id)

    # --- bucle --------------------------------------------------------------

    def poll_forever(self) -> None:
        if not self.app.cfg.telegram_token:
            log.warning("Sin VCA_TELEGRAM_TOKEN: el bot no escucha")
            return
        offset = self.db.get_meta("tg_offset")
        backoff = 5
        while not self.app.stop.is_set():
            try:
                updates = self.tg.updates(offset)
                backoff = 5
            except Exception as exc:  # TelegramError, JSON roto…: el hilo del bot no puede morir
                log.warning("Telegram: %s", exc)
                self.app.stop.wait(backoff)
                backoff = min(backoff * 2, 120)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                self.db.set_meta("tg_offset", offset)
                try:
                    self.handle(update)
                except Exception:
                    log.exception("Error atendiendo a Telegram")

    # --- despacho -----------------------------------------------------------

    def authorized(self, chat: Dict[str, Any], sender: Dict[str, Any]) -> bool:
        return str(chat.get("id", "")) == self.chat_id and str(sender.get("id", "")) == self.chat_id

    def handle(self, update: Dict[str, Any]) -> None:
        button = update.get("callback_query")
        message = (button.get("message") if button else update.get("message")) or {}
        chat, sender = message.get("chat") or {}, (button or message).get("from") or {}
        if not self.authorized(chat, sender):
            log.warning("%s no autorizado: chat %s, usuario %s", "Botón" if button else "Mensaje", chat.get("id"), sender.get("id"))
            return
        if button:
            self.on_button(button)
            return
        text = (message.get("text") or "").strip()
        if text.startswith("/"):
            command, _, rest = text.partition(" ")
            self.on_command(command.split("@")[0].lower(), rest.strip())
        elif text:
            self.on_text(text)

    def on_command(self, command: str, text: str) -> None:
        app = self.app
        if command in ("/start", "/ayuda", "/help"):
            app.notify(HELP)
        elif command == "/estado":
            app.notify(app.status_text())
        elif command == "/aprendizaje":
            app.notify(app.learning_text())
        elif command == "/plan":
            self.show_open()
        elif command == "/tema":
            if text:
                self.add_topic(text)
            else:
                self.ask("topic")
        elif command == "/investigar":
            added = app.enqueue("plan")
            app.notify("🔎 Apuntado: hago la investigación y el plan ahora." if added else "🔎 Ya lo tengo en la cola.")
        elif command == "/informe":
            added = app.enqueue("report")
            app.notify("💼 Apuntado: preparo el informe de servicios." if added else "💼 Ya lo tengo en la cola.")
        elif command in ("/cancelar", "/saltar"):
            self.db.set_meta("awaiting", None)
            app.notify("Hecho.")
        else:
            app.notify("No conozco esa orden. /ayuda")

    def show_open(self) -> None:
        """Todo lo abierto y, de lo que depende de ti, su tarjeta con los botones."""
        app = self.app
        items = self.db.proposals(["proposed", "approved", "drafting", "review", "publishing", "merged", "failed"])
        if not items:
            app.notify("No hay nada abierto. /investigar para preparar un plan o /tema para proponerme algo.")
            return
        app.notify("📋 <b>Abierto</b>\n" + "\n".join(
            f"• {esc(p['title'])} · {cards.STATUS_LABEL[p['status']]}" for p in items))
        for p in items:
            if p["status"] == "proposed":
                app.send_proposal(p)
            elif p["status"] == "review":
                app.notify(cards.review_card(p, app.site.own_metadata, app.cfg.dry_run), cards.review_buttons(p))
            elif p["status"] == "publishing":
                app.notify(cards.publishing_card(p), cards.stop_button(p))
            elif p["status"] == "failed":
                app.notify(f"❌ «{esc(p['title'])}»: {esc(p.get('last_error') or 'sin detalle')}", cards.retry_buttons(p))

    # --- botones ------------------------------------------------------------

    def on_button(self, button: Dict[str, Any]) -> None:
        action, _, rest = (button.get("data") or "").partition(":")
        raw_id, _, version = rest.partition(":")
        message_id = (button.get("message") or {}).get("message_id")
        p = self.db.proposal(int(raw_id)) if raw_id.isdigit() else None
        problem = ""
        if action not in VALID_IN or not p:
            problem = "Ese botón ya no vale"
        elif p["status"] not in VALID_IN[action]:
            problem = f"Ya no toca: está {cards.STATUS_LABEL[p['status']]}"
        elif action == "publish" and version != cards.draft_version(p.get("draft")):
            problem = "Ese botón es de un borrador anterior: usa el del último"
        elif action in ("draft", "adjust") and self.article_busy(p):
            problem = "Ya tengo en marcha otra propuesta para ese mismo artículo"
        if problem or not p:
            self.tg.answer(button["id"], problem)
            self.tg.edit_buttons(message_id)
            return
        reply = getattr(self, f"press_{action}")(p)
        self.tg.answer(button["id"])
        if action not in ASKING:
            self.tg.edit_buttons(message_id)
        if reply:
            self.app.notify(*reply)

    def article_busy(self, p: Dict[str, Any]) -> bool:
        """Dos propuestas del mismo artículo compartirían rama: la segunda espera a que se cierre la primera."""
        return any(self.app.branch(other) == self.app.branch(p) and other["id"] != p["id"]
                   for other in self.db.proposals(["approved", "drafting", "review", "publishing", "merged", "failed"]))

    def press_draft(self, p: Dict[str, Any]) -> Any:
        self.approve(p)
        return (f"👍 Apuntado: redacto «{esc(p['title'])}».",)

    def press_adjust(self, p: Dict[str, Any]) -> Any:
        return self.wait_for("adjust", p["id"])

    def press_reject(self, p: Dict[str, Any]) -> Any:
        self.app.update(p, status="rejected")
        self.learn_from(p, approved=False)
        return self.wait_for("reason", p["id"])

    def press_publish(self, p: Dict[str, Any]) -> Any:
        self.app.update(p, status="publishing", publishing_since=None, rebuilds=0)
        self.app.enqueue("publish", p["id"], label=f"publicar «{p['title']}»")
        return (f"🚀 Publico «{esc(p['title'])}»: rehago la rama sobre {esc(self.app.cfg.github_base)} y espero a CI.",
                cards.stop_button(p))

    def press_changes(self, p: Dict[str, Any]) -> Any:
        return self.wait_for("changes", p["id"])

    def press_discard(self, p: Dict[str, Any]) -> Any:
        if p["status"] == "proposed":
            self.learn_from(p, approved=False)
        self.app.enqueue("discard", p["id"], label=f"descartar «{p['title']}»")
        return None

    def press_retry(self, p: Dict[str, Any]) -> Any:
        if p.get("last_action") == "publish":
            return self.press_publish(p)
        self.app.update(p, status="approved")
        self.app.enqueue("draft", p["id"], label=f"reintentar «{p['title']}»")
        return (f"🔁 Reintento «{esc(p['title'])}».",)

    def press_stop(self, p: Dict[str, Any]) -> Any:
        with self.app.merging:  # si se está fusionando ahora mismo, espera a saber cómo acaba
            stopped = self.app.move(p, status="review")
        if not stopped:
            p = self.db.proposal(p["id"]) or p
            return (f"Llego tarde: «{esc(p['title'])}» ya está {cards.STATUS_LABEL[p['status']]}.",)
        self.app.tasks.drop("publish", p["id"])
        return (f"✋ Parado: «{esc(p['title'])}» no se fusiona y vuelve a revisión.", cards.review_buttons(p))

    # --- decisiones ------------------------------------------------------------

    def approve(self, p: Dict[str, Any], **fields: Any) -> None:
        self.app.update(p, status="approved", **fields)
        self.learn_from(p, approved=True)
        self.app.enqueue("draft", p["id"], label=f"redactar «{p['title']}»")

    def learn_from(self, p: Dict[str, Any], approved: bool) -> None:
        for dim in ("category", "intent", "kind"):
            self.db.bump_pref(dim, p[dim], approved=approved)

    def add_topic(self, text: str) -> None:
        self.app.enqueue("topic", text[:2000], label="preparar tu tema")

    def wait_for(self, mode: str, pid: Optional[int] = None) -> Any:
        """Apunta qué respuesta se espera y devuelve la pregunta."""
        self.db.set_meta("awaiting", {"mode": mode, "id": pid, "at": self.app.now().isoformat()})
        return (ASK[mode],)

    def ask(self, mode: str) -> None:
        self.app.notify(*self.wait_for(mode))

    # --- texto libre --------------------------------------------------------

    def awaiting(self) -> Optional[Dict[str, Any]]:
        """La respuesta pendiente, si es reciente: un mensaje de días después seguramente va de otra cosa."""
        waiting: Optional[Dict[str, Any]] = self.db.get_meta("awaiting")
        self.db.set_meta("awaiting", None)
        if not waiting:
            return None
        asked = waiting.get("at")
        if asked and datetime.fromisoformat(asked) < self.app.now() - timedelta(hours=ANSWER_HOURS):
            return None
        return waiting

    def on_text(self, text: str) -> None:
        app = self.app
        waiting = self.awaiting()
        if not waiting:
            app.notify("No estoy esperando ninguna respuesta. Si es una idea para el blog, mándamela así:\n"
                       f"<code>/tema {esc(text[:200])}</code>")
            return
        mode = waiting["mode"]
        if mode == "topic":
            self.add_topic(text)
            return
        p = self.db.proposal(int(waiting["id"]))
        if not p:
            return
        feedback = [*(p.get("feedback") or []), text]
        if mode == "reason":
            app.update(p, rejection=text)
            app.notify("Gracias, lo tendré en cuenta.")
        elif mode == "adjust" and p["status"] in VALID_IN["adjust"]:
            self.approve(p, feedback=feedback)
            app.notify(f"👍 Apuntado: redacto «{esc(p['title'])}» con eso en cuenta.")
        elif mode == "changes" and p["status"] in VALID_IN["changes"]:
            app.update(p, feedback=feedback, status="approved", last_action="draft")
            app.enqueue("draft", p["id"], label=f"rehacer «{p['title']}»")
            app.notify(f"✏️ Rehago «{esc(p['title'])}» con tus cambios.")
        else:
            app.notify(f"«{esc(p['title'])}» ya no espera esa respuesta: está {cards.STATUS_LABEL[p['status']]}.")
