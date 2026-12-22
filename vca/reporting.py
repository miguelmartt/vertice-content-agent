"""Informe mensual de servicios, memoria de aprendizajes y los textos de /estado y /aprendizaje."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Dict, List, Tuple

from . import __version__, cards, learning, research, scheduler, schemas
from .core import Core
from .planning import GSC_ROWS, WINDOW_DAYS
from .telegram import esc
from .util import fmt_num, plural

SIGNAL_LABELS = {
    "bias": "base", "impressions": "impresiones en Google", "opportunity": "posición mejorable (del 4 al 40)",
    "demand": "veces que sale en el autocompletado", "suggest_rank": "puesto en el autocompletado",
    "service_fit": "encaja con un servicio", "uncovered": "tema sin artículo", "ctr_gap": "sale arriba y casi nadie entra",
    "falling": "página que pierde impresiones", "local": "búsqueda local", "commercial": "búsqueda comercial",
    "comparison": "comparación",
}
DIM_LABELS: Dict[str, Tuple[str, Dict[str, str]]] = {
    "category": ("categoría", {}), "intent": ("intención", cards.INTENT_LABEL), "kind": ("tipo", cards.KIND_LABEL)}
VERDICT_ICONS = {"mantener": "🟢", "reforzar": "🟡", "reorientar": "🔁", "revisar": "🔴"}


class Reporting(Core):
    # --- informe mensual --------------------------------------------------------------

    def monthly(self) -> None:
        """Informe y memoria. Si falla lo segundo, al reintentarlo el informe no se manda otra vez."""
        if self.attempt == 1 or not self.db.get_meta("report_sent"):
            self.db.set_meta("report_sent", None)
            self.services_report()
            self.db.set_meta("report_sent", True)
        self.refresh_insights()

    def services_report(self) -> None:
        with self.site.lock():
            self.site.sync()
            site = self.site.load()
        if not site.services:
            self.notify("💼 No conozco tus servicios, así que me salto su informe. En una web con Markdown van en vca.json.")
            return
        rows = self.db.latest_gsc_snapshot()
        if not rows and self.gsc:
            end = self.today() - timedelta(days=2)
            rows = self.gsc.query(end - timedelta(days=WINDOW_DAYS - 1), end, ["query", "page"], row_limit=GSC_ROWS)
        services: Dict[str, Dict[str, Any]] = {
            s["slug"]: {"servicio": s["name"], "impresiones": 0, "clics": 0, "consultas": {}} for s in site.services
        }
        unmatched: Dict[str, int] = {}
        for r in rows:
            slug = research.match_service(r["query"], site)
            if slug:
                bucket = services[slug]
                bucket["impresiones"] += r["impressions"]
                bucket["clics"] += r["clicks"]
                bucket["consultas"][r["query"]] = bucket["consultas"].get(r["query"], 0) + r["impressions"]
            else:
                unmatched[r["query"]] = unmatched.get(r["query"], 0) + r["impressions"]

        def top(queries: Dict[str, int], limit: int) -> List[Dict[str, Any]]:
            ordered = sorted(queries.items(), key=lambda kv: kv[1], reverse=True)
            return [{"consulta": query, "impresiones": count} for query, count in ordered[:limit]]

        context = {
            "servicios": [{"slug": s["slug"], "nombre": s["name"], "grupo": s.get("group", ""), "lead": s.get("lead", "")}
                          for s in site.services],
            "busquedas_por_servicio": {slug: {**b, "consultas": top(b["consultas"], 10)} for slug, b in services.items()},
            "consultas_sin_servicio": top(unmatched, 40),
            "autocompletado": self.db.query("SELECT keyword, suggest_hits, service FROM keywords WHERE suggest_hits > 0 "
                                            "ORDER BY suggest_hits DESC LIMIT 60"),
            "total_impresiones": sum(r["impressions"] for r in rows),
        }
        report = self.llm.run("report", schemas.load_prompt("report", **self.profile()),
                              json.dumps(context, ensure_ascii=False, indent=1), schemas.REPORT, self.cfg.model_plan)
        lines = ["💼 <b>Informe mensual de servicios</b>", esc(report.get("summary", ""))]
        for s in report.get("services", []):
            lines.append(f"\n{VERDICT_ICONS.get(s['verdict'], '•')} <b>{esc(s['slug'])}</b> · {esc(s['verdict'])}")
            lines.append(f"{esc(s['evidence'])}\n→ {esc(s['suggestion'])}")
        if report.get("gaps"):
            lines.append("\n<b>Huecos sin servicio</b>")
            lines += [f"• {esc(g['topic'])}: {esc(g['evidence'])} → {esc(g['suggestion'])}" for g in report["gaps"]]
        self.notify("\n".join(lines))

    def refresh_insights(self) -> None:
        outcomes = self.db.outcomes()
        decisions = self.db.recent_decisions(40)
        if not outcomes and len(decisions) < 3:
            self.notify("🧠 Aún no hay datos suficientes para sacar aprendizajes: sigo midiendo.")
            return
        context = {
            "resultados": outcomes,
            "decisiones": decisions,
            "pesos": learning.describe_weights(learning.merged_weights(self.db.weights())),
            "memoria_anterior": self.db.latest_insight(),
        }
        result = self.llm.run("insights", schemas.load_prompt("insights", **self.profile()),
                              json.dumps(context, ensure_ascii=False, indent=1, default=str),
                              schemas.INSIGHTS, self.cfg.model_plan)
        memo = [str(m).strip() for m in result.get("memo", []) if str(m).strip()][:8]
        if memo:
            self.db.add_insight(self.now(), memo)
            self.notify("🧠 <b>Lo que he aprendido</b>\n" + "\n".join(f"• {esc(m)}" for m in memo))

    # --- estado ---------------------------------------------------------------------------

    def schedules(self) -> Dict[str, str]:
        return {"plan": self.cfg.plan_schedule, "learn": self.cfg.learn_schedule, "report": self.cfg.report_schedule}

    def status_text(self) -> str:
        counts = self.db.status_counts()
        lines = [f"📊 <b>Estado</b> · v{__version__}"]
        lines += [f"• {cards.status_count(key, counts[key])}" for key in cards.STATUS_LABEL if counts.get(key)]
        if not counts:
            lines.append("• sin propuestas todavía; usa /investigar")
        if self.busy:
            lines.append(f"Ahora mismo: {esc(self.busy)}")
        waiting = [t.label for t in self.tasks.pending() if t.label != self.busy]
        if waiting:
            lines.append(f"En cola: {esc(', '.join(waiting))}")
        for name, label in (("plan", "Plan"), ("learn", "Repaso diario"), ("report", "Informe")):
            job = self.db.job(name) or {}
            following = scheduler.next_due(scheduler.parse(self.schedules()[name]), self.now())
            line = f"{label}: el próximo, el {following.strftime('%d-%m a las %H:%M')}"
            if job.get("ok") is not None:  # si no, solo está programado o se está haciendo ahora
                line += f"; el último, el {job['last_run'][8:10]}-{job['last_run'][5:7]} {'✅' if job['ok'] else '❌'}"
            lines.append(line)
        usage = self.db.llm_usage((self.today() - timedelta(days=30)).isoformat())
        lines.append(f"Claude: {self.llm.calls_left_today()} llamadas disponibles hoy. En 30 días, "
                     f"{plural(usage['calls'], 'llamada', 'llamadas')} (≈{fmt_num(usage['cost'], 2)} $ a precio de API; "
                     "con la suscripción no se paga aparte)")
        expires = self.db.get_meta("github_token_expires")
        if expires:
            lines.append(f"El token de GitHub caduca el {expires[8:10]}-{expires[5:7]}-{expires[:4]}")
        return "\n".join(lines)

    def learning_text(self) -> str:
        weights = learning.describe_weights(learning.merged_weights(self.db.weights()))
        lines = ["🧠 <b>Aprendizaje</b>", "Pesos de las señales (más alto, más cuenta):"]
        lines += [f"• {esc(SIGNAL_LABELS.get(k, k))}: {fmt_num(v, 2)}" for k, v in weights.items()]
        prefs = self.db.prefs()
        if prefs:
            lines.append("Tus decisiones (aprobadas / descartadas):")
            for (dim, value), (approved, rejected) in sorted(prefs.items()):
                name, values = DIM_LABELS.get(dim, (dim, {}))
                lines.append(f"• {esc(name)} «{esc(values.get(value, value))}»: {approved} / {rejected}")
        memo = self.db.latest_insight()
        if memo:
            lines.append("Memoria:")
            lines += [f"• {esc(m)}" for m in memo]
        return "\n".join(lines)
