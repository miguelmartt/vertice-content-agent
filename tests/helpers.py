"""Dobles y datos comunes. Los tests no usan red ni tokens; a git y a PHP solo los llaman los que lo dicen."""

from __future__ import annotations

import contextlib
import copy
import html
import logging
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from unittest import mock

from vca import cards, drafts, planning
from vca.app import App
from vca.article import Article
from vca.bot import Bot
from vca.config import Config
from vca.http import HttpError
from vca.sites import ManualChanges, NothingToPublish, Site, SiteData, SiteError
from vca.sites.laravel import CODE_LANGUAGES
from vca.suggest import Suggestion

CATEGORIES = ["IA & ML", "DevOps", "Laravel", "Seguridad", "Performance", "Bases de Datos", "Negocio"]
CHAT = "42"
SITE_URL = "https://verticedev.es"
PNPM = "pnpm-vs-npm-ventajas"
PNPM_TITLE = "npm o pnpm: diferencias reales y cuál usar en tu proyecto"
API = "https://api.github.com/x"


def site_data() -> SiteData:
    posts = [
        {"slug": PNPM, "title": PNPM_TITLE, "excerpt": "pnpm instala más rápido y evita dependencias fantasma.",
         "category": "DevOps", "date": "2026-05-26", "reading": "8 min", "path": f"/blog/{PNPM}"},
        {"slug": "laravel-queues-horizon-produccion", "title": "Laravel Queues y Horizon en producción",
         "excerpt": "Trabajo pesado fuera de la petición HTTP.", "category": "Laravel", "date": "2026-04-24",
         "reading": "9 min", "path": "/blog/laravel-queues-horizon-produccion"},
    ]
    services = [
        {"slug": "apps-medida", "name": "Software y apps a medida", "group": "software", "url": "/servicios/apps-medida",
         "bullets": ["Paneles de gestión", "ERPs ligeros"],
         "seo": {"title": "Software de gestión y apps a medida para empresas", "service_type": "Desarrollo de software a medida"}},
        {"slug": "automatizacion", "name": "Automatización de procesos", "group": "software", "url": "/servicios/automatizacion",
         "bullets": ["Emails y facturas"],
         "seo": {"title": "Automatización de procesos de negocio para PYMEs", "service_type": "Automatización de procesos de negocio"}},
    ]
    projects = [{"slug": "arraystock", "name": "ArrayStock", "tagline": "Inventario para bares", "url": "/portfolio/arraystock"}]
    pages = {"/": "Inicio", "/servicios": "Servicios", "/blog": "Blog", "/portfolio": "Portfolio",
             **{p["path"]: p["title"] for p in posts}, **{i["url"]: i["name"] for i in services + projects}}
    return SiteData(posts, list(CATEGORIES), services, projects, pages)


def good_draft(words_per_paragraph: int = 60, sections: int = 5) -> Dict[str, Any]:
    """Un borrador como lo devuelve Claude, válido y sin avisos para «software de gestion a medida»."""
    paragraph = " ".join(["palabra"] * words_per_paragraph)
    blocks: List[Dict[str, Any]] = []
    for i in range(sections):
        blocks.append({"type": "h2", "text": f"Sección {i + 1}" if i else "Qué es un software de gestión a medida"})
        blocks.extend({"type": "p", "text": paragraph} for _ in range(3))
    blocks.append({"type": "p", "text": f"Más en [el servicio](/servicios/apps-medida) y en [npm o pnpm](/blog/{PNPM})."})
    blocks.append({"type": "p", "text": "Empieza por escribir cómo trabajáis hoy, paso a paso, antes de mirar ninguna herramienta."})
    return {
        "headline": "Cómo elegir software de gestión a medida",
        "seoTitle": "Software de gestión a medida: cómo elegir",
        "description": "Qué mirar antes de encargar un software de gestión a medida: alcance, plazos, coste por fases y cómo evitar quedarte atado a un proveedor.",
        "excerpt": "Qué mirar antes de encargar un software de gestión a medida para que encaje con tu empresa y no te ate.",
        "keywords": ["software a medida", "gestión"],
        "cta": "¿Quieres que veamos qué necesita tu empresa?",
        "category": "Negocio",
        "intro": "La respuesta corta: antes de encargar un software de gestión a medida, piensa en el proceso y no en la herramienta.",
        "blocks": blocks,
        "needs_input": [],
    }


