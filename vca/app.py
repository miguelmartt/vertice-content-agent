"""El agente completo y su bucle: programa los trabajos, los ejecuta de uno en uno y atiende a Telegram."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import Callable, List

from . import __version__
from .bot import COMMANDS, Bot
from .config import Config
from .core import LABELS, WORKS_IN
from .measuring import Measuring
from .reporting import Reporting
from .scheduler import is_due, parse
from .telegram import esc
from .writing import Writing

log = logging.getLogger("vca")

TICK_SECONDS = 30
HEARTBEAT_SECONDS = 300


class App(Measuring, Writing, Reporting):
    def __init__(self, cfg: Config):
        super().__init__(cfg)
        self.actions = {
            "plan": self.plan_week, "topic": self.propose_topic, "learn": self.learn_daily, "report": self.monthly,
            "draft": self.draft, "publish": self.publish, "discard": self.discard,
            "ci": self.ci_watch, "live": self.watch,
        }

    # --- bucle del servicio ----------------------------------------------------------

    def run_forever(self) -> bool:
        """Bucle del servicio. Devuelve False si un hilo ha muerto, para que systemd lo reinicie."""
        bot = Bot(self)
        threads = [
            threading.Thread(target=self.run_thread, args=(loop,), name=name, daemon=True)
            for name, loop in (("worker", self.worker_loop), ("telegram", bot.poll_forever))
        ]
        jobs = {name: parse(spec) for name, spec in {**self.schedules(), "ci": "every 2m", "live": "every 15m"}.items()}
        self.greet(self.resume())
        for thread in threads:
            thread.start()
        log.info("vertice-content-agent %s en marcha", __version__)
        while not self.stop.is_set():
            dead = [t.name for t in threads if not t.is_alive()]
            if dead and self.cfg.telegram_token:
                log.error("Hilos parados: %s. Salgo para que systemd me reinicie", ", ".join(dead))
                self.stop.set()
                return False
            self.db.set_meta("heartbeat", self.now().isoformat())
            for name, schedule in jobs.items():
                job = self.db.job(name)
                last = datetime.fromisoformat(job["last_run"]) if job and job.get("last_run") else None
                if last is None and schedule.kind != "interval":
                    self.db.set_job(name, self.now())
                elif is_due(schedule, self.now(), last):
                    self.db.set_job(name, self.now())
                    self.enqueue(name)
            self.flush_outbox()
            self.stop.wait(TICK_SECONDS)
        self.db.set_meta("heartbeat", None)
        log.info("Parando")
        return True

    def run_thread(self, loop: Callable[[], None]) -> None:
        try:
            loop()
        finally:
            self.db.close()  # cada hilo tiene su conexión

    def worker_loop(self) -> None:
        while not self.stop.is_set():
            try:
                task = self.tasks.next()
                if task:
                    self.run_task(task)
                else:
                    self.wake.wait(5)  # de vez en cuando mira la tabla: la línea de órdenes también deja trabajos
                    self.wake.clear()
            except Exception:
                log.exception("Fallo inesperado del trabajador")
                self.stop.wait(5)

    def running_elsewhere(self) -> bool:
        """Si el servicio está en marcha: entonces la línea de órdenes le deja el trabajo en la cola."""
        beat = self.db.get_meta("heartbeat")
        return bool(beat) and datetime.fromisoformat(beat) > self.now() - timedelta(seconds=HEARTBEAT_SECONDS)

    # --- arranque -----------------------------------------------------------------------

    def resume(self) -> List[str]:
        """Retoma lo que quedó a medias al parar el servicio. Devuelve lo que se retoma."""
        _, dropped = self.tasks.recover()
        for task in dropped:
            error = "El servicio se ha parado varias veces a mitad de este trabajo, así que no lo repito más"
            log.error("%s: %s", task.label, error)
            p = self.working(task.action, task.args[0]) if task.action in WORKS_IN else None
            if p:
                self.fail(p, error)
            elif task.action not in WORKS_IN:
                self.notify(f"⚠️ {esc(task.label)}: {error}.")
        # Propuestas en marcha sin nada en la cola: la 0.2.0 la guardaba en memoria.
        queued = [(task.action, task.args[0]) for task in self.tasks.pending() if task.action in WORKS_IN]
        for p in self.db.proposals(WORKS_IN["draft"]):
            if ("draft", p["id"]) not in queued:
                self.enqueue("draft", p["id"], label=f"redactar «{p['title']}»")
        for p in self.db.proposals(WORKS_IN["publish"]):
            if ("publish", p["id"]) not in queued and not p["publishing_since"]:
                self.enqueue("publish", p["id"], label=f"publicar «{p['title']}»")
        return [task.label for task in self.tasks.pending() if task.label not in LABELS.values()]

    def greet(self, resumed: List[str]) -> None:
        try:
            self.tg.set_commands(COMMANDS)
        except Exception as exc:
            log.warning("No he podido registrar el menú de órdenes: %s", exc)
        text = f"🟢 Agente de contenido {__version__} en marcha. /ayuda para ver qué puedo hacer."
        if resumed:
            text += "\nRetomo lo que quedó pendiente: " + esc("; ".join(resumed)) + "."
        self.notify(text)
