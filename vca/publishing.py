"""Del borrador a producción: rama, PR, CI, fusión y comprobar que la web ya lo enseña."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from . import article, cards, drafts, http
from .article import Article
from .core import Core
from .github import failed_summary
from .sites import ManualChanges, NothingToPublish, SiteData, SiteError
from .telegram import esc
from .util import comparable, is_transient, strip_accents, zone

log = logging.getLogger("vca")

COMMIT_TRAILER = "\n\nRedactado por vertice-content-agent; se publica al aprobarlo en Telegram."
MAX_REBUILDS = 2
# Respuestas de GitHub al fusionar que se arreglan rehaciendo la rama sobre la rama principal actual.
OUTDATED_RE = re.compile(r"was modified|not mergeable|merge conflict|out[- ]of[- ]date", re.I)


class Publishing(Core):
    def branch(self, p: Dict[str, Any]) -> str:
        """La rama de una propuesta. Un artículo antiguo puede tener en su slug algo que git no admite."""
        return p.get("branch") or "contenido/" + re.sub(r"[^\w-]+", "-", strip_accents(p["slug"]), flags=re.A).strip("-")

    def validate(self, draft: Dict[str, Any], p: Dict[str, Any], site: SiteData) -> List[str]:
        """Lo que impide publicar el borrador, junto: reglas comunes y las del formato de la web."""
        own = (site.post(p["slug"]) or {}).get("category")
        errors = drafts.validate(
            draft, kind=p["kind"], slug=p["slug"], existing_slugs=site.post_slugs,
            categories=[*site.categories, *([own] if own else [])], languages=self.site.code_languages,
            min_words=self.cfg.min_words,
        )
        return drafts.unique(errors + self.site.check(draft, site))

    # --- rama y PR -------------------------------------------------------------

    def entry(self, p: Dict[str, Any], site: SiteData) -> Dict[str, Any]:
        """Los datos del artículo en el listado de la web."""
        draft, today = p["draft"], self.today().isoformat()
        fields = {"slug": p["slug"], "title": draft["headline"], "excerpt": draft["excerpt"],
                  "category": draft["category"], "date": today, "reading": draft["reading"]}
        if p["kind"] == "improve":
            fields.update(date=(site.post(p["slug"]) or {}).get("date") or today, modified=today)
        return fields

    def edited_by_hand(self, p: Dict[str, Any]) -> bool:
        """Si en la rama hay commits que no son del agente: entonces manda lo que dice la rama, no el borrador.

        Si esta propuesta todavía no ha subido nada, la rama es de otra anterior del mismo artículo que se quedó
        sin borrar: no cuenta.
        """
        head, known = self.site.remote_head(self.branch(p)), self.known_commits(p)
        return bool(head and known) and (bool(p.get("manual")) or head not in known)

    def drafted_frame(self, p: Dict[str, Any]) -> str:
        """La huella de lo que rodeaba al texto en el último borrador, para saber si has cambiado algo más que el texto."""
        try:
            return p.get("frame") or self.site.frame(p["head_sha"], p["slug"])  # la 0.2.0 no la guardaba
        except SiteError:
            return "?"  # ya no se puede saber: ninguna huella es igual

    @staticmethod
    def known_commits(p: Dict[str, Any]) -> List[str]:
        return p.get("commits") or ([p["head_sha"]] if p.get("head_sha") else [])

    def rebuild(self, p: Dict[str, Any], site: SiteData) -> Optional[Dict[str, Any]]:
        """Rehace la rama sobre la rama principal actual. Si no se puede, explica por qué y devuelve None.

        Necesita el clon bloqueado y recién sincronizado.
        """
        problem = self.outdated(p, site)
        if problem:
            self.fail(self.update(p, last_action="draft"), problem)  # reintentar es rehacerlo: lo mismo daría lo mismo
            return None
        try:
            return self.upload(p, site)
        except ManualChanges as exc:
            self.hand_over(p, exc)
        except NothingToPublish as exc:
            self.fail(p, str(exc))
        return None

    def hand_over(self, p: Dict[str, Any], exc: ManualChanges) -> None:
        """En el PR hay algo tuyo que el agente estropearía: lo termina quien lo ha cambiado."""
        self.fail(p, f"{exc}. Fusiona tú el PR en GitHub: lo detecto y sigo desde ahí")

    def upload(self, p: Dict[str, Any], site: SiteData) -> Dict[str, Any]:
        """Escribe el artículo en la copia de trabajo, sube la rama y abre o actualiza el PR.

        El SHA se guarda antes de subirlo, junto al que hay ahora en la rama: si algo falla a mitad, al repetir
        se sabe qué commits son del agente y cuáles no.
        """
        slug, kind, branch, day = p["slug"], p["kind"], self.branch(p), self.today().isoformat()
        head, manual = self.site.remote_head(branch), self.edited_by_hand(p)
        if head and not self.known_commits(p) and not self.db.knows_commit(head):
            raise SiteError(f"En GitHub hay una rama {branch} con commits que no son míos. Bórrala o cámbiale el nombre y reintenta")
        before = self.site.read_article(slug) if kind == "improve" else Article()
        if manual:
            paths = self.site.adopt(branch, slug, kind, day)
        else:
            paths = self.site.write_article(slug, p["draft"], self.entry(p, site), kind, site)
        self.site.lint(paths)
        probe = article.probes(before, self.site.read_article(slug))
        page = self.site.path_of(slug)
        sha = self.site.commit(branch, paths, cards.commit_title(p) + COMMIT_TRAILER)
        commits = [*dict.fromkeys([*self.known_commits(p), *([head] if head else []), sha])]
        frame = self.drafted_frame(p) if manual else self.site.frame(sha, slug)
        p = self.update(p, branch=branch, head_sha=sha, commits=commits, manual=int(manual), probe=probe, page=page, frame=frame)
        if self.cfg.dry_run:
            return p
        self.site.push(branch, expected=head)
        number, url = self.github.open_pr(branch, self.cfg.github_base, cards.commit_title(p),
                                          cards.pr_body(p, self.site.own_metadata))
        return self.update(p, pr_number=number, pr_url=url)

    # --- publicar ----------------------------------------------------------------

    def publish(self, pid: int) -> None:
        """Rehace la rama sobre la rama principal actual con la fecha de hoy y espera a CI para fusionar."""
        p = self.working("publish", pid)
        if not p:
            return
        p = self.update(p, last_action="publish", last_error=None)
        if self.settled(p):
            return
        if "kept" not in p["draft"]:  # la 0.2.0 guardaba el borrador tal como llegaba de la IA
            p["draft"] = drafts.finalize(drafts.clean(p["draft"]))
        with self.site.lock():
            self.site.sync()
            if p.get("pr_number") and self.site.in_base(self.branch(p)):  # lo has llevado tú, sin fusionar el PR
                self.mark_merged(p, self.now().isoformat(), by_hand=True)
                return
            ready = self.rebuild(p, self.site.load())
        if not ready:
            return
        if self.cfg.dry_run:
            if self.move(ready, status="review"):
                self.notify(f"🧪 Modo de prueba: aquí esperaría a CI y fusionaría «{esc(p['title'])}».")
            return
        waiting = self.move(ready, publishing_since=self.now().isoformat())
        if waiting:
            kept = " con los cambios que has hecho en el PR" if waiting["manual"] else ""
            self.notify(f"⏳ Rama actualizada{kept}. Espero a que CI pase para fusionar: {cards.pr_link(waiting)}",
                        cards.stop_button(waiting))

    def outdated(self, p: Dict[str, Any], site: SiteData) -> str:
        """Por qué este borrador ya no se puede subir sobre la rama principal actual, si es el caso."""
        slug, base = p["slug"], self.cfg.github_base
        if p["kind"] == "new" and slug in site.post_slugs:
            return f"Ya hay un artículo con el slug {slug} en {base}"
        if p["kind"] == "improve":
            if slug not in site.post_slugs:
                return f"El artículo {slug} ya no existe en {base}"
            if self.changed_in_base(p):
                return (f"El artículo ha cambiado en {base} después de leerlo para esta mejora y publicarla pisaría esos "
                        "cambios. Si reintentas, la rehago a partir de la versión actual")
        errors = [] if self.edited_by_hand(p) else self.validate(p["draft"], p, site)
        if errors:
            return f"Con la versión actual de {base} el borrador ya no valida:\n• " + "\n• ".join(errors)
        return ""

    def changed_in_base(self, p: Dict[str, Any]) -> bool:
        """Si el artículo ya no es el que se leyó para mejorarlo."""
        if p.get("source"):
            return bool(p["source"] != self.site.fingerprint(p["slug"]))
        branch = self.branch(p)  # la 0.2.0 no guardaba qué leyó: se compara con el de cuando se creó la rama
        return bool(self.site.remote_head(branch)) and self.site.changed_in_base(
            branch, self.site.files(p["slug"], "improve", "")[-1])

    def settled(self, p: Dict[str, Any]) -> bool:
        """Refleja aquí lo que se haya hecho a mano en GitHub. Devuelve si el PR ya está fusionado o cerrado."""
        if not p.get("pr_number") or self.cfg.dry_run:
            return False
        pr = self.github.pr(p["pr_number"])
        if pr["merged"]:
            self.mark_merged(p, self.local(pr["merged_at"]), by_hand=True)
        elif not pr["open"]:
            self.update(p, status="discarded")
            self.notify(f"🗑 El {cards.pr_link(p)} de «{esc(p['title'])}» está cerrado en GitHub: lo doy por descartado.")
        return pr["merged"] or not pr["open"]

    def local(self, github_time: str) -> str:
        """Una fecha de GitHub (UTC, acabada en Z) en la hora local del agente."""
        return datetime.fromisoformat(github_time.replace("Z", "+00:00")).astimezone(zone(self.cfg.timezone)).isoformat()

    # --- CI y fusión ----------------------------------------------------------------

    def ci_watch(self) -> None:
        """Mira la CI de lo que se está publicando. Sin fecha de espera, la rama todavía no está al día."""
        self.for_each([p for p in self.db.proposals(["publishing"]) if p["publishing_since"]], self.check_ci)

    def check_ci(self, p: Dict[str, Any]) -> None:
        minutes = self.cfg.ci_timeout_minutes
        late = self.now() - datetime.fromisoformat(p["publishing_since"]) > timedelta(minutes=minutes)
        title = esc(p["title"])
        try:
            checks = self.github.checks(p["head_sha"])
            if checks["ok"] or (checks["total"] == 0 and not self.cfg.require_ci):
                self.merge(p)
            elif checks["failed"]:
                self.back_to_review(p, f"❌ CI ha fallado en «{title}»: {esc(failed_summary(checks['failed']))}.")
            elif late and checks["total"] == 0:
                self.back_to_review(p, f"⌛ GitHub no ha lanzado ninguna comprobación para «{title}» en {minutes} min. "
                                       "Si tu web no tiene CI, define VCA_REQUIRE_CI=0 y vuelve a publicar.")
            elif late:
                self.back_to_review(p, f"⌛ CI no ha terminado en {minutes} min para «{title}». "
                                       "Pulsa publicar otra vez cuando quieras.")
        except http.HttpError as exc:
            if not late:
                raise
            hint = " Comprueba que el token de GitHub pueda leer Actions." if exc.status in (401, 403, 404) else ""
            self.back_to_review(p, f"⚠️ No consigo terminar de publicar «{title}»: {esc(str(exc)[:300])}.{hint}")

    def back_to_review(self, p: Dict[str, Any], text: str) -> None:
        if self.move(p, status="review", last_error=text[:500]):
            self.notify(f"{text} {cards.pr_link(p)}", cards.review_buttons(p))

    def merge(self, p: Dict[str, Any]) -> None:
        method = self.cfg.merge_method
        with self.merging:
            if not self.working("publish", p["id"]):  # lo has parado mientras miraba la CI
                return
            try:
                self.github.merge(p["pr_number"], cards.merge_title(p, self.branch(p), method), p["head_sha"], method)
            except http.HttpError as exc:
                if not self.settled(p):  # si no, la respuesta se perdió por el camino o lo has hecho tú
                    self.not_merged(p, exc)
                return
            p = self.update(p, status="merged", merged_at=self.now().isoformat())
        self.mark_merged(p, p["merged_at"])

    def not_merged(self, p: Dict[str, Any], exc: http.HttpError) -> None:
        if is_transient(exc):
            raise exc
        if OUTDATED_RE.search(exc.body) and p["rebuilds"] < MAX_REBUILDS:
            if self.move(p, publishing_since=None, rebuilds=p["rebuilds"] + 1):
                self.enqueue("publish", p["id"], label=f"publicar «{p['title']}»")
                self.notify(f"🔁 {esc(self.cfg.github_base)} o el PR han cambiado mientras esperaba a CI: "
                            f"rehago la rama de «{esc(p['title'])}» y vuelvo a esperar.", cards.stop_button(p))
            return
        self.back_to_review(p, f"❌ GitHub no me deja fusionar «{esc(p['title'])}»: {esc(str(exc)[:300])}.")

    def mark_merged(self, p: Dict[str, Any], at: str, by_hand: bool = False) -> None:
        p = self.update(p, status="merged", merged_at=at, last_error=None)
        if p.get("pr_number") and not self.cfg.dry_run:
            self.delete_branch(p)
        if by_hand:
            p = self.refresh_probe(p)
            if self.check_live(p, at):  # se ha visto tarde: si ya está en la web, cuenta desde la fusión
                return
        deploy = (f"ejecuta en el servidor <code>{esc(self.cfg.deploy_command)}</code>"
                  if self.cfg.deploy_command else "despliega la web, si no se despliega sola")
        intro = "He visto que has fusionado" if by_hand else "Fusionado en " + esc(self.cfg.github_base) + ":"
        self.notify(f"✅ {intro} «{esc(p['draft']['headline'])}».\n"
                    f"Para publicarlo, {deploy}. Te aviso cuando lo vea en producción.")

    def refresh_probe(self, p: Dict[str, Any]) -> Dict[str, Any]:
        """Las frases con las que se reconoce esta versión en la web, según lo que se ha fusionado de verdad."""
        try:
            with self.site.lock():
                self.site.sync()
                merged = self.site.read_article(p["slug"])
        except SiteError as exc:
            log.warning("No puedo leer lo que se ha fusionado de %s: %s", p["slug"], exc)
            return p
        text = comparable(" ".join(merged.prose()))
        still = [sentence for sentence in p.get("probe") or [] if sentence in text]
        return self.update(p, probe=still or article.probes(Article(), merged))

    def delete_branch(self, p: Dict[str, Any]) -> None:
        """Una rama sin borrar no es un problema: no puede estropear una fusión que ya está hecha."""
        try:
            self.github.delete_branch(self.branch(p))
        except http.HttpError as exc:
            log.warning("No he podido borrar la rama %s: %s", self.branch(p), exc)

    def discard(self, pid: int) -> None:
        p = self.db.proposal(pid)
        if not p or p["status"] in ("merged", "live", "measured", "discarded"):
            return
        still_open = ""
        if p.get("pr_number") and not self.cfg.dry_run:
            try:
                if self.settled(p):
                    return
                self.github.close(p["pr_number"])
            except http.HttpError as exc:
                if is_transient(exc):
                    raise
                log.warning("No he podido cerrar el PR %s: %s", p["pr_number"], exc)
                still_open = f" GitHub no me deja cerrar el {cards.pr_link(p)}: ciérralo tú."
        if p.get("branch") and not self.cfg.dry_run:  # puede haber rama sin PR, si falló al abrirlo
            self.delete_branch(p)
        self.update(p, status="discarded")
        self.notify(f"🗑 Descartado «{esc(p['title'])}».{still_open}")

    # --- en producción ----------------------------------------------------------------

    def watch(self) -> None:
        """Cada cuarto de hora: PR resueltos a mano en GitHub y artículos fusionados que ya se ven en la web."""
        waiting = [p for p in self.db.proposals(["review", "failed"]) if p.get("pr_number")]
        try:
            self.for_each(waiting, self.settled)
        finally:
            self.for_each(self.db.proposals(["merged"]), self.check_live)

    def fetch_page(self, url: str) -> str:
        _, body = http.request("GET", url, headers={"Cache-Control": "no-cache"}, timeout=20, retries=0)
        return body.decode("utf-8", errors="replace")

    def check_live(self, p: Dict[str, Any], at: Optional[str] = None) -> bool:
        """Si la web ya enseña esta versión del artículo, empieza a medirla."""
        url = self.page_url(p)
        try:
            page = self.fetch_page(url)
        except http.HttpError:
            return False
        if not article.is_live(page, p.get("probe") or [], p["draft"]["headline"]):
            return False
        for old in self.db.proposals(["live"]):
            if old["slug"] == p["slug"]:  # desde hoy lo que pase en Google es cosa de la versión nueva
                self.update(old, status="measured")
        self.update(p, status="live", live_at=at or self.now().isoformat())
        self.notify(f"🌐 Ya está en producción: {url}\n"
                    "Para que Google lo vea antes: Search Console → Inspeccionar URL → Solicitar indexación.")
        return True