def improved_draft() -> Dict[str, Any]:
    """Una mejora de «npm o pnpm» que conserva el H1: es lo normal, y no debe confundirse con la versión publicada."""
    draft = good_draft()
    draft.update(
        headline=PNPM_TITLE, seoTitle="npm o pnpm: diferencias y cuál elegir", category="DevOps",
        description="npm o pnpm: velocidad de instalación, espacio en disco y dependencias fantasma, con la configuración que uso en mis proyectos.",
        excerpt="npm o pnpm: qué cambia de verdad al instalar, con la configuración que uso y cuándo no compensa cambiar.",
        intro="Si dudas entre npm o pnpm, la respuesta corta es pnpm: instala antes y no repite paquetes en el disco.",
    )
    draft["blocks"][0]["text"] = "npm o pnpm, en qué se diferencian"
    return draft


PLAN = {
    "proposals": [
        {"kind": "new", "slug": "Software gestión a medida", "title": "Cómo elegir software de gestión a medida",
         "category": "Negocio", "target_keyword": "software de gestion a medida", "intent": "commercial",
         "angle": "Lo que aprendí con ArrayStock", "outline": ["Qué es", "Cuánto cuesta", "Cómo elegir"],
         "rationale": "140 impresiones en posición 64 sin artículo que lo cubra", "service": "apps-medida"},
        {"kind": "improve", "slug": PNPM, "existing_slug": PNPM, "title": "Mejorar npm o pnpm", "category": "DevOps",
         "target_keyword": "npm o pnpm", "intent": "comparison", "angle": "Configuración real del repo",
         "outline": ["Tabla", "Instalar"], "rationale": "pos. 8,3 y CTR bajo"},
        {"kind": "improve", "slug": "no-existe", "title": "Inventado", "category": "DevOps", "target_keyword": "x",
         "intent": "informational", "angle": "", "outline": [], "rationale": ""},
    ],
    "service_notes": "apps-medida tiene demanda pero rinde mal",
}


class Failing:
    """Cada doble puede fallar cuando se le pida: `fail("sync", error, times=2)`."""

    def __init__(self) -> None:
        self._errors: Dict[str, List[Exception]] = {}

    def fail(self, method: str, error: Exception, times: int = 1) -> None:
        self._errors.setdefault(method, []).extend([error] * times)

    def _maybe(self, method: str) -> None:
        if self._errors.get(method):
            raise self._errors[method].pop(0)


class FakeTG(Failing):
    def __init__(self) -> None:
        super().__init__()
        self.messages: List[Tuple[str, Any]] = []
        self.docs: List[Tuple[str, bytes]] = []
        self.answers: List[str] = []
        self.edited = 0
        self.groups = False

    def me(self) -> Dict[str, Any]:
        self._maybe("me")
        return {"username": "mi_bot", "can_join_groups": self.groups}

    def send(self, text: str, buttons: Any = None) -> int:
        self._maybe("send")
        self.messages.append((text, buttons))
        return len(self.messages)

    def edit_buttons(self, *args: Any) -> None:
        self.edited += 1

    def answer(self, callback_id: str, text: str = "") -> None:
        self.answers.append(text)

    def send_document(self, name: str, content: bytes, caption: str = "") -> None:
        self.docs.append((name, content))

    def set_commands(self, commands: Any) -> None:
        self.commands = commands

    def text(self) -> str:
        return "\n".join(message for message, _ in self.messages)

    def buttons(self, since: int = 0) -> List[str]:
        """Las acciones de todos los botones enviados desde un mensaje."""
        return [data for _, rows in self.messages[since:] for row in rows or [] for _, data in row]


