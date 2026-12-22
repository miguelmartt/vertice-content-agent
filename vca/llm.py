"""Claude Code en modo no interactivo, con tu suscripción.

En el VPS se autentica con CLAUDE_CODE_OAUTH_TOKEN (sale de `claude setup-token`
en tu ordenador). Se ejecuta sin herramientas (`--tools ""`), sin MCP, sin
ajustes de usuario ni de proyecto y en una carpeta vacía: solo genera texto,
validado contra un JSON Schema. Gasta del cupo de la suscripción, no de la API.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .db import DB
from .http import redact
from .util import child_env, now


def claude_env() -> Dict[str, str]:
    """Solo lo que Claude Code necesita: ni los tokens del agente ni ANTHROPIC_API_KEY (siempre la suscripción)."""
    return child_env("DISABLE_AUTOUPDATER", prefixes=("CLAUDE_",))


# Cómo se distingue un fallo pasajero de Claude Code (saturación, red, cupo) de uno que se repetiría igual.
LIMIT_RE = re.compile(r"(?:usage|session|weekly|rate)[ -]?limit|limit reached|hit your .{0,20}limit|\b429\b", re.I)
BUSY_RE = re.compile(r"overloaded|timed? ?out|temporarily|connection|network|ECONN|ENOTFOUND|\b(?:500|502|503|504|529)\b", re.I)
LIMIT_WAIT = 3600


class LLMError(Exception):
    def __init__(self, message: str, transient: bool = False, retry_after: int = 0):
        super().__init__(message)
        self.transient = transient
        self.retry_after = retry_after

    @classmethod
    def from_output(cls, message: str, detail: str) -> "LLMError":
        if LIMIT_RE.search(detail):
            return cls(message, transient=True, retry_after=LIMIT_WAIT)
        return cls(message, transient=bool(BUSY_RE.search(detail)))


def seconds_to_tomorrow(moment: datetime) -> int:
    tomorrow = (moment + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    return int((tomorrow - moment).total_seconds())


class LLM:
    def __init__(self, claude_bin: str, sandbox: Path, db: DB, tz: str, max_calls_per_day: int,
                 timeout: int, runner: Callable[..., Any] = subprocess.run):
        self.claude_bin = claude_bin
        self.sandbox = Path(sandbox)
        self.db = db
        self.tz = tz
        self.max_calls_per_day = max_calls_per_day
        self.timeout = timeout
        self.runner = runner

    def calls_left_today(self) -> int:
        return max(0, self.max_calls_per_day - self.db.llm_calls_on(now(self.tz).date().isoformat()))

    def run(self, task: str, system: str, prompt: str, schema: Dict[str, Any], model: str,
            timeout: Optional[int] = None) -> Dict[str, Any]:
        if self.calls_left_today() <= 0:
            raise LLMError(f"Tope diario de {self.max_calls_per_day} llamadas a Claude alcanzado",
                           transient=True, retry_after=seconds_to_tomorrow(now(self.tz)))
        self.sandbox.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.claude_bin, "-p",
            "--output-format", "json",
            "--json-schema", json.dumps(schema, ensure_ascii=False),
            "--tools", "",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--no-session-persistence",
            "--model", model,
            "--system-prompt", system,
        ]
        started = time.monotonic()
        error: Optional[str] = None
        cost: Optional[float] = None
        try:
            proc = self.runner(
                cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                timeout=timeout or self.timeout, cwd=str(self.sandbox), env=claude_env(),
            )
            data = parse_object(proc.stdout) or {}
            cost = data.get("total_cost_usd")
            if proc.returncode != 0 or data.get("is_error") or data.get("subtype") != "success":
                detail = redact(str(data.get("result") or (proc.stderr or proc.stdout or "").strip()[-400:]))
                error = f"Claude Code ha fallado ({data.get('subtype') or proc.returncode}): {detail}"
                raise LLMError.from_output(error, detail)
            output = data.get("structured_output")
            if not isinstance(output, dict):
                output = parse_object(data.get("result"))
            if output is None:
                error = "Claude Code no ha devuelto JSON estructurado"
                raise LLMError(error, transient=True)
            return output
        except subprocess.TimeoutExpired:
            error = f"Claude Code no ha respondido en {timeout or self.timeout} s"
            raise LLMError(error, transient=True) from None
        except FileNotFoundError:
            error = f"No encuentro el binario de Claude Code: {self.claude_bin}"
            raise LLMError(error) from None
        finally:
            self.db.log_llm(
                now(self.tz), task, error is None,
                int((time.monotonic() - started) * 1000), cost, error,
            )


def parse_object(text: Any) -> Optional[Dict[str, Any]]:
    """El objeto JSON de un texto, o None si no es JSON o no es un objeto."""
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None
