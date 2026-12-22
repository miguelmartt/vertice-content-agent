"""Utilidades de texto, fechas y formato."""

from __future__ import annotations

import math
import os
import re
import unicodedata
from datetime import date, datetime, timezone, tzinfo
from typing import Dict, Iterable, List, Set, Tuple
from zoneinfo import ZoneInfo, available_timezones

# Lo que necesita cualquier proceso hijo para funcionar (las de Windows, para desarrollo local).
BASE_ENV = {
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "TEMP", "TMP",
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATHEXT", "COMSPEC",
}


def child_env(*extra: str, prefixes: Tuple[str, ...] = ()) -> Dict[str, str]:
    """Entorno mínimo para un subproceso: sin los tokens del agente que no le hacen falta."""
    keys = BASE_ENV | set(extra)
    return {k: v for k, v in os.environ.items() if k.upper() in keys or k.startswith(prefixes)}


def is_transient(exc: BaseException) -> bool:
    """Fallos que se arreglan esperando (red, límites, servicio caído): se reintentan solos."""
    return bool(getattr(exc, "transient", False))


STOPWORDS = {
    "a", "al", "ante", "con", "como", "cual", "cuales", "cuando", "de", "del", "desde",
    "donde", "el", "en", "entre", "es", "esta", "este", "esto", "hay", "la", "las", "le",
    "lo", "los", "mas", "me", "mi", "mis", "muy", "no", "o", "os", "para", "pero", "por",
    "que", "se", "sea", "ser", "si", "sin", "sobre", "son", "su", "sus", "te", "tu", "tus",
    "un", "una", "uno", "unos", "unas", "y", "ya", "yo", "the", "and", "for", "of", "to",
    "vs", "versus",
}


def zone(tz: str) -> tzinfo:
    """Zona horaria; si el sistema no trae la base de datos (Windows), la local."""
    if tz.upper() == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(tz)
    except Exception:
        return datetime.now().astimezone().tzinfo or timezone.utc


def zone_exists(tz: str) -> bool:
    """Si la zona es válida; sin base de datos de zonas (Windows) no se puede saber y se da por buena."""
    known = available_timezones()
    return not known or tz in known


def now(tz: str) -> datetime:
    return datetime.now(zone(tz))


def today(tz: str) -> date:
    return now(tz).date()


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def normalize(text: str) -> str:
    """Minúsculas, sin tildes y con los espacios colapsados."""
    text = strip_accents(text.lower())
    text = re.sub(r"[^a-z0-9ñ+#. ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def tokens(text: str) -> Set[str]:
    return {t for t in normalize(text).replace(".", " ").split() if len(t) > 1 and t not in STOPWORDS}


def jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def stems(text: str) -> Set[str]:
    """Raíces aproximadas: «automatizar procesos» y «automatización de procesos» hablan de lo mismo."""
    return {(t[:-1] if len(t) > 3 and t.endswith("s") else t)[:6] for t in tokens(text)}


def same_topic(a: str, b: str) -> bool:
    return jaccard(stems(a), stems(b)) >= 0.6


def collapse(text: str) -> str:
    """Todo en una línea y sin caracteres de control."""
    return re.sub(r"[\s\x00-\x1f\x7f]+", " ", text).strip()


def comparable(text: str) -> str:
    """Solo letras y cifras en minúscula: compara textos sin que estorben comillas, guiones ni espacios."""
    return re.sub(r"[\W_]+", " ", text.lower()).strip()


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", strip_accents(text.lower())).strip("-")
    return re.sub(r"-{2,}", "-", slug)[:60].strip("-")


SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def word_count(texts: Iterable[str]) -> int:
    return sum(len(re.findall(r"\w+", t)) for t in texts)


def reading_time(words: int) -> str:
    return f"{max(3, math.ceil(words / 200))} min"


def fmt_num(value: float, decimals: int = 0) -> str:
    """Número con formato español: 1.234 o 7,5."""
    if decimals == 0:
        return f"{round(value):,}".replace(",", ".")
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def fmt_delay(seconds: float) -> str:
    """Una espera en palabras: 15 min, 2 h o 3 días."""
    if seconds < 5400:
        return f"{max(1, round(seconds / 60))} min"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} h"
    return f"{round(seconds / 86400)} días"


def plural(count: int, one: str, many: str) -> str:
    return f"{fmt_num(count)} {one if count == 1 else many}"


def days_ago(days: int) -> str:
    return f"hace {plural(days, 'día', 'días')}" if days > 0 else "hoy"


def split_message(text: str, limit: int = 3900) -> List[str]:
    """Trocea un mensaje largo por párrafos para no pasar del límite de Telegram."""
    if len(text) <= limit:
        return [text]
    parts: List[str] = []
    current = ""
    for block in text.split("\n"):
        candidate = f"{current}\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            parts.append(current)
        while len(block) > limit:
            parts.append(block[:limit])
            block = block[limit:]
        current = block
    if current:
        parts.append(current)
    return parts
