"""Lo que comparten todas las partes del agente: conexiones, reloj, cola de trabajos y avisos."""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, Optional

from . import cards, http
from .config import Config
from .db import DB
from .github import GitHub
from .gsc import SearchConsole
from .llm import LLM
from .sites import build_site
from .tasks import MAX_ATTEMPTS, Task, TaskQueue
from .telegram import Telegram, esc
from .util import fmt_delay, is_transient
from .util import now as tz_now

log = logging.getLogger("vca")

# Trabajos que se repiten cada pocos minutos: no hace falta reintentarlos ni contarlos en el registro.
PERIODIC = ("ci", "live")
SCHEDULED = ("plan", "learn", "report", *PERIODIC)
LABELS = {"plan": "investigación y plan", "learn": "repaso diario", "report": "informe mensual",
          "ci": "mirar la CI", "live": "mirar producción"}
SAME_ALERT_HOURS = 6
# En qué estados tiene que estar una propuesta para que siga tocando su trabajo.
WORKS_IN = {"draft": ("approved", "drafting"), "publish": ("publishing",)}


class PartialError(Exception):
    """Ha fallado parte de un trabajo; el resto está hecho."""

    def __init__(self, message: str, transient: bool):
        super().__init__(message)
        self.transient = transient


class Core:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.db = DB(cfg.db_path)
        self.db.init()
        self.tg = Telegram(cfg.telegram_token, cfg.telegram_chat_id, dry_run=not cfg.telegram_token)
        self.gsc: Optional[SearchConsole] = None
        if not cfg.missing("gsc"):
            self.gsc = SearchConsole(cfg.gsc_client_id, cfg.gsc_client_secret, cfg.gsc_refresh_token, cfg.gsc_site)
        self.github = GitHub(cfg.github_token, cfg.github_repo)
        self.site = build_site(cfg)
        self.llm = LLM(cfg.claude_bin, cfg.sandbox_dir, self.db, cfg.timezone,
                       cfg.llm_max_calls_per_day, cfg.llm_timeout)
        self.tasks = TaskQueue(self.db)
        self.actions: Dict[str, Callable[..., None]] = {}
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.busy: Optional[str] = None
        self.attempt = 1  # del trabajo en marcha
        self.merging = threading.Lock()  # mientras GitHub fusiona, «No lo publiques» espera a saber cómo acaba
        self._outbox_lock = threading.Lock()

    # --- utilidades ---------------------------------------------------------

    def now(self) -> datetime:
        return tz_now(self.cfg.timezone)

    def today(self) -> date:
        return self.now().date()

    def url(self, path: str) -> str:
        return self.cfg.site_url + path

    def page_path(self, p: Dict[str, Any]) -> str:
        """Ruta pública del artículo de una propuesta."""
        day = (p.get("merged_at") or self.today().isoformat())[:10]
        category = (p.get("draft") or p).get("category") or ""
        return str(p.get("page") or self.site.article_path(p["slug"], day, category))

    def page_url(self, p: Dict[str, Any]) -> str:
        return self.url(self.page_path(p))

    def profile(self) -> Dict[str, str]:
        """Quién escribe el blog, para los prompts."""
        return {"brand": self.cfg.brand, "site_url": self.cfg.site_url,
                "owner": self.cfg.owner, "author": self.cfg.author}

    def require_gsc(self) -> SearchConsole:
        if not self.gsc:
            raise RuntimeError("Search Console no está configurado (VCA_GSC_*)")
        return self.gsc

    def update(self, p: Dict[str, Any], **fields: Any) -> Dict[str, Any]:
        """Guarda cambios de una propuesta y la devuelve al día."""
        fields = self._changes(p, fields)
        self.db.update_proposal(p["id"], self.now(), **fields)
        return {**p, **fields}

    def move(self, p: Dict[str, Any], **fields: Any) -> Optional[Dict[str, Any]]:
        """Como `update`, pero solo si la propuesta sigue en el estado en que se leyó; si no, devuelve None.

        El trabajador tarda, y entretanto has podido pararla desde Telegram: entonces manda lo que has decidido tú.
        """
        fields = self._changes(p, fields)
        return {**p, **fields} if self.db.update_proposal(p["id"], self.now(), only_in=p["status"], **fields) else None

    @staticmethod
    def _changes(p: Dict[str, Any], fields: Dict[str, Any]) -> Dict[str, Any]:
        """Los recordatorios cuentan desde que la propuesta entra en cada estado."""
        moves = fields.get("status", p["status"]) != p["status"]
        return {"reminded_at": None, **fields} if moves else fields

    def for_each(self, items: Iterable[Dict[str, Any]], action: Callable[[Dict[str, Any]], Any]) -> None:
        """Hace algo con cada propuesta. Que falle una no deja sin atender a las demás: el error sale al final."""
        failed = []
        for p in items:
            try:
                action(p)
            except Exception as exc:
                log.warning("Fallo con #%s %s: %s", p["id"], p["slug"], exc)
                failed.append((p, exc))
        if failed:
            raise PartialError("; ".join(f"«{p['title']}»: {exc}" for p, exc in failed),
                               transient=all(is_transient(exc) for _, exc in failed))

    # --- avisos por Telegram --------------------------------------------------

    def notify(self, text: str, buttons: Optional[cards.Buttons] = None) -> None:
        """Manda un mensaje. Si Telegram no responde, lo guarda y sale en cuanto vuelva: no se pierde
        ningún aviso ni se cae el trabajo que lo manda."""
        self._deliver(text, buttons)

    def announce(self, text: str) -> None:
        """Avisa de que empieza un trabajo largo; en los reintentos ya no hace falta."""
        if self.attempt == 1:
            self.notify(text)

    def notify_file(self, filename: str, content: bytes, caption: str) -> None:
        self._deliver(caption, None, filename, content)

    def _deliver(self, text: str, buttons: Optional[cards.Buttons], filename: Optional[str] = None,
                 content: Optional[bytes] = None) -> None:
        with self._outbox_lock:
            if not self._flush() or not self._send(text, buttons, filename, content):
                self.db.outbox_add(self.now(), text, buttons, filename, content)

    def flush_outbox(self) -> None:
        with self._outbox_lock:
            self._flush()

    def _flush(self) -> bool:
        """Manda lo pendiente, en orden. Devuelve si no queda nada."""
        for message in self.db.outbox():
            if not self._send(message["text"], message["buttons"], message["filename"], message["content"]):
                return False
            self.db.outbox_remove(message["id"])
        return True

    def _send(self, text: str, buttons: Any, filename: Optional[str], content: Optional[bytes]) -> bool:
        """Devuelve False si merece la pena volver a intentarlo más tarde."""
        try:
            if filename:
                self.tg.send_document(filename, content or b"", text)
            else:
                self.tg.send(text, buttons)
        except Exception as exc:
            if is_transient(exc):
                log.warning("Telegram no responde, guardo el aviso: %s", exc)
                return False
            log.error("Telegram ha rechazado un aviso y no lo repito: %s", exc)
        return True

    # --- cola de trabajos -------------------------------------------------------

    def enqueue(self, action: str, *args: Any, label: str = "") -> bool:
        """Pone un trabajo en la cola. Devuelve False si ya había uno igual esperando."""
        label = label or LABELS.get(action, action)
        added = self.tasks.put(action, *args, label=label)
        if action not in PERIODIC:
            log.info("En cola: %s", label)
        self.wake.set()
        return added

    def run_task(self, task: Task) -> None:
        """Ejecuta un trabajo. El servicio no se cae por un fallo: lo reintenta si es pasajero y, si no, avisa."""
        self.busy, self.attempt = task.label, task.attempts
        started = self.now()
        try:
            self.actions[task.action](*task.args)
        except Exception as exc:
            if task.action not in PERIODIC or not is_transient(exc):
                log.exception("Error en %s", task.label)
            self.on_error(task, exc, started)
        else:
            self.tasks.done(task)
            if task.action in SCHEDULED:
                self.db.set_job(task.action, started, ok=True)
        finally:
            self.busy, self.attempt = None, 1

    def on_error(self, task: Task, exc: Exception, started: datetime) -> None:
        error = http.redact(str(exc) or type(exc).__name__)[:800]
        self.db.log_event(self.now(), "error", {"task": task.label, "error": error})
        p = self.working(task.action, task.args[0]) if task.action in WORKS_IN else None
        if task.action in WORKS_IN and not p:  # la has parado mientras fallaba: ni se repite ni hay de qué avisar
            self.tasks.done(task)
            return
        if task.action in SCHEDULED:
            self.db.set_job(task.action, started, ok=False, error=error)
        if is_transient(exc) and task.action not in PERIODIC and task.attempts < MAX_ATTEMPTS:
            delay = self.tasks.retry(task, getattr(exc, "retry_after", 0))
            if task.attempts == 1:
                self.notify(f"⏳ {esc(task.label)}: {esc(error)}\nLo reintento solo dentro de {fmt_delay(delay)}.")
            return
        self.tasks.done(task)
        if p:
            self.fail(p, error)
        elif task.action not in PERIODIC or (not is_transient(exc) and self.first_alert(task.action, error)):
            self.notify(f"⚠️ Error en <b>{esc(task.label)}</b>: {esc(error)}")

    def first_alert(self, name: str, text: str) -> bool:
        """Si no se ha avisado de lo mismo en las últimas horas."""
        key, now = f"alert_{name}", self.now()
        last = self.db.get_meta(key) or {}
        if last.get("text") == text and datetime.fromisoformat(last["at"]) > now - timedelta(hours=SAME_ALERT_HOURS):
            return False
        self.db.set_meta(key, {"text": text, "at": now.isoformat()})
        return True

    def working(self, action: str, pid: int) -> Optional[Dict[str, Any]]:
        """La propuesta, si todavía toca hacer ese trabajo con ella: puedes haberla parado desde Telegram."""
        p = self.db.proposal(pid)
        return p if p and p["status"] in WORKS_IN[action] else None

    def fail(self, p: Dict[str, Any], error: str) -> None:
        """Deja la propuesta en error, con botones para reintentar, cambiar o descartar, si no la has parado antes."""
        failed = self.move(p, status="failed", last_error=error[:1000])
        if failed:
            self.notify(f"❌ «{esc(p['title'])}»: {esc(error[:1500])}", cards.retry_buttons(failed))