class FakeGSC(Failing):
    def __init__(self) -> None:
        super().__init__()
        self.rows = [
            {"query": "software de gestion a medida", "page": f"{SITE_URL}/servicios/apps-medida",
             "clicks": 0, "impressions": 140, "ctr": 0.0, "position": 64.2},
            {"query": "npm o pnpm", "page": f"{SITE_URL}/blog/{PNPM}",
             "clicks": 1, "impressions": 75, "ctr": 0.01, "position": 8.3},
        ]
        self.pages: List[Dict[str, Any]] = []         # totales por página, iguales en todos los periodos
        self.status: Dict[str, Dict[str, str]] = {}   # ruta → inspección
        self.inspected: List[str] = []

    def query(self, start: Any, end: Any, dimensions: Any, row_limit: int = 5000, filters: Any = None) -> List[Dict[str, Any]]:
        self._maybe("query")
        return self.rows if list(dimensions) == ["query", "page"] else self.pages if list(dimensions) == ["page"] else []

    def page_totals(self, url: str, start: Any, end: Any) -> Dict[str, Any]:
        self._maybe("page_totals")
        return {"clicks": 3, "impressions": 250, "position": 12.0}

    def page_queries(self, *args: Any, **kwargs: Any) -> List[Dict[str, Any]]:
        self._maybe("page_queries")
        return []

    def inspect(self, url: str) -> Dict[str, str]:
        self._maybe("inspect")
        self.inspected.append(url)
        default = {"verdict": "PASS", "coverage": "Enviada e indexada", "last_crawl": "2026-10-01"}
        return self.status.get(url.replace(SITE_URL, ""), default)


class FakeSite(Failing, Site):
    """La web en memoria: `main`, las ramas subidas y `deployed`, que es lo que ve un visitante."""

    code_languages = CODE_LANGUAGES
    own_metadata = ("seoTitle", "cta")

    def __init__(self) -> None:
        Failing.__init__(self)
        Site.__init__(self, Path("."), "owner/site", "", "main", "git", "Bot", "bot@localhost")
        self.data = site_data()
        self.main = {p["slug"]: Article("Entradilla ya publicada.", f"## Sección\n\nTexto publicado hace meses sobre {p['title']}.")
                     for p in self.data.posts}
        self.deployed = dict(self.main)
        self.work: Dict[str, Article] = {}
        self.branches: Dict[str, Tuple[str, str, Article]] = {}   # rama → commit, slug y artículo, en GitHub
        self.unpushed: Dict[str, Tuple[str, str, Article]] = {}
        self.written: List[Dict[str, Any]] = []
        self.commits = 0
        self.other_files: List[str] = []                           # cambios a mano en otros archivos del PR
        self.besides: Dict[str, str] = {}                          # commit → título, metadatos… cambiados a mano
        self.adopted = ""                                          # lo mismo, de la rama que se está pasando a main
        self.base_changed = False

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        yield

    def sync(self) -> None:
        self._maybe("sync")
        self.work = dict(self.main)

    def load(self) -> SiteData:
        return copy.deepcopy(self.data)

    def article_path(self, slug: str, day: str, category: str = "") -> str:
        return f"/blog/{slug}"

    def path_of(self, slug: str) -> str:
        return f"/blog/{slug}"

    def files(self, slug: str, kind: str, day: str) -> List[str]:
        return ["app/Support/Blog.php", f"resources/views/blog/{slug}.blade.php"]

    def read_article(self, slug: str) -> Article:
        if slug not in self.work:
            raise SiteError(f"No encuentro la vista del artículo {slug}")
        return self.work[slug]

    def read_branch(self, branch: str, slug: str) -> Article:
        return self.branches[branch][2]

    def besides_text(self, ref: str, slug: str) -> str:
        return self.besides.get(self.remote_head(ref) or ref, "")

    def unsupported(self, post: Any) -> List[str]:
        return self.main[post["slug"]].unsupported

    def source(self, slug: str) -> str:
        return repr(self.work[slug])

    def check(self, draft: Any, data: SiteData) -> List[str]:
        errors: List[str] = []
        links = self.links(data, errors)
        for url in drafts.link_urls(draft):
            links.resolve(url)
        return errors

    def write_article(self, slug: str, draft: Any, entry: Any, kind: str, data: SiteData) -> List[str]:
        self.written.append({"slug": slug, "draft": draft, "entry": entry, "kind": kind})
        self.work[slug] = Article.from_draft(draft)
        self.writing, self.adopted = slug, ""
        return self.files(slug, kind, "")

    def check_branch(self, branch: str, slug: str) -> None:
        if self.other_files:
            raise ManualChanges("El PR tiene cambios tuyos en otros archivos (" + ", ".join(self.other_files) + ")")

    def adopt(self, branch: str, slug: str, kind: str, day: str) -> List[str]:
        self.check_branch(branch, slug)
        sha, _, self.work[slug] = self.branches[branch]
        self.writing, self.adopted = slug, self.besides.get(sha, "")
        return self.files(slug, kind, day)

    def commit(self, branch: str, paths: List[str], message: str) -> str:
        article = self.work[self.writing]
        if self.main.get(self.writing) == article:
            raise NothingToPublish("El artículo ya está en main tal cual: no hay nada que subir")
        self.commits += 1
        sha = f"sha{self.commits}"
        self.unpushed[branch], self.besides[sha] = (sha, self.writing, article), self.adopted
        return sha

    def push(self, branch: str, expected: str = "") -> None:
        self._maybe("push")
        if expected != self.remote_head(branch):
            raise SiteError("git push ha fallado: stale info", transient=True)
        self.branches[branch] = self.unpushed[branch]

    def remote_head(self, branch: str) -> str:
        return self.branches[branch][0] if branch in self.branches else ""

    def changed_in_base(self, branch: str, path: str) -> bool:
        return self.base_changed

    def in_base(self, branch: str) -> bool:
        _, slug, article = self.branches.get(branch, ("", "", None))
        return article is not None and self.main.get(slug) == article

    def edit_branch(self, branch: str, text: str, besides: str = "", sha: str = "sha-a-mano") -> None:
        """Un commit hecho a mano en la rama del PR. `besides` es lo que cambia además del texto."""
        before, slug, _ = self.branches[branch]
        self.besides[sha] = self.besides.get(before, "") + besides
        self.branches[branch] = (sha, slug, Article("Entradilla corregida a mano.", text))


