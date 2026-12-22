"""`vca demo`: un ciclo completo sin red, sin tokens y sin tocar nada tuyo.

Crea en una carpeta temporal una web de ejemplo (un repositorio git con el blog en Markdown) y recorre con el
código de verdad plan, borrador, PR, CI, fusión, producción y medición. Lo único de mentira es lo que está
fuera: Telegram sale por la consola y Search Console, Claude y GitHub responden con datos preparados.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import cards
from .app import App
from .bot import Bot
from .config import Config
from .suggest import Suggestion
from .telegram import plain
from .util import child_env

SITE = "https://ejemplo.es"
POST = """---
title: {title}
description: {description}
date: {date}
category: {category}
---

{body}
"""
FILES = {
    "content/blog/nginx-proxy-inverso.md": POST.format(
        title="Nginx como proxy inverso", date="2026-02-03", category="Sistemas",
        description="Cómo poner Nginx delante de una aplicación y qué cabeceras no pueden faltar.",
        body="Nginx recibe las visitas y se las pasa a la aplicación.\n\n## Configuración mínima\n\n"
             "```nginx\nproxy_pass http://127.0.0.1:3000;\n```\n\n## Cabeceras\n\nSin `X-Forwarded-For`, la aplicación no sabe quién llama."),
    "content/blog/indices-postgresql.md": POST.format(
        title="Índices en PostgreSQL", date="2026-01-14", category="Bases de datos",
        description="Cuándo un índice acelera una consulta y cuándo solo ocupa sitio.",
        body="Un índice ahorra lecturas y cuesta escrituras.\n\n## Cuándo compensa\n\nSi la consulta filtra por pocas filas."),
    "vca.json": """{
  "services": [
    {"slug": "sistemas", "name": "Administración de servidores", "url": "/servicios/sistemas/",
     "description": "Servidores que se actualizan, se vigilan y se pueden recuperar.",
     "bullets": ["Copias de seguridad", "Monitorización"]}
  ],
  "projects": [{"slug": "vigia", "name": "Vigía", "url": "/proyectos/vigia/", "description": "Avisos de un VPS por Telegram"}]
}
""",
}

SEARCHES = [
    ("copias de seguridad vps", "/servicios/sistemas/", 2, 310, 14.2),
    ("nginx proxy inverso", "/blog/nginx-proxy-inverso/", 1, 240, 8.1),
    ("backup vps", "/servicios/sistemas/", 0, 95, 21.4),
]

PLAN = {
    "proposals": [
        {"kind": "new", "slug": "copias-de-seguridad-vps", "title": "Copias de seguridad en un VPS: qué copiar y cada cuánto",
         "category": "Sistemas", "target_keyword": "copias de seguridad vps", "secondary_keywords": ["backup vps"],
         "intent": "informational", "angle": "La rutina real con la que Vigía comprueba las copias cada noche",
         "outline": ["Qué hay que copiar", "Cada cuánto", "Dónde guardarlas", "Cómo comprobar que sirven"],
         "rationale": "310 impresiones en posición 14 y ningún artículo que responda.", "service": "sistemas"},
        {"kind": "improve", "slug": "nginx-proxy-inverso", "existing_slug": "nginx-proxy-inverso",
         "title": "Mejorar «Nginx como proxy inverso»", "category": "Sistemas", "target_keyword": "nginx proxy inverso",
         "intent": "informational", "angle": "Añadir la configuración completa con HTTPS", "outline": ["HTTPS", "Errores típicos"],
         "rationale": "240 impresiones en posición 8 y un solo clic: el título no invita a entrar.", "service": "sistemas"},
    ],
    "service_notes": "«Administración de servidores» tiene búsquedas, pero su página no pasa de la segunda.",
}

DRAFT = {
    "headline": "Copias de seguridad en un VPS: qué copiar y cada cuánto",
    "seoTitle": "Copias de seguridad en un VPS: guía práctica",
    "description": "Qué copiar de un VPS, cada cuánto y dónde guardarlo. Y lo que casi nadie hace: comprobar que las copias de seguridad se pueden restaurar.",
    "excerpt": "Qué copiar de un VPS, cada cuánto, dónde guardarlo y cómo comprobar que la copia sirve el día que haga falta.",
    "keywords": ["copias de seguridad vps", "backup vps"],
    "cta": "¿Quieres que revisemos juntos las copias de tu servidor?",
    "category": "Sistemas",
    "intro": "Las copias de seguridad de un VPS se resumen en tres decisiones: **qué copias, cada cuánto y dónde**. La cuarta es la que se olvida: probar a restaurarlas.",
    "blocks": [
        {"type": "h2", "text": "Qué hay que copiar en un VPS"},
        {"type": "p", "text": "Lo que no puedes volver a crear: la base de datos, los archivos que suben tus usuarios y la configuración del servidor. El código ya está en git."},
        {"type": "table", "headers": ["Qué", "Con qué", "Se puede rehacer"],
         "rows": [["Base de datos", "`pg_dump`", "No"], ["Archivos subidos", "`rsync`", "No"], ["Código", "git", "Sí"]]},
        {"type": "h2", "text": "Cada cuánto hacer copias de seguridad"},
        {"type": "p", "text": "Pregúntate cuánto trabajo puedes permitirte perder. Si la respuesta es un día, basta una copia cada noche."},
        {"type": "code", "language": "bash", "code": "pg_dump --format=custom tienda > /var/backups/tienda.dump"},
        {"type": "h2", "text": "Dónde guardarlas"},
        {"type": "p", "text": "Fuera del servidor y cifradas. Una copia en el mismo disco se pierde con el disco."},
        {"type": "callout", "text": "Quien entra en tu servidor también entra en las copias que hay dentro."},
        {"type": "h2", "text": "Cómo comprobar que sirven"},
        {"type": "p", "text": "Restáurala en una base de datos vacía y cuenta filas. Lo automaticé en [Vigía](/proyectos/vigia/), que me avisa si una copia falta o pesa menos de lo normal."},
        {"type": "ol", "items": ["Descarga la última copia.", "Restáurala en otra base de datos.", "Compara el número de filas."]},
        {"type": "p", "text": "Si prefieres no ocuparte tú, lo hago como parte de la [administración de servidores](/servicios/sistemas/)."},
    ],
    "needs_input": ["¿Cuántos servidores vigila Vigía ahora mismo?"],
}


class Console:
    """Telegram de mentira: escribe los mensajes y sus botones en la consola."""

    def send(self, text: str, buttons: Optional[cards.Buttons] = None) -> int:
        print("\n".join("  │ " + line for line in plain(text).split("\n")))
        for row in buttons or []:
            print("  │ " + "  ".join(f"[{label}]" for label, _ in row))
        print("  ╵")
        return 1

    def send_document(self, filename: str, content: bytes, caption: str = "") -> None:
        print(f"  📎 {filename} ({len(content) // 1024 + 1} KB) · {caption}\n  ╵")

    def set_commands(self, commands: Any) -> None:
        pass

    def answer(self, *args: Any) -> None:
        pass

    def edit_buttons(self, *args: Any) -> None:
        pass


class SampleSearchConsole:
    def query(self, start: Any, end: Any, dimensions: Any, row_limit: int = 0, filters: Any = None) -> List[Dict[str, Any]]:
        return [{"query": q, "page": SITE + page, "clicks": clicks, "impressions": impressions, "position": position}
                for q, page, clicks, impressions, position in SEARCHES]

    def page_totals(self, url: str, start: Any, end: Any) -> Dict[str, Any]:
        days = (end - start).days + 1
        return {"clicks": days // 5, "impressions": days * 16, "position": 9.4}

    def page_queries(self, *args: Any) -> List[Dict[str, Any]]:
        return []

    def inspect(self, url: str) -> Dict[str, Any]:
        return {"verdict": "PASS", "coverage": "Enviada e indexada", "last_crawl": "2026-01-01"}


class SampleClaude:
    def run(self, task: str, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return PLAN if task == "plan" else DRAFT

    def calls_left_today(self) -> int:
        return 20


class LocalGitHub:
    """GitHub de mentira sobre un repositorio bare: fusionar es mover la rama principal."""

    def __init__(self, remote: Path):
        self.remote = remote
        self.merged = False

    def git(self, *args: str) -> None:
        run_git(self.remote, *args)

    def open_pr(self, *args: Any) -> Any:
        return 1, "https://github.com/ejemplo/web/pull/1"

    def pr(self, number: int) -> Dict[str, Any]:
        return {"open": not self.merged, "merged": self.merged, "merged_at": None, "head_sha": ""}

    def checks(self, sha: str) -> Dict[str, Any]:
        return {"total": 1, "pending": [], "failed": [], "ok": True, "source": "checks"}

    def merge(self, number: int, title: str, sha: str, method: str = "merge") -> None:
        self.git("update-ref", "refs/heads/main", sha)
        self.merged = True

    def delete_branch(self, branch: str) -> None:
        self.git("update-ref", "-d", f"refs/heads/{branch}")


class DemoApp(App):
    skipped = timedelta(0)

    def now(self) -> datetime:
        return super().now() + self.skipped

    def autocomplete(self, seeds: List[str]) -> Any:
        found = {"copias de seguridad vps": Suggestion("copias de seguridad vps", hits=3, best_rank=1)}
        return found, len(seeds) * 7, False

    def fetch_page(self, url: str) -> str:
        """La «web en producción»: lo que hay en la rama principal."""
        with self.site.lock():
            self.site.sync()
            return self.site.read_article(url.rstrip("/").rsplit("/", 1)[-1]).text


def run_git(folder: Path, *args: str) -> None:
    options = ["-c", "user.name=Demo", "-c", "user.email=demo@localhost", "-c", "init.defaultBranch=main", "-c", "init.templateDir="]
    subprocess.run(["git", *options, *args], cwd=str(folder), check=True, capture_output=True, env=child_env())


def remove(folder: Path) -> None:
    """Borra una carpeta con repositorios: git deja sus objetos en solo lectura y en Windows así no se dejan borrar."""
    for path in folder.rglob("*"):
        if not path.is_symlink():
            path.chmod(0o700)
    shutil.rmtree(folder, ignore_errors=True)


def create_site(folder: Path) -> Path:
    """Un repositorio de ejemplo y su «GitHub» (una copia bare)."""
    work, remote = folder / "web", folder / "github.git"
    for name, text in FILES.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    run_git(work, "init", "--quiet")
    run_git(work, "add", "-A")
    run_git(work, "commit", "--quiet", "-m", "Web de ejemplo")
    run_git(folder, "clone", "--quiet", "--bare", str(work), str(remote))
    return remote


def build(folder: Path) -> DemoApp:
    remote = create_site(folder)
    app = DemoApp(Config.from_env({
        "VCA_STATE_DIR": str(folder / "estado"), "VCA_SITE_TYPE": "markdown", "VCA_SITE_URL": SITE,
        "VCA_GITHUB_REPO": "ejemplo/web", "VCA_TELEGRAM_CHAT_ID": "1", "VCA_MIN_WORDS": "150",
        "VCA_DEPLOY_COMMAND": "git pull && npm run build", "VCA_BRAND": "Ejemplo", "VCA_OWNER": "Ana",
        "VCA_AUTHOR": "Ana administra servidores", "VCA_GIT_AUTHOR_NAME": "Agente de ejemplo",
    }))
    app.site.remote = str(remote)
    app.site.sitemap = None  # type: ignore[attr-defined]
    app.tg, app.gsc, app.llm, app.github = Console(), SampleSearchConsole(), SampleClaude(), LocalGitHub(remote)  # type: ignore[assignment]
    return app


def step(title: str) -> None:
    print(f"\n━━ {title}\n")


def run_demo() -> int:
    logging.getLogger("vca").setLevel(logging.WARNING)
    if not shutil.which("git"):
        print("Hace falta git para la demo.")
        return 1
    folder = Path(tempfile.mkdtemp(prefix="vca-demo-"))
    try:
        app = build(folder)
    except Exception:
        remove(folder)
        raise
    try:
        bot = Bot(app)

        def press(data: str) -> None:
            bot.handle({"callback_query": {"id": "1", "data": data, "from": {"id": 1},
                                           "message": {"message_id": 1, "chat": {"id": 1}}}})

        def work() -> None:
            task = app.tasks.next()
            while task:
                app.run_task(task)
                task = app.tasks.next()

        print("Demo de vertice-content-agent: todo pasa en una carpeta temporal, sin red ni tokens.")
        step("Lunes, 08:00 · El agente investiga y te propone temas por Telegram")
        app.enqueue("plan")
        work()
        pid, other = [p["id"] for p in app.db.proposals(["proposed"])]

        step("Descartas la segunda y le dices por qué: lo tendrá en cuenta al planificar")
        press(f"reject:{other}")
        bot.handle({"message": {"chat": {"id": 1}, "from": {"id": 1}, "text": "Ese artículo lo reviso yo este mes"}})

        step("Pulsas «Redactar» en la primera · Claude escribe, el agente valida, sube la rama y abre el PR")
        press(f"draft:{pid}")
        work()

        step("Lo lees y pulsas «Publicar» · Rama al día, CI en verde y fusión")
        press(f"publish:{pid}:{cards.draft_version((app.db.proposal(pid) or {})['draft'])}")
        work()
        app.enqueue("ci")
        work()
        path = "content/blog/copias-de-seguridad-vps.md"
        with app.site.lock():
            app.site.sync()
            print(f"  Así queda {path} en main:\n")
            print("\n".join("    " + line for line in (app.site.dir / path).read_text(encoding="utf-8").split("\n")[:16]))
            print("    …")

        step("Despliegas · El agente ve el artículo en producción")
        app.enqueue("live")
        work()

        step("Dos meses después · Ha medido el resultado y ajusta sus pesos")
        app.skipped = timedelta(days=60)
        app.enqueue("learn")
        work()
        done = (app.db.proposal(pid) or {}).get("status") == "measured"
        print("\nFin de la demo." if done else "\nLa demo no ha llegado al final: mira los avisos de arriba.")
        return 0 if done else 1
    finally:
        app.db.close()
        remove(folder)
