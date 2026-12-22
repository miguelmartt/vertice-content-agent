"""Plan semanal: investiga qué se busca, decide con Claude qué merece la pena y lo propone por Telegram."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import cards, http, learning, research, schemas, signals
from .core import Core
from .db import OPEN_STATUSES
from .sites import SiteData
from .suggest import Suggest, Suggestion
from .telegram import esc
from .util import collapse, days_ago, fmt_num, jaccard, normalize, plural, same_topic, slugify, stems

log = logging.getLogger("vca")

WINDOW_DAYS = 90
TREND_DAYS = 28
GSC_ROWS = 5000
EXPIRE_DAYS = 6              # el plan es semanal: lo que no se ha decidido caduca con el siguiente
RECHECK_INDEXED_DAYS = 28    # la inspección de URL tiene cupo: lo indexado se mira de mes en mes
RECHECK_PENDING_DAYS = 6
MAX_INSPECTIONS = 50
IN_PROGRESS = (*OPEN_STATUSES, "merged")
PUBLISHED = ("live", "measured")
DECIDED = {"rejected": "la descartaste", "discarded": "descartaste el borrador", "expired": "no la decidiste"}


@dataclass
class Findings:
    """Todo lo que sale de una investigación."""

    site: SiteData
    start: date
    end: date
    rows: List[Dict[str, Any]]                    # Search Console por consulta y página
    pages: Dict[str, signals.PageStats]           # totales por página (incluyen las consultas que Google oculta)
    falling: Dict[str, Tuple[int, int]]           # páginas que caen: ruta → impresiones antes y ahora
    suggestions: Dict[str, Suggestion]
    requests: int
    blocked: bool                                 # Google ha frenado el autocompletado
    candidates: List[research.Candidate]


class Planning(Core):
    # --- investigación ----------------------------------------------------------

    def load_site(self) -> SiteData:
        """Lo publicado ahora mismo y, de cada artículo, lo que una mejora rompería."""
        with self.site.lock():
            self.site.sync()
            site = self.site.load()
            for post in site.posts:
                post["unsupported"] = self.site.unsupported(post)
        return site

    def investigate(self) -> Findings:
        gsc = self.require_gsc()
        site = self.load_site()
        end = self.today() - timedelta(days=2)
        start = end - timedelta(days=WINDOW_DAYS - 1)
        rows = gsc.query(start, end, ["query", "page"], row_limit=GSC_ROWS)
        self.db.save_gsc_snapshot(end.isoformat(), rows)
        falling = signals.falling(self.page_stats(end, TREND_DAYS), self.page_stats(end - timedelta(days=TREND_DAYS), TREND_DAYS))

        seeds = research.seeds_from(site, research.aggregate_gsc(rows), self.cfg.seeds)
        suggestions, requests, blocked = self.autocomplete(seeds)
        candidates = self.candidates(rows, suggestions, site, falling)
        self.db.save_keywords(end.isoformat(), [c.as_row() for c in candidates[:500]])
        return Findings(site, start, end, rows, self.page_stats(end, WINDOW_DAYS), falling,
                        suggestions, requests, blocked, candidates)

    def page_stats(self, end: date, days: int) -> Dict[str, signals.PageStats]:
        return signals.by_page(self.require_gsc().query(end - timedelta(days=days - 1), end, ["page"], row_limit=1000))

    def autocomplete(self, seeds: List[str]) -> Tuple[Dict[str, Suggestion], int, bool]:
        """Sugerencias de Google. Si el plan se repite el mismo día, valen las de antes: tarda y Google limita."""
        key = (self.today(), tuple(seeds))
        if self._suggestions is None or self._suggestions[0] != key:
            cfg = self.cfg
            suggest = Suggest(cfg.suggest_lang, cfg.suggest_country, cfg.suggest_delay, cfg.suggest_max_requests)
            found = suggest.expand(seeds, extra_suffixes=cfg.local_areas[:1])
            self._suggestions = (key, (found, suggest.requests, suggest.blocked))
        return self._suggestions[1]

    _suggestions: Optional[Tuple[Any, Tuple[Dict[str, Suggestion], int, bool]]] = None

    def candidates(self, rows: List[Dict[str, Any]], suggestions: Dict[str, Suggestion], site: SiteData,
                   falling: Dict[str, Tuple[int, int]]) -> List[research.Candidate]:
        return research.build_candidates(rows, suggestions, site, learning.merged_weights(self.db.weights()),
                                         self.db.prefs(), self.cfg.local_areas, falling)

    def audit_index(self, site: SiteData) -> Dict[str, Dict[str, Any]]:
        """Qué ha hecho Google con cada artículo, por ruta. Solo vuelve a preguntar por lo que ya toca revisar."""
        known, now = self.db.index_status(), self.now()
        pending = []
        for post in site.posts:
            last = known.get(post["path"])
            days = RECHECK_INDEXED_DAYS if last and last["verdict"] == "PASS" else RECHECK_PENDING_DAYS
            if not last or datetime.fromisoformat(last["checked"]) < now - timedelta(days=days):
                pending.append(post["path"])
        for path in pending[:MAX_INSPECTIONS]:
            try:
                self.inspect(path)
            except http.HttpError as exc:
                log.warning("Dejo de mirar la indexación: %s", exc)  # sin cupo o sin permiso: el plan sigue sin esto
                break
        known = self.db.index_status()
        return {post["path"]: known[post["path"]] for post in site.posts if post["path"] in known}

    def inspect(self, path: str) -> Dict[str, Any]:
        result = self.require_gsc().inspect(self.url(path))
        self.db.save_index(path, self.now(), result["verdict"], result["coverage"], result["last_crawl"])
        return result

    # --- plan semanal -------------------------------------------------------------

    def plan_week(self) -> None:
        self.announce("🔎 Empiezo la investigación: Search Console y autocompletado de Google. Tardo unos minutos.")
        found = self.investigate()
        index = self.audit_index(found.site)
        result = self.llm.run(
            "plan", schemas.load_prompt("plan", **self.profile()),
            json.dumps(self.plan_context(found, index), ensure_ascii=False, indent=1),
            schemas.plan(found.site.categories), self.cfg.model_plan)
        expired = self.expire_old()
        stored = self.accept_proposals(result.get("proposals") or [], found.site)
        self.db.log_event(self.now(), "plan", {"proposals": [p["id"] for p in stored], "candidates": len(found.candidates)})
        self.notify(self.plan_summary(found, index, expired, stored, str(result.get("service_notes") or "").strip()))
        for p in stored:
            self.send_proposal(p)

    def expire_old(self) -> List[Dict[str, Any]]:
        limit = self.now() - timedelta(days=EXPIRE_DAYS)
        old = [p for p in self.db.proposals(["proposed"]) if datetime.fromisoformat(p["created"]) < limit]
        for p in old:
            self.update(p, status="expired")
        return old

    def plan_summary(self, found: Findings, index: Dict[str, Dict[str, Any]], expired: List[Dict[str, Any]],
                     stored: List[Dict[str, Any]], service_notes: str) -> str:
        impressions = sum(page.impressions for page in found.pages.values())
        clicks = sum(page.clicks for page in found.pages.values())
        lines = [
            f"📋 <b>Plan de la semana</b> ({self.today().strftime('%d-%m-%Y')})",
            f"Search Console, {WINDOW_DAYS} días: {fmt_num(impressions)} impresiones y {plural(clicks, 'clic', 'clics')}.",
            f"Autocompletado: {plural(found.requests, 'consulta', 'consultas')} y "
            f"{plural(len(found.suggestions), 'sugerencia', 'sugerencias')}"
            + (" (Google me ha frenado: sigo la semana que viene)." if found.blocked else "."),
        ]
        if index:
            missing = [found.site.slug_at(path) for path, status in index.items() if status["verdict"] != "PASS"]
            lines.append(f"Google tiene indexados {len(index) - len(missing)} de {plural(len(index), 'artículo', 'artículos')}"
                         + (f". Fuera: {esc(', '.join(missing[:6]))}{'…' if len(missing) > 6 else ''}." if missing else "."))
        falling = [(found.site.slug_at(path), change) for path, change in found.falling.items() if found.site.slug_at(path)]
        if falling:
            lines.append("📉 En caída: " + "; ".join(
                f"{esc(slug)} ({fmt_num(before)} → {fmt_num(now)} impr. en {TREND_DAYS} días)" for slug, (before, now) in falling[:4]) + ".")
        memo = self.db.latest_insight()
        if memo:
            lines.append(f"🧠 Lo que tengo en cuenta: {esc(memo[0])}")
        if service_notes:
            lines.append(f"💼 Servicios: {esc(service_notes)}")
        if expired:
            lines.append("⌛ Caducan sin respuesta: " + "; ".join(f"«{esc(p['title'])}»" for p in expired)
                         + ". Si alguna te interesa, su botón «Redactar» sigue funcionando.")
        lines.append(f"{'Va' if len(stored) == 1 else 'Van'} {plural(len(stored), 'propuesta', 'propuestas')}:" if stored
                     else "Esta semana no tengo ninguna propuesta que merezca la pena.")
        return "\n".join(lines)

    def send_proposal(self, p: Dict[str, Any]) -> None:
        kw = self.find_keyword(p["target_keyword"])
        self.notify(cards.proposal_card(p, kw, self.page_url(p)), cards.proposal_buttons(p["id"]))

    # --- contexto para Claude --------------------------------------------------------

    def plan_context(self, found: Findings, index: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        site = found.site
        return {
            **self.common_context(site, self.cfg.proposals_per_week),
            "ventana_search_console": f"{found.start.isoformat()} a {found.end.isoformat()}",
            "articulos": [self.article_context(post, site, found, index) for post in site.posts],
            "articulos_que_compiten_por_la_misma_busqueda": signals.rivals(found.rows, site.slug_at)[:10],
            "candidatas": [self.candidate_context(c) for c in found.candidates[:40]],
        }

    def common_context(self, site: SiteData, count: int) -> Dict[str, Any]:
        return {
            "fecha": self.today().isoformat(),
            "num_propuestas": count,
            "categorias": site.categories,
            "servicios": [
                {"slug": s["slug"], "nombre": s["name"], "grupo": s.get("group", ""),
                 "seo_title": s.get("seo", {}).get("title", "")}
                for s in site.services
            ],
            "proyectos_portfolio": [
                {"slug": p["slug"], "nombre": p["name"], "resumen": p.get("tagline", ""), "stack": p.get("stack_card", [])}
                for p in site.projects
            ],
            "zonas_en_las_que_trabaja_el_autor": self.cfg.local_areas,
            "memoria_aprendizajes": self.db.latest_insight(),
            "decisiones_recientes": [
                {"titulo": d["title"], "tipo": d["kind"], "categoria": d["category"],
                 "estado": cards.STATUS_LABEL.get(d["status"], d["status"]),
                 "motivo": d.get("rejection") or "", "comentarios": d.get("feedback") or []}
                for d in self.db.recent_decisions()
            ],
            "propuestas_abiertas": [{"titulo": p["title"], "palabra_clave": p["target_keyword"]}
                                    for p in self.db.proposals(OPEN_STATUSES)],
            "no_proponer_todavia": [
                {"titulo": p["title"], "palabra_clave": p["target_keyword"], "motivo": DECIDED[p["status"]]}
                for p in self.declined()
            ],
        }

    def article_context(self, post: Dict[str, Any], site: SiteData, found: Findings,
                        index: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        path = signals.page_path(post["path"])
        stats = found.pages.get(path, signals.PageStats())
        out = {
            "slug": post["slug"], "titulo": post["title"], "categoria": post["category"],
            "fecha": post.get("modified") or post["date"], "resumen": post.get("excerpt", ""),
            "impresiones_90d": stats.impressions, "clics_90d": stats.clicks, "posicion_media": stats.position,
            "poco_ctr": signals.low_ctr(stats.impressions, stats.clicks, stats.position),
        }
        if post["path"] in index:
            status = index[post["path"]]
            out["google"] = "indexado" if status["verdict"] == "PASS" else status["coverage"] or "sin indexar"
        if path in found.falling:
            before, now = found.falling[path]
            out["cae"] = f"de {before} a {now} impresiones en {TREND_DAYS} días"
        paused = self.paused("improve", post["slug"], "", site)
        if paused:
            out["no_mejorar_todavia"] = paused
        return out

    @staticmethod
    def candidate_context(c: research.Candidate) -> Dict[str, Any]:
        return {
            "keyword": c.keyword, "impresiones": c.impressions, "clics": c.clicks, "posicion": c.position,
            "pagina": c.page, "autocompletado_veces": c.suggest_hits, "autocompletado_puesto": c.suggest_rank,
            "intencion": c.intent, "cubierta_por": c.covered_by, "servicio": c.service, "puntuacion": c.score,
        }

    # --- de la respuesta de Claude a propuestas -----------------------------------------

    def accept_proposals(self, raw: List[Dict[str, Any]], site: SiteData, requested: bool = False) -> List[Dict[str, Any]]:
        """Guarda las propuestas que valen. Las reglas de repetición se comprueban aquí, no se le confían a la IA.

        Con `requested` (el tema lo ha pedido el dueño) no se descarta por repetido: se le avisa en la tarjeta.
        """
        stored: List[Dict[str, Any]] = []
        for item in (i for i in raw if isinstance(i, dict)):
            if len(stored) >= (1 if requested else self.cfg.proposals_per_week):
                break
            fields = self.proposal_fields(item, site)
            if not fields:
                continue
            paused = self.paused(fields["kind"], fields["slug"], fields["target_keyword"], site)
            if paused and not requested:
                log.info("No propongo «%s»: %s", fields["title"], paused)
                self.db.log_event(self.now(), "skipped", {"title": fields["title"], "reason": paused})
                continue
            pid = self.db.add_proposal(self.now(), {**fields, "notes": [paused] if paused else []})
            stored.append(self.db.proposal(pid) or {})
        return stored

    def proposal_fields(self, item: Dict[str, Any], site: SiteData) -> Optional[Dict[str, Any]]:
        """Los campos de una propuesta, comprobados y con su puntuación, o None si no es válida."""

        def text(key: str) -> str:
            return collapse(str(item.get(key) or ""))

        def texts(key: str) -> List[str]:
            value = item.get(key)
            return [collapse(str(v)) for v in value if collapse(str(v))] if isinstance(value, list) else []

        title = text("title")
        if item.get("kind") == "improve":
            kind, slug = "improve", text("existing_slug") or text("slug")
            if slug not in site.post_slugs:
                return None
        else:
            kind, slug = "new", slugify(text("slug") or title)
            if slug in site.post_slugs:
                return None
        if not slug or not title:
            return None
        category = text("category")
        if kind == "improve" or category not in site.categories:
            category = (site.post(slug) or {}).get("category") or site.categories[-1]
        keyword, intent = text("target_keyword"), text("intent")
        if intent not in cards.INTENT_LABEL:
            intent = research.classify_intent(keyword, self.cfg.local_areas)
        features = (self.find_keyword(keyword) or {}).get("features")
        if not features:
            features = research.features(research.Candidate(keyword=keyword, intent=intent))
        return {
            "kind": kind, "slug": slug, "page": (site.post(slug) or {}).get("path"),
            "title": title, "category": category, "target_keyword": keyword,
            "keywords": texts("secondary_keywords"), "intent": intent, "angle": text("angle"),
            "outline": texts("outline"), "rationale": text("rationale"), "service": text("service"), "features": features,
            "predicted": learning.score(learning.merged_weights(self.db.weights()), self.db.prefs(), features,
                                        {"category": category, "intent": intent, "kind": kind}),
        }

    def declined(self) -> List[Dict[str, Any]]:
        """Propuestas que no salieron adelante hace poco."""
        limit = self.now() - timedelta(days=self.cfg.cooldown_days)
        return [p for p in self.db.proposals(list(DECIDED)) if datetime.fromisoformat(p["updated"]) > limit]

    def paused(self, kind: str, slug: str, keyword: str, site: SiteData) -> str:
        """Por qué no toca proponer esto ahora, o una cadena vacía si se puede."""

        def repeats(p: Dict[str, Any]) -> bool:
            return p["slug"] == slug or (kind == "new" and same_topic(p["target_keyword"] or "", keyword))

        for p in self.db.proposals(IN_PROGRESS):
            if repeats(p):
                return f"«{p['title']}» ya está en marcha ({cards.STATUS_LABEL[p['status']]})"
        if kind == "new":
            for p in self.db.proposals(PUBLISHED):
                if repeats(p) and p["slug"] in site.post_slugs:
                    return f"ya publicaste «{p['title']}» sobre eso"
        post = site.post(slug)
        if post and kind == "improve" and post.get("unsupported"):
            return f"el artículo usa {', '.join(post['unsupported'][:3])} y al reescribirlo se rompería"
        changed = (post.get("modified") or post["date"]) if post else ""
        if changed:
            days = (self.today() - date.fromisoformat(changed)).days
            if days < self.cfg.cooldown_days:
                return f"el artículo cambió {days_ago(days)}: aún no se sabe si ha funcionado"
        for p in reversed(self.declined()):
            if repeats(p):
                days = (self.now() - datetime.fromisoformat(p["updated"])).days
                return f"te propuse «{p['title']}» y {DECIDED[p['status']]} {days_ago(days)}"
        return ""

    def find_keyword(self, keyword: str) -> Optional[Dict[str, Any]]:
        exact = self.db.keyword(keyword)
        if exact:
            return exact
        target = normalize(keyword)
        for row in self.db.query("SELECT keyword FROM keywords"):
            if target and normalize(row["keyword"]) == target:
                return self.db.keyword(row["keyword"])
        return None

    # --- un tema pedido por el dueño ------------------------------------------------------

    def propose_topic(self, idea: str) -> None:
        """Convierte una idea en una propuesta: busca datos, elige la palabra clave y plantea la estructura."""
        self.announce(f"💡 Miro qué se busca sobre «{esc(idea[:200])}» y te preparo la propuesta.")
        site = self.load_site()
        seeds = [normalize(idea)] if len(idea.split()) <= 8 else []
        suggestions = self.autocomplete(seeds)[0]
        found = self.candidates(self.db.latest_gsc_snapshot(), suggestions, site, {})
        related = sorted(((jaccard(stems(c.keyword), stems(idea)), c.score, c) for c in found),
                         key=lambda item: item[:2], reverse=True)
        context = {
            **self.common_context(site, 1),
            "tema_pedido": idea,
            "articulos": [{"slug": p["slug"], "titulo": p["title"], "resumen": p.get("excerpt", "")} for p in site.posts],
            "candidatas": [self.candidate_context(c) for similarity, _, c in related[:25] if similarity > 0],
        }
        result = self.llm.run("topic", schemas.load_prompt("plan", **self.profile()),
                              json.dumps(context, ensure_ascii=False, indent=1),
                              schemas.plan(site.categories), self.cfg.model_plan)
        stored = self.accept_proposals(result.get("proposals") or [], site, requested=True)
        for p in stored:
            self.send_proposal(p)
        if not stored:
            self.notify("No he sabido convertir esa idea en una propuesta. Prueba a contármela con otras palabras.")