class FakeGitHub(Failing):
    def __init__(self, site: FakeSite):
        super().__init__()
        self.site = site
        self.prs: Dict[int, Dict[str, Any]] = {}
        self.ci: Dict[str, Any] = {"total": 3, "pending": [], "failed": [], "ok": True, "source": "checks"}
        self.merges: List[Tuple[int, str, str]] = []
        self.titles: List[str] = []
        self.deleted: List[str] = []
        self.expires = None

    def open_pr(self, branch: str, base: str, title: str, body: str) -> Tuple[int, str]:
        self._maybe("open_pr")
        number = next((n for n, pr in self.prs.items() if pr["branch"] == branch and pr["open"]), 7 + len(self.prs))
        self.prs.setdefault(number, {"branch": branch, "open": True, "merged": False, "merged_at": None, "head_sha": ""})
        self.prs[number].update(title=title, body=body)
        return number, f"https://github.com/owner/site/pull/{number}"

    def pr(self, number: int) -> Dict[str, Any]:
        self._maybe("pr")
        return dict(self.prs[number])

    def checks(self, sha: str) -> Dict[str, Any]:
        self._maybe("checks")
        return dict(self.ci)

    def merge(self, number: int, title: str, sha: str, method: str = "merge") -> str:
        self._maybe("merge")
        if sha != self.site.remote_head(self.prs[number]["branch"]):
            raise HttpError(409, '{"message":"Head branch was modified. Review and try the merge again."}', API)
        self.merge_by_hand(number)
        self.titles.append(title)
        self.merges.append((number, sha, method))
        return "sha-de-la-fusion"

    def merge_by_hand(self, number: int, at: str = "2026-11-02T14:04:00Z") -> None:
        pr = self.prs[number]
        _, slug, article = self.site.branches[pr["branch"]]
        self.site.main[slug] = article
        if slug not in self.site.data.post_slugs:
            entry = next(w["entry"] for w in reversed(self.site.written) if w["slug"] == slug)
            self.site.data.posts.insert(0, {**entry, "path": f"/blog/{slug}"})
        pr.update(open=False, merged=True, merged_at=at)

    def close(self, number: int) -> None:
        self._maybe("close")
        self.prs[number]["open"] = False

    def delete_branch(self, branch: str) -> None:
        self._maybe("delete_branch")
        self.deleted.append(branch)
        self.site.branches.pop(branch, None)

    def token_expires(self) -> Any:
        self._maybe("token_expires")
        return self.expires

    def repo_info(self) -> Dict[str, Any]:
        self._maybe("repo_info")
        return {"full_name": "owner/site", "default_branch": "main"}

    def head_sha(self, ref: str) -> str:
        return "sha-de-" + ref


