"""Redacción: contexto para la IA, corrección en una segunda pasada y revisión por Telegram."""

from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import article, cards, drafts, editorial, http, schemas
from .article import Article
from .llm import LLMError
from .publishing import Publishing
from .sites import ManualChanges, OwnVersion, SiteData
from .telegram import esc

log = logging.getLogger("vca")


class Writing(Publishing):
    def draft(self, pid: int) -> None:
        """Redacta el artículo, abre el PR y lo manda a revisar."""
        p = self.working("draft", pid)
        if not p or self.settled(p):
            return
        written = p.get("last_action") == "push" and p.get("draft")  # solo falló la subida: no se redacta otra vez
        p = self.update(p, status="drafting", last_error=None)
        if not written:
            p = self.update(p, last_action="draft")
            self.announce(f"✍️ Redactando «{esc(p['title'])}». Suele tardar unos minutos.")
            try:
                result = self.write(p)
            except OwnVersion as exc:
                self.keep_yours(p, exc)
                return
            except ManualChanges as exc:
                self.hand_over(p, exc)
                return
            if result is None:
                return
            p = result
        with self.site.lock():
            self.site.sync()
            site = self.site.load()
            ready = self.rebuild(p, site)
        if ready:
            self.send_review(self.update(ready, status="review"), site)

    def write(self, p: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """El borrador ya validado y guardado, o None si no hay forma de que valide."""
        with self.site.lock():
            self.site.sync()
            site = self.site.load()
            if p["kind"] == "improve" and p["slug"] not in site.post_slugs:
                self.fail(p, f"El artículo {p['slug']} ya no existe en {self.cfg.github_base}")
                return None
            current = self.site.read_article(p["slug"]) if p["kind"] == "improve" else Article()
            if current.unsupported:
                self.fail(p, f"No puedo mejorar {p['slug']} sin romper algo: usa {', '.join(current.unsupported[:3])}")
                return None
            source = self.site.fingerprint(p["slug"]) if p["kind"] == "improve" else None
            previous, commits = self.previous_text(p, current), self.adopted_commits(p)
        prompt = self.to_json(self.draft_context(p, site, current, previous))
        system = schemas.load_prompt("draft", rules=self.site.prompt_rules(), **self.profile())
        schema = schemas.draft(site.categories, self.site.code_languages, keep=bool(current.kept))

        def review(raw: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str], List[editorial.Note]]:
            draft = drafts.clean(raw, current.kept)
            if p["kind"] == "improve":  # una mejora no cambia el artículo de categoría
                draft["category"] = (site.post(p["slug"]) or {}).get("category") or draft["category"]
            return draft, self.validate(draft, p, site), editorial.review(draft, p, site, known=prompt)

        draft, errors, notes = review(self.llm.run("draft", system, prompt, schema, self.cfg.model_draft))
        pending = errors + [note.text for note in notes if note.fixable]
        if pending:
            fix = self.to_json({
                "instruccion": "Corrige lo que se indica y devuelve el borrador completo, sin perder contenido.",
                "que_corregir": pending,
                "borrador": {k: v for k, v in draft.items() if k != "kept"},
                "encargo": json.loads(prompt),
            })
            try:
                second = review(self.llm.run("draft-fix", system, fix, schema, self.cfg.model_draft))
                if not second[1] or errors:  # si la segunda pasada estropea un borrador válido, se queda el primero
                    draft, errors, notes = second
            except LLMError as exc:
                if errors:
                    raise
                log.warning("Me quedo con el primer borrador: %s", exc)
        if errors:
            self.fail(p, "El borrador no pasa la validación:\n• " + "\n• ".join(errors))
            return None
        draft = drafts.finalize(draft)
        if p["kind"] == "improve":
            draft["changes"] = article.changes(current, Article.from_draft(draft))
        return self.update(p, draft=draft, notes=[note.text for note in notes], last_action="push", manual=0,
                           source=source, commits=commits)

    def adopted_commits(self, p: Dict[str, Any]) -> List[str]:
        """Los commits hechos a mano ya están recogidos en el borrador nuevo: dejan de mandar sobre él."""
        head = self.site.remote_head(self.branch(p)) if p.get("branch") else ""
        known = self.known_commits(p)
        return [*known, head] if head and head not in known else known

    def previous_text(self, p: Dict[str, Any], current: Article) -> Any:
        """Lo último que se redactó para esta propuesta: el borrador o, si se corrigió a mano en el PR, ese texto.

        Los fragmentos conservados van con el número que tienen ahora en el artículo publicado.
        """
        if not p.get("draft"):
            return None
        if self.edited_by_hand(p):  # si no se puede leer, es un error: seguir sería perder tus cambios
            yours = self.your_text(p)
            numbers = article.renumber(yours.kept, current.kept)
            text = re.sub(r"\[\[conservar:(\d+)\]\]", lambda m: f"[[conservar:{numbers[m.group(1)]}]]" if m.group(1) in numbers else "",
                          yours.text)
            return {"titulo": p["draft"]["headline"], "corregido_a_mano_por_el_autor": True, "texto": text}
        numbers = article.renumber(p["draft"].get("kept") or [], current.kept)
        blocks = [{**b, "id": numbers[b["id"]]} if b["type"] == drafts.KEEP else b for b in p["draft"]["blocks"]
                  if b["type"] != drafts.KEEP or b.get("id") in numbers]
        return {**{k: v for k, v in p["draft"].items() if k not in ("kept", "changes", "reading")}, "blocks": blocks}

    def your_text(self, p: Dict[str, Any]) -> Article:
        """El artículo corregido a mano en el PR, si se puede redactar otra vez a partir de su texto sin perder nada."""
        branch, slug = self.branch(p), p["slug"]
        self.site.check_branch(branch, slug)  # rehacer la rama perdería los cambios de otros archivos
        yours = self.site.read_branch(branch, slug)
        if yours.unsupported:
            raise OwnVersion(f"tu versión usa {', '.join(yours.unsupported[:3])}, y al rehacerla se rompería")
        if self.drafted_frame(p) != self.site.frame(branch, slug):
            raise OwnVersion("has cambiado algo más que el texto, como el título, los metadatos o una imagen, y al rehacerlo se perdería")
        return yours

    def keep_yours(self, p: Dict[str, Any], exc: OwnVersion) -> None:
        """No se puede partir de tu versión sin estropearla: se queda como está y decides tú."""
        back = self.move(p, status="review", manual=1)
        if back:
            link = f" {cards.pr_link(back)}" if back.get("pr_url") else ""
            self.notify(f"✋ No rehago «{esc(p['title'])}»: {esc(str(exc))}. Tu versión sigue en el PR: publícala tal cual o "
                        f"termínala tú en GitHub.{link}", cards.review_buttons(back))

    @staticmethod
    def to_json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, indent=1)

    def draft_context(self, p: Dict[str, Any], site: SiteData, current: Article, previous: Any) -> Dict[str, Any]:
        context: Dict[str, Any] = {
            "tipo": p["kind"],
            "slug": p["slug"],
            "titulo_propuesto": p["title"],
            "categoria": p["category"],
            "palabra_clave": p["target_keyword"],
            "palabras_secundarias": p.get("keywords") or [],
            "intencion": p["intent"],
            "angulo": p["angle"],
            "estructura": p.get("outline") or [],
            "por_que": p["rationale"],
            "servicio_relacionado": p.get("service") or "",
            "comentarios_del_autor": p.get("feedback") or [],
            "rutas_internas": [{"ruta": path, "titulo": title} for path, title in sorted(site.pages.items())],
            "servicios": [{"slug": s["slug"], "nombre": s["name"], "lead": s.get("lead", "")} for s in site.services],
            "proyectos_portfolio": [
                {"slug": x["slug"], "nombre": x["name"], "resumen": x.get("summary_card", ""),
                 "stack": x.get("stack_card", []), "tipo": x.get("kind", "")}
                for x in site.projects
            ],
            "categorias": site.categories,
        }
        if p["kind"] == "improve":
            post = site.post(p["slug"]) or {}
            context["articulo_actual"] = {
                "titulo": post.get("title", ""),
                "resumen": post.get("excerpt", ""),
                "fecha": post.get("date", ""),
                "texto": current.text,
                "fragmentos_que_se_conservan": [{"id": k["id"], "que_es": k["hint"]} for k in current.kept],
            }
            context["consultas_de_la_pagina_90d"] = self.page_queries(p)
        if previous:
            context["borrador_anterior"] = previous
        return context

    def page_queries(self, p: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Con qué búsquedas llega la gente a la página. Es una ayuda: sin ellas también se puede redactar."""
        if not self.gsc:
            return []
        end = self.today() - timedelta(days=2)
        try:
            return self.gsc.page_queries(self.page_url(p), end - timedelta(days=89), end)
        except http.HttpError as exc:
            log.warning("Sin consultas de Search Console para %s: %s", p["slug"], exc)
            return []

    def send_review(self, p: Dict[str, Any], site: SiteData) -> None:
        self.notify(cards.review_card(p, self.site.own_metadata, self.cfg.dry_run), cards.review_buttons(p))
        if p["manual"]:  # has cambiado el PR mientras redactaba: se queda tu versión y el borrador no se usa
            return
        preview = drafts.render_preview(p["draft"], self.site.links(site), self.cfg.site_url, self.site.own_metadata)
        self.notify_file(f"{p['slug']}.html", preview.encode("utf-8"), "Borrador para leer en el móvil")
