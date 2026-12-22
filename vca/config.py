"""Configuración desde variables de entorno (en el VPS, /etc/vertice-content-agent/env)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .scheduler import ScheduleError, parse
from .util import zone_exists

SITE_TYPES = ("laravel", "astro", "hugo", "jekyll", "markdown")
MERGE_METHODS = ("merge", "squash", "rebase")


class ConfigError(Exception):
    pass


def _get(env: Mapping[str, str], name: str) -> Optional[str]:
    return (env.get(name) or "").strip() or None


def _str(env: Mapping[str, str], name: str, default: str = "") -> str:
    return _get(env, name) or default


def _int(env: Mapping[str, str], name: str, default: int, minimum: int = 1) -> int:
    raw = _get(env, name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} debe ser un número entero: {raw!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} debe ser {minimum} o más: {raw!r}")
    return value


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = _get(env, name)
    if raw is None:
        return default
    try:
        value = float(raw.replace(",", "."))
    except ValueError:
        raise ConfigError(f"{name} debe ser un número: {raw!r}") from None
    if value < 0:
        raise ConfigError(f"{name} no puede ser negativo: {raw!r}")
    return value


def _bool(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = _get(env, name)
    if raw is None:
        return default
    return raw.lower() in ("1", "true", "yes", "si", "sí", "on")


def _list(env: Mapping[str, str], name: str) -> List[str]:
    return [item.strip() for item in _str(env, name).split(",") if item.strip()]


def _choice(env: Mapping[str, str], name: str, options: Sequence[str], default: str) -> str:
    value = _str(env, name, default).lower()
    if value not in options:
        raise ConfigError(f"{name} debe ser uno de: {', '.join(options)} (vale {value!r})")
    return value


def _schedule(env: Mapping[str, str], name: str, default: str) -> str:
    value = _str(env, name, default)
    try:
        parse(value)
    except ScheduleError as exc:
        raise ConfigError(f"{name}: {exc}. Ejemplos: 07:30, mon 08:00, 1 09:00") from None
    return value


def _pairs(env: Mapping[str, str], name: str) -> Dict[str, str]:
    """`date=pubDate,modified=` → {'date': 'pubDate', 'modified': ''}"""
    out: Dict[str, str] = {}
    for item in _list(env, name):
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ConfigError(f"{name}: esperaba campo=clave y hay {item!r}")
        out[key.strip()] = value.strip()
    return out


def _json_object(env: Mapping[str, str], name: str) -> Dict[str, Any]:
    raw = _get(env, name)
    if raw is None:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise ConfigError(f'{name} debe ser un objeto JSON, por ejemplo {{"author": "Ana"}}')
    return value


# Variables obligatorias por funcionalidad. `check` y `run` las comprueban.
REQUIRED = {
    "telegram": ("VCA_TELEGRAM_TOKEN", "VCA_TELEGRAM_CHAT_ID"),
    "gsc": ("VCA_GSC_CLIENT_ID", "VCA_GSC_CLIENT_SECRET", "VCA_GSC_REFRESH_TOKEN", "VCA_GSC_SITE", "VCA_SITE_URL"),
    "github": ("VCA_GITHUB_TOKEN", "VCA_GITHUB_REPO"),
    "profile": ("VCA_BRAND", "VCA_OWNER", "VCA_AUTHOR"),
}


def load_env_file(path: str, environ: Optional[Dict[str, str]] = None) -> None:
    """Carga un archivo KEY=valor como datos, igual que EnvironmentFile= de systemd.

    No lo interpreta un shell: un valor con $, comillas invertidas o $(…) se queda tal cual.
    """
    target: Any = os.environ if environ is None else environ
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if not key.replace("_", "").isalnum() or key[0].isdigit():
                continue
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            target[key] = value


@dataclass
class Config:
    state_dir: Path
    timezone: str
    dry_run: bool
    # Conexiones
    telegram_token: str
    telegram_chat_id: str
    gsc_client_id: str
    gsc_client_secret: str
    gsc_refresh_token: str
    gsc_site: str
    github_token: str
    github_repo: str
    github_base: str
    merge_method: str
    require_ci: bool
    ci_timeout_minutes: int
    git_author_name: str
    git_author_email: str
    php_bin: str
    git_bin: str
    # Claude
    claude_bin: str
    model_plan: str
    model_draft: str
    llm_max_calls_per_day: int
    llm_timeout: int
    # La web
    site_url: str
    site_type: str
    content_dir: str
    content_file: str
    post_url: str
    front_matter: Dict[str, str]
    front_matter_extra: Dict[str, Any]
    categories: List[str]
    site_profile: str
    deploy_command: str
    brand: str
    owner: str
    author: str
    # Investigación, plan y redacción
    plan_schedule: str
    learn_schedule: str
    report_schedule: str
    proposals_per_week: int
    cooldown_days: int
    remind_days: int
    min_words: int
    seeds: List[str]
    local_areas: List[str]
    suggest_delay: float
    suggest_max_requests: int
    suggest_lang: str
    suggest_country: str
    backups: int
    env: Mapping[str, str] = field(repr=False)

    @property
    def db_path(self) -> Path:
        return self.state_dir / "vca.sqlite3"

    @property
    def site_dir(self) -> Path:
        return self.state_dir / "site"

    @property
    def sandbox_dir(self) -> Path:
        return self.state_dir / "llm-sandbox"

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None) -> "Config":
        env = dict(os.environ if environ is None else environ)
        timezone = _str(env, "VCA_TIMEZONE", "Europe/Madrid")
        if not zone_exists(timezone):
            raise ConfigError(f"VCA_TIMEZONE no es una zona horaria conocida: {timezone!r}")
        chat_id = _str(env, "VCA_TELEGRAM_CHAT_ID")
        if chat_id and not chat_id.isdigit():
            raise ConfigError("VCA_TELEGRAM_CHAT_ID debe ser el id de tu chat privado con el bot: un número positivo "
                              "(los grupos, en negativo, no valen)")
        return cls(
            state_dir=Path(_str(env, "VCA_STATE_DIR", "/var/lib/vertice-content-agent")),
            timezone=timezone,
            dry_run=_bool(env, "VCA_DRY_RUN"),
            telegram_token=_str(env, "VCA_TELEGRAM_TOKEN"),
            telegram_chat_id=chat_id,
            gsc_client_id=_str(env, "VCA_GSC_CLIENT_ID"),
            gsc_client_secret=_str(env, "VCA_GSC_CLIENT_SECRET"),
            gsc_refresh_token=_str(env, "VCA_GSC_REFRESH_TOKEN"),
            gsc_site=_str(env, "VCA_GSC_SITE"),
            github_token=_str(env, "VCA_GITHUB_TOKEN"),
            github_repo=_str(env, "VCA_GITHUB_REPO"),
            github_base=_str(env, "VCA_GITHUB_BASE", "main"),
            merge_method=_choice(env, "VCA_MERGE_METHOD", MERGE_METHODS, "merge"),
            require_ci=_bool(env, "VCA_REQUIRE_CI", True),
            ci_timeout_minutes=_int(env, "VCA_CI_TIMEOUT_MINUTES", 30),
            git_author_name=_str(env, "VCA_GIT_AUTHOR_NAME", "Content Agent"),
            git_author_email=_str(env, "VCA_GIT_AUTHOR_EMAIL", "content-agent@localhost"),
            php_bin=_str(env, "VCA_PHP_BIN", "php"),
            git_bin=_str(env, "VCA_GIT_BIN", "git"),
            claude_bin=_str(env, "VCA_CLAUDE_BIN", "claude"),
            model_plan=_str(env, "VCA_MODEL_PLAN", "sonnet"),
            model_draft=_str(env, "VCA_MODEL_DRAFT", "sonnet"),
            llm_max_calls_per_day=_int(env, "VCA_LLM_MAX_CALLS_PER_DAY", 20),
            llm_timeout=_int(env, "VCA_LLM_TIMEOUT", 900),
            site_url=_str(env, "VCA_SITE_URL").rstrip("/"),
            site_type=_choice(env, "VCA_SITE_TYPE", SITE_TYPES, "laravel"),
            content_dir=_str(env, "VCA_CONTENT_DIR").strip("/"),
            content_file=_str(env, "VCA_CONTENT_FILE").lstrip("/"),
            post_url=_str(env, "VCA_POST_URL"),
            front_matter=_pairs(env, "VCA_FRONT_MATTER"),
            front_matter_extra=_json_object(env, "VCA_FRONT_MATTER_EXTRA"),
            categories=_list(env, "VCA_CATEGORIES"),
            site_profile=_str(env, "VCA_SITE_PROFILE", "vca.json").lstrip("/"),
            deploy_command=_str(env, "VCA_DEPLOY_COMMAND"),
            brand=_str(env, "VCA_BRAND"),
            owner=_str(env, "VCA_OWNER"),
            author=_str(env, "VCA_AUTHOR"),
            plan_schedule=_schedule(env, "VCA_PLAN_SCHEDULE", "mon 08:00"),
            learn_schedule=_schedule(env, "VCA_LEARN_SCHEDULE", "07:30"),
            report_schedule=_schedule(env, "VCA_REPORT_SCHEDULE", "1 09:00"),
            proposals_per_week=_int(env, "VCA_PROPOSALS_PER_WEEK", 3),
            cooldown_days=_int(env, "VCA_COOLDOWN_DAYS", 28, minimum=0),
            remind_days=_int(env, "VCA_REMIND_DAYS", 3, minimum=0),
            min_words=_int(env, "VCA_MIN_WORDS", 900),
            seeds=_list(env, "VCA_SEEDS"),
            local_areas=_list(env, "VCA_LOCAL_AREAS"),
            suggest_delay=_float(env, "VCA_SUGGEST_DELAY", 1.0),
            suggest_max_requests=_int(env, "VCA_SUGGEST_MAX_REQUESTS", 300, minimum=0),
            suggest_lang=_str(env, "VCA_SUGGEST_LANG", "es"),
            suggest_country=_str(env, "VCA_SUGGEST_COUNTRY", "es"),
            backups=_int(env, "VCA_BACKUPS", 7, minimum=0),
            env=env,
        )

    def missing(self, *features: str) -> List[str]:
        """Variables obligatorias sin valor para las funcionalidades pedidas."""
        return [
            name
            for feature in features
            for name in REQUIRED[feature]
            if not _get(self.env, name)
        ]