class FakeLLM(Failing):
    def __init__(self) -> None:
        super().__init__()
        self.plan: Dict[str, Any] = copy.deepcopy(PLAN)
        self.topic: Dict[str, Any] = {"proposals": [copy.deepcopy(PLAN["proposals"][0])]}
        self.drafts: Dict[str, Any] = {"new": good_draft(), "improve": improved_draft()}
        self.fixed: Optional[Dict[str, Any]] = None    # lo que devuelve la segunda pasada; si no, lo mismo
        self.calls: List[Tuple[str, str]] = []
        self.systems: List[str] = []

    def run(self, task: str, system: str, prompt: str, schema: Any, model: str, timeout: Optional[int] = None) -> Dict[str, Any]:
        self.calls.append((task, prompt))
        self.systems.append(system)
        self._maybe(task)
        if task in ("plan", "topic"):
            return copy.deepcopy(getattr(self, task))
        if task == "draft-fix" and self.fixed:
            return copy.deepcopy(self.fixed)
        if task.startswith("draft"):
            return copy.deepcopy(self.drafts["improve" if '"tipo": "improve"' in prompt else "new"])
        if task == "report":
            return {"summary": "Poco tráfico.", "gaps": [], "services": [
                {"slug": "apps-medida", "verdict": "reforzar", "evidence": "140 impr. en pos. 64", "suggestion": "Caso real"}]}
        return {"memo": ["Los temas comerciales aún no tienen datos."]}

    def calls_left_today(self) -> int:
        return 10

    def tasks(self) -> List[str]:
        return [task for task, _ in self.calls]


class FakeSuggest:
    found: Dict[str, Suggestion] = {}
    runs = 0

    def __init__(self, *args: Any, **kwargs: Any):
        self.requests, self.blocked = 0, False

    def expand(self, seeds: Any, extra_suffixes: Any = ()) -> Dict[str, Suggestion]:
        FakeSuggest.runs += 1
        FakeSuggest.suffixes = tuple(extra_suffixes)
        self.requests = len(list(seeds))
        return dict(FakeSuggest.found)


