"""Línea de órdenes: `python -m vca <orden>` (en el servidor, `vca <orden>`)."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Callable, List, Optional

from . import __version__, http
from .config import Config, ConfigError, load_env_file
from .core import PartialError
from .gsc import authorize, load_client_secrets
from .llm import LLMError
from .scheduler import next_due, parse
from .sites import SiteError
from .telegram import plain
from .util import child_env, fmt_num, plural

if TYPE_CHECKING:
    from .app import App


class SafeFormatter(logging.Formatter):
    """Tapa los secretos de todo lo que va al registro, también los de la traza de un error."""

    def format(self, record: logging.LogRecord) -> str:
        return http.redact(super().format(record))


def setup_logging() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(SafeFormatter("%(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def cmd_run(cfg: Config) -> int:
    from .app import App

    missing = cfg.missing("telegram", "gsc", "profile") + ([] if cfg.dry_run else cfg.missing("github"))
    if missing:
        print("Faltan variables: " + ", ".join(missing), file=sys.stderr)
        return 2
    app = App(cfg)

    def stop(*_: object) -> None:
        app.stop.set()
        app.wake.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    return 0 if app.run_forever() else 1


class Checklist:
    """Las líneas de `vca check`: ✔ bien, ✘ hay que arreglarlo, · solo informa."""

    def __init__(self) -> None:
        self.ok = True

    def line(self, passed: bool, label: str, detail: str = "") -> None:
        self.ok = self.ok and passed
        print(f"{'✔' if passed else '✘'} {label}{': ' + detail if detail else ''}")

    def note(self, text: str) -> None:
        print(f"· {text}")

    def attempt(self, label: str, action: Callable[[], str]) -> None:
        """Ejecuta una comprobación y apunta lo que devuelve, o el error."""
        try:
            self.line(True, label, action())
        except Exception as exc:
            self.line(False, label, http.redact(str(exc))[:300])


def cmd_check(cfg: Config, claude: bool = False) -> int:
    """Comprueba configuración y conexiones sin cambiar nada (salvo clonar la web en el estado).

    Con `claude`, además hace una llamada real mínima a Claude Code (gasta una del cupo diario).
    """
    from .app import App

    report = Checklist()
    print(f"vertice-content-agent {__version__}" + (" · modo de prueba (VCA_DRY_RUN)" if cfg.dry_run else ""))
    for feature in ("telegram", "gsc", "github", "profile"):
        missing = cfg.missing(feature)
        report.line(not missing, f"Variables de {feature}", ", ".join(missing) if missing else "completas")

    def version(binary: str) -> str:
        path = shutil.which(binary)
        if not path:
            raise RuntimeError(f"no encuentro {binary}")
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=60, env=child_env())
        text = (out.stdout or out.stderr).strip()
        if out.returncode != 0:
            raise RuntimeError(text[-200:] or f"{binary} ha fallado")
        return text.splitlines()[0] if text else ""

    report.attempt("git", lambda: version(cfg.git_bin))
    if cfg.site_type == "laravel":
        report.attempt("PHP", lambda: version(cfg.php_bin))
    report.attempt("Claude Code", lambda: version(cfg.claude_bin))
    token = bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))
    report.line(token, "CLAUDE_CODE_OAUTH_TOKEN", "definido" if token else "falta (sale de `claude setup-token`)")

    app = App(cfg)
    if cfg.telegram_token:
        report.attempt("Telegram", lambda: check_telegram(app, report))
    if app.gsc:
        report.attempt("Search Console", lambda: check_gsc(app))
    if cfg.github_token:
        report.attempt("GitHub", lambda: check_github(app, report))
        report.attempt("CI de la web", lambda: check_ci(app, report))
    report.attempt("Web", lambda: check_site(app))
    if cfg.site_url and cfg.site_type != "laravel" and report.ok:
        check_page(app, report)
    if claude:
        report.attempt("Claude Code responde", lambda: check_claude(app))

    report.note(f"Claude: {app.llm.calls_left_today()} llamadas disponibles hoy (tope {cfg.llm_max_calls_per_day})")
    for name, label in (("plan", "Próximo plan"), ("learn", "Próximo repaso diario"), ("report", "Próximo informe")):
        report.note(f"{label}: {next_due(parse(app.schedules()[name]), app.now()).strftime('%d-%m-%Y %H:%M')}")
    return 0 if report.ok else 1


def check_telegram(app: "App", report: Checklist) -> str:
    me = app.tg.me()
    if me.get("can_join_groups"):
        report.note("El bot puede entrar en grupos. No obedece a nadie más que a ti, pero puedes impedirlo en "
                    "@BotFather con /setjoingroups")
    return f"@{me.get('username')}"


def check_gsc(app: "App") -> str:
    end = app.today() - timedelta(days=2)
    rows = app.require_gsc().query(end - timedelta(days=6), end, ["query"], row_limit=5)
    return f"{app.cfg.gsc_site}, {len(rows)} consultas de muestra"


def check_github(app: "App", report: Checklist) -> str:
    info = app.github.repo_info()
    expires = app.github.token_expires()
    if expires is None:
        report.note("El token de GitHub no caduca. Si se filtra, valdrá para siempre: mejor uno con fecha, "
                    "el agente avisa dos semanas antes")
    else:
        report.note(f"El token de GitHub caduca el {expires.strftime('%d-%m-%Y')}")
    return f"{info.get('full_name')} (rama por defecto {info.get('default_branch')})"


def check_ci(app: "App", report: Checklist) -> str:
    base = app.cfg.github_base
    try:
        ci = app.github.checks(app.github.head_sha(base))
    except http.HttpError as exc:
        raise RuntimeError(f"{exc} (¿falta Actions en lectura en el token?)") from None
    if not ci["total"] and app.cfg.require_ci:
        report.note(f"El último commit de {base} no tiene comprobaciones. Si tu web no tiene CI, define VCA_REQUIRE_CI=0: "
                    "si no, el agente las espera y no fusiona")
    via = "GitHub Actions" if ci["source"] == "actions" else "check runs"
    return f"{plural(ci['total'], 'comprobación', 'comprobaciones')} en {base}, por {via}"


def check_site(app: "App") -> str:
    with app.site.lock():
        app.site.sync()
        site = app.site.load()
    return (f"{app.cfg.site_type}, {plural(len(site.posts), 'artículo', 'artículos')}, "
            f"{plural(len(site.services), 'servicio', 'servicios')}, {plural(len(site.projects), 'proyecto', 'proyectos')}, "
            f"{plural(len(site.pages), 'página enlazable', 'páginas enlazables')}")


def check_page(app: "App", report: Checklist) -> None:
    """Si la dirección que calcula el agente para un artículo existe: así se ve si VCA_POST_URL está bien puesta."""
    posts = app.site.load().posts
    if not posts:
        return
    url = app.url(posts[-1]["path"])  # el más antiguo: seguro que ya está desplegado
    try:
        http.request("GET", url, timeout=20, retries=1)
        report.note(f"Los artículos se ven donde los busco: {url}")
    except http.HttpError as exc:
        report.note(f"No encuentro un artículo publicado en {url} (HTTP {exc.status}): revisa VCA_POST_URL")


def check_claude(app: "App") -> str:
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    result = app.llm.run("check", "Responde solo con el JSON pedido.", "Devuelve ok = true.", schema,
                         app.cfg.model_plan, timeout=180)
    if result.get("ok") is not True:
        raise RuntimeError(f"respuesta inesperada: {result}")
    return f"modelo {app.cfg.model_plan}"


def cmd_job(cfg: Config, action: str) -> int:
    """Lanza un trabajo ahora. Si el servicio está en marcha se lo deja en la cola, para no pisarse con él."""
    from .app import App

    app = App(cfg)
    if app.running_elsewhere():
        app.enqueue(action)
        print("El servicio está en marcha: se lo dejo en la cola. El resultado te llega por Telegram.")
        return 0
    app.actions[action]()
    return 0


def cmd_status(cfg: Config) -> int:
    from .app import App

    app = App(cfg)
    print(plain(app.status_text()))
    print()
    print(plain(app.learning_text()))
    return 0


def cmd_backup(cfg: Config, output: Optional[str]) -> int:
    from .db import DB

    db = DB(cfg.db_path)
    if not cfg.db_path.exists():
        print(f"No hay base de datos en {cfg.db_path}", file=sys.stderr)
        return 1
    name = f"manual-{time.strftime('%Y%m%d-%H%M%S')}.sqlite3"
    print(db.backup(Path(output) if output else db.backup_dir / name))
    return 0


def cmd_research(cfg: Config, limit: int) -> int:
    """Investiga y muestra las mejores candidatas en consola, sin llamar a Claude ni a Telegram."""
    from .app import App

    app = App(cfg)
    found = app.investigate()
    print(f"{fmt_num(len(found.rows))} filas de Search Console, {found.requests} consultas de autocompletado, "
          f"{fmt_num(len(found.candidates))} candidatas\n")
    for c in found.candidates[:limit]:
        position = f"{c.position:.1f}" if c.position else "-"
        covered = f"cubre {c.covered_by}" if c.covered_by else ""
        print(f"{c.score:5.2f}  {c.keyword[:60]:60}  imp {c.impressions:5}  pos {position:>5}  auto {c.suggest_hits:2}  "
              f"{c.intent:13} {covered}")
    return 0


def cmd_gsc_auth(client_secrets: str, no_browser: bool) -> int:
    creds = load_client_secrets(client_secrets)
    token = authorize(creds["client_id"], creds["client_secret"], open_browser=not no_browser)
    print("\nAñade estas líneas a /etc/vertice-content-agent/env en el VPS:\n")
    print(f"VCA_GSC_CLIENT_ID={creds['client_id']}")
    print(f"VCA_GSC_CLIENT_SECRET={creds['client_secret']}")
    print(f"VCA_GSC_REFRESH_TOKEN={token}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="vca", description="Agente de contenido para el blog")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--env-file", help="archivo KEY=valor con la configuración (se lee como datos, sin shell)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="servicio: bot de Telegram, programador y trabajador")
    check = sub.add_parser("check", help="comprueba configuración y conexiones")
    check.add_argument("--claude", action="store_true", help="hace también una llamada real mínima a Claude Code")
    sub.add_parser("demo", help="un ciclo completo de mentira, sin red ni tokens, para ver cómo funciona")
    sub.add_parser("plan", help="investiga y manda el plan por Telegram ahora")
    research = sub.add_parser("research", help="investiga y muestra las candidatas en consola")
    research.add_argument("--limit", type=int, default=40)
    sub.add_parser("learn", help="mediciones, recordatorios y copia de seguridad ahora")
    sub.add_parser("report", help="informe de servicios y memoria de aprendizajes ahora")
    sub.add_parser("status", help="estado en consola")
    backup = sub.add_parser("backup", help="copia de seguridad de la base de datos, también con el servicio en marcha")
    backup.add_argument("--output", help="archivo de destino (por defecto, en la carpeta de estado)")
    auth = sub.add_parser("gsc-auth", help="obtiene el refresh token de Search Console (en tu ordenador)")
    auth.add_argument("--client-secrets", required=True, help="JSON del cliente OAuth «Aplicación de escritorio»")
    auth.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    setup_logging()
    if args.command == "gsc-auth":
        return cmd_gsc_auth(args.client_secrets, args.no_browser)
    if args.command == "demo":
        from .demo import run_demo

        return run_demo()
    try:
        if args.env_file:
            load_env_file(args.env_file)
        cfg = Config.from_env()
        if args.command == "run":
            return cmd_run(cfg)
        if args.command == "check":
            return cmd_check(cfg, claude=args.claude)
        if args.command == "research":
            return cmd_research(cfg, args.limit)
        if args.command == "status":
            return cmd_status(cfg)
        if args.command == "backup":
            return cmd_backup(cfg, args.output)
        return cmd_job(cfg, args.command)
    except OSError as exc:
        if not args.env_file or exc.filename != args.env_file:
            raise
        print(f"No puedo leer {args.env_file}: {exc.strerror}", file=sys.stderr)
        return 2
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    except (http.HttpError, SiteError, LLMError, PartialError, RuntimeError) as exc:
        print(f"Error: {http.redact(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
