"""Lo que pasa después de publicar: indexación, mediciones y aprendizaje. Y el mantenimiento de cada día."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict

from . import cards, http, learning
from .planning import Planning
from .publishing import Publishing
from .telegram import esc
from .util import fmt_num, plural

log = logging.getLogger("vca")

FIRST_INDEX_CHECK = 3
UNKNOWN_ALERT_DAYS = 7       # Google ni ha pasado por la página
INDEX_ALERT_DAYS = 14        # Ha pasado y no la quiere
REMIND_AGAIN_DAYS = 7
TOKEN_WARNING_DAYS = 14


class Measuring(Planning, Publishing):
    def learn_daily(self) -> None:
        self.maintain()
        self.remind()
        self.check_token()
        if self.gsc:
            self.for_each(self.db.proposals(["live"]), self.follow)

    # --- mantenimiento -------------------------------------------------------------

    def maintain(self) -> None:
        """Copia de seguridad de la base de datos y limpieza de lo que crece solo."""
        if self.cfg.backups:
            self.db.backup(self.db.backup_dir / f"vca-{self.today().isoformat()}.sqlite3")
            self.db.rotate_backups(self.cfg.backups)
        self.db.prune(self.now())

    def remind(self) -> None:
        """Recuerda lo que espera al dueño: propuestas sin decidir, borradores sin revisar y despliegues pendientes."""
        if not self.cfg.remind_days or self.cfg.dry_run:
            return
        now = self.now()

        def waiting(p: Dict[str, Any], days: int, since: str) -> int:
            """Días que lleva esperando, o 0 si todavía no toca recordarlo."""
            reminded = p.get("reminded_at")
            if reminded and datetime.fromisoformat(reminded) > now - timedelta(days=REMIND_AGAIN_DAYS):
                return 0
            elapsed = (now - datetime.fromisoformat(p[since] or p["updated"])).days
            return elapsed if elapsed >= days else 0

        undecided = [p for p in self.db.proposals(["proposed"])
                     if not p.get("reminded_at") and waiting(p, self.cfg.remind_days, "created")]
        for p in undecided:
            self.db.mark_reminded(p["id"], now)
        if undecided:
            self.notify("🔔 Te quedan propuestas por decidir (caducan con el próximo plan):\n"
                        + "\n".join(f"• {esc(p['title'])}" for p in undecided) + "\n/plan para verlas con sus botones.")
        for p in self.db.proposals(["review", "failed"]):
            days = waiting(p, self.cfg.remind_days, "updated")
            if days:
                self.db.mark_reminded(p["id"], now)
                failed = p["status"] == "failed"
                link = f" {cards.pr_link(p)}" if p.get("pr_url") else ""
                text = "sigue con error" if failed else "espera a que lo revises"
                self.notify(f"🔔 «{esc(p['title'])}» {text} desde hace {plural(days, 'día', 'días')}.{link}",
                            cards.retry_buttons(p) if failed else cards.review_buttons(p))
        for p in self.db.proposals(["merged"]):
            days = waiting(p, 1, "merged_at")
            # Si lo has reescrito en la rama principal antes de desplegar, hay que buscar esa versión.
            if days and not self.check_live(self.refresh_probe(p)):
                self.db.mark_reminded(p["id"], now)
                deploy = f"\nPara desplegar: <code>{esc(self.cfg.deploy_command)}</code>" if self.cfg.deploy_command else ""
                self.notify(f"🔔 «{esc(p['title'])}» lleva {plural(days, 'día', 'días')} fusionado y todavía no lo veo en "
                            f"{esc(self.page_url(p))}.{deploy}")

    def check_token(self) -> None:
        """Avisa con dos semanas de margen de que el token de GitHub caduca."""
        if not self.cfg.github_token or self.cfg.dry_run:
            return
        try:
            expires = self.github.token_expires()
        except http.HttpError as exc:
            log.warning("No puedo leer cuándo caduca el token de GitHub: %s", exc)
            return
        self.db.set_meta("github_token_expires", expires.isoformat() if expires else None)
        left = (expires - self.today()).days if expires else TOKEN_WARNING_DAYS
        warned = self.db.get_meta("github_token_warned")
        recent = warned and date.fromisoformat(warned) > self.today() - timedelta(days=REMIND_AGAIN_DAYS)
        if left < TOKEN_WARNING_DAYS and not recent:
            self.db.set_meta("github_token_warned", self.today().isoformat())
            self.notify(f"🔑 El token de GitHub caduca en {plural(max(left, 0), 'día', 'días')}. Genera otro con los mismos "
                        "permisos, cámbialo en VCA_GITHUB_TOKEN y reinicia el servicio.")

    # --- seguimiento de cada artículo ---------------------------------------------------

    def follow(self, p: Dict[str, Any]) -> None:
        live = date.fromisoformat(p["live_at"][:10])
        age = (self.today() - live).days
        if not p.get("indexed_at") and age >= FIRST_INDEX_CHECK and (age == FIRST_INDEX_CHECK or age % 7 == 0):
            self.check_index(p, age)
        for day in learning.MILESTONES:
            if age >= day + learning.GSC_LAG_DAYS and not self.db.has_outcome(p["id"], day):
                self.measure(p, live, day)

    def check_index(self, p: Dict[str, Any], age: int) -> None:
        result = self.inspect(self.page_path(p))
        title, alerted = esc(p["title"]), int(p.get("index_alerted") or 0)
        if result["verdict"] == "PASS":
            self.update(p, indexed_at=self.now().isoformat())
            self.notify(f"✅ Google ya tiene indexado «{title}» ({plural(age, 'día', 'días')} después de publicarlo).")
        elif not result["last_crawl"] and age >= UNKNOWN_ALERT_DAYS and not alerted:
            self.update(p, index_alerted=1)
            self.notify(f"⚠️ Google todavía no ha pasado por «{title}», {plural(age, 'día', 'días')} después de publicarlo. "
                        f"Pídeselo en Search Console → Inspeccionar URL → Solicitar indexación: {self.page_url(p)}")
        elif result["last_crawl"] and age >= INDEX_ALERT_DAYS and alerted < 2:
            self.update(p, index_alerted=2)
            self.notify(f"⚠️ Google ha visto «{title}», pero {plural(age, 'día', 'días')} después no lo tiene indexado "
                        f"({esc(result['coverage'] or 'sin más detalle')}). Suele ser señal de que no le ve valor suficiente: "
                        "lo tendré en cuenta al aprender.")

    def measure(self, p: Dict[str, Any], live: date, day: int) -> None:
        gsc, url = self.require_gsc(), self.page_url(p)
        after = gsc.page_totals(url, live, live + timedelta(days=day - 1))
        baseline = None
        if p["kind"] == "improve":
            before = gsc.page_totals(url, live - timedelta(days=day), live - timedelta(days=1))
            baseline = before["impressions"]
            result = learning.improve_score(before["impressions"], after["impressions"], before["clicks"], after["clicks"])
        else:
            result = learning.outcome_score(after["impressions"], after["clicks"], after["position"])
        self.db.add_outcome(p["id"], day, self.now(), after["impressions"], after["clicks"], after["position"], baseline, result)
        factor = learning.UPDATE_FACTOR.get(day, 0.0)
        if factor and p.get("features"):
            old = learning.merged_weights(self.db.weights())
            new = learning.update_weights(old, p["features"], result, factor)
            self.db.set_weights(new)
            self.db.log_event(self.now(), "weights", {"proposal": p["id"], "day": day, "target": result, "before": old, "after": new})
        if day == learning.MILESTONES[-1]:
            self.update(p, status="measured")
        position = fmt_num(after["position"], 1) if after["position"] else "—"
        extra = f" (antes: {fmt_num(baseline)})" if baseline is not None else ""
        self.notify(
            f"📈 «{esc(p['title'])}» a los {day} días: {plural(after['impressions'], 'impresión', 'impresiones')}{extra}, "
            f"{plural(after['clicks'], 'clic', 'clics')}, posición {position}. "
            f"Predije {fmt_num(p['predicted'] or 0, 2)}; resultado {fmt_num(result, 2)}."
        )