class AppCase(unittest.TestCase):
    """El agente entero con dobles en lugar de Telegram, Search Console, Claude, GitHub y la web, y con el reloj parado."""

    ENV: Dict[str, str] = {}

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vca-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        FakeSuggest.found, FakeSuggest.runs = {}, 0
        patcher = mock.patch.object(planning, "Suggest", FakeSuggest)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = datetime(2026, 11, 2, 8, 0, tzinfo=timezone.utc)  # lunes
        self.tg, self.gsc, self.llm, self.site = FakeTG(), FakeGSC(), FakeLLM(), FakeSite()
        self.github = FakeGitHub(self.site)
        self.start()

    def start(self) -> App:
        """Arranca el agente, también después de haberlo «parado»: misma base de datos y mismos dobles."""
        app = App(Config.from_env({
            "VCA_STATE_DIR": str(self.tmp), "VCA_TIMEZONE": "UTC", "VCA_SITE_URL": SITE_URL,
            "VCA_TELEGRAM_TOKEN": "123:abc", "VCA_TELEGRAM_CHAT_ID": CHAT, "VCA_GITHUB_TOKEN": "x", "VCA_GITHUB_REPO": "owner/site",
            "VCA_GSC_SITE": "sc-domain:verticedev.es", "VCA_DEPLOY_COMMAND": "cd /var/www/web && bash deploy.sh",
            "VCA_BRAND": "VérticeDev", "VCA_OWNER": "Ana", "VCA_AUTHOR": "Ana hace software", **self.ENV,
        }))
        self.addCleanup(app.db.close)
        app.db.conn().execute("PRAGMA synchronous=OFF")  # sin esperar al disco: aquí nadie corta la luz
        app.tg, app.gsc, app.llm, app.site, app.github = self.tg, self.gsc, self.llm, self.site, self.github  # type: ignore[assignment]
        app.now = lambda: self.clock  # type: ignore[method-assign]
        app.tasks.clock = lambda: self.clock.timestamp()
        app.fetch_page = self.page  # type: ignore[method-assign]
        self.app, self.db, self.bot = app, app.db, Bot(app)
        return app

    def wait(self, **delta: float) -> None:
        self.clock += timedelta(**delta)

    def page(self, url: str) -> str:
        """La página de un artículo en producción."""
        slug = url.rsplit("/", 1)[-1]
        if slug not in self.site.deployed:
            raise HttpError(404, "no existe", url)
        title = (self.site.data.post(slug) or {}).get("title", "")
        return f"<h1>{html.escape(title)}</h1>" + "".join(f"<p>{html.escape(line)}</p>" for line in self.site.deployed[slug].prose())

    def deploy(self) -> None:
        self.site.deployed = dict(self.site.main)

    # --- Telegram ---------------------------------------------------------------

    def press(self, data: str, chat: str = CHAT, sender: Optional[str] = None) -> None:
        self.bot.handle({"update_id": 1, "callback_query": {
            "id": "cb", "data": data, "from": {"id": int(sender or chat)},
            "message": {"message_id": 1, "chat": {"id": int(chat)}}}})

    def say(self, text: str, chat: str = CHAT, sender: Optional[str] = None) -> None:
        self.bot.handle({"update_id": 2, "message": {
            "chat": {"id": int(chat)}, "from": {"id": int(sender or chat)}, "text": text}})

    def press_publish(self, pid: int) -> None:
        """Pulsa el «Publicar» del último borrador, como el botón real."""
        self.press(f"publish:{pid}:{cards.draft_version(self.proposal(pid)['draft'])}")

    # --- atajos -------------------------------------------------------------------

    def proposal(self, pid: int) -> Dict[str, Any]:
        p = self.db.proposal(pid)
        assert p is not None
        return p

    def status(self, pid: int) -> str:
        return self.proposal(pid)["status"]

    def work(self) -> None:
        """Hace los trabajos de la cola que tocan ya, como el hilo trabajador."""
        task = self.app.tasks.next()
        while task:
            self.app.run_task(task)
            task = self.app.tasks.next()

    def do(self, action: str) -> None:
        self.app.enqueue(action)
        self.work()

    @staticmethod
    def before(double: Any, method: str, action: Callable[[], Any]) -> None:
        """Hace algo justo antes de la próxima llamada a ese método, como si pasara mientras el agente trabaja."""
        original = getattr(double, method)

        def wrapped(*args: Any, **kwargs: Any) -> Any:
            setattr(double, method, original)
            action()
            return original(*args, **kwargs)

        setattr(double, method, wrapped)

    def planned(self, kind: str = "new") -> int:
        """Hace el plan y devuelve el id de la propuesta de ese tipo."""
        self.do("plan")
        return next(p["id"] for p in self.db.proposals(["proposed"]) if p["kind"] == kind)

    def drafted(self, kind: str = "new") -> int:
        pid = self.planned(kind)
        self.press(f"draft:{pid}")
        self.work()
        self.assertEqual(self.status(pid), "review", self.tg.text())
        return pid

    def publishing(self, kind: str = "new") -> int:
        pid = self.drafted(kind)
        self.press_publish(pid)
        self.work()
        self.assertEqual(self.status(pid), "publishing", self.tg.text())
        return pid

    def merged(self, kind: str = "new") -> int:
        pid = self.publishing(kind)
        self.do("ci")
        self.assertEqual(self.status(pid), "merged", self.tg.text())
        return pid

    def live(self, kind: str = "new") -> int:
        pid = self.merged(kind)
        self.deploy()
        self.do("live")
        self.assertEqual(self.status(pid), "live", self.tg.text())
        return pid
