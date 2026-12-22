"""Cliente HTTP mínimo con la librería estándar, reintentos y errores sin secretos."""

from __future__ import annotations

import http.client
import json
import re
import string
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any, Dict, Mapping, Optional, Tuple

USER_AGENT = "vertice-content-agent (+https://github.com/miguelmartt/vertice-content-agent)"
RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_UNPACKED = 50_000_000  # lo que puede medir un sitemap

SECRET_PATTERNS = [
    (re.compile(r"bot\d+:[A-Za-z0-9_-]+"), "bot***"),
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}"), "***"),
    (re.compile(r"(?i)(bearer|token|basic)\s+[A-Za-z0-9._~+/=-]+"), r"\1 ***"),
    (re.compile(r"github_pat_[A-Za-z0-9_]+|gh[pousr]_[A-Za-z0-9]+"), "***"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]+"), "***"),
    (re.compile(r"1//[A-Za-z0-9_-]{20,}|ya29\.[A-Za-z0-9._-]+|GOCSPX-[A-Za-z0-9_-]+"), "***"),
]


def redact(text: str) -> str:
    """Quita tokens (Telegram, GitHub, Claude, Google) y cabeceras de autorización de un texto."""
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class _NoAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """Si una redirección cambia de host o de esquema, no le pasa la cabecera Authorization."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        old, target = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if new is not None and (old.scheme, old.netloc) != (target.scheme, target.netloc):
            new.remove_header("Authorization")
        return new


_opener = urllib.request.build_opener(_NoAuthOnRedirect)


class HttpError(Exception):
    def __init__(self, status: int, body: str, url: str, hint: str = ""):
        self.status = status
        self.body = body
        self.url = redact(url.split("?", 1)[0])
        super().__init__(f"{hint + ' ' if hint else ''}HTTP {status} en {self.url}: {redact(body[:300])}")

    @property
    def transient(self) -> bool:
        """Sin conexión (0), demasiadas peticiones o fallo del servidor: merece otro intento más tarde."""
        return self.status in (0, 408, 425, 429) or self.status >= 500


def ascii_url(url: str) -> str:
    """La dirección con las tildes, eñes y espacios de la ruta codificados, como hace un navegador."""
    parts = urllib.parse.urlsplit(url)
    encoded = {name: urllib.parse.quote(getattr(parts, name), safe=string.punctuation) for name in ("path", "query")}
    return urllib.parse.urlunsplit(parts._replace(**encoded))


def unpacked(body: bytes) -> bytes:
    """El cuerpo sin comprimir: hay servidores que mandan gzip sin pedírselo, y sitemaps guardados en `.gz`."""
    if body[:2] != b"\x1f\x8b":
        return body
    try:
        return zlib.decompressobj(wbits=31).decompress(body, MAX_UNPACKED)
    except zlib.error:
        return body


def request(method: str, url: str, **kwargs: Any) -> Tuple[int, bytes]:
    status, body, _ = exchange(method, url, **kwargs)
    return status, body


def exchange(
    method: str,
    url: str,
    *,
    params: Optional[Mapping[str, Any]] = None,
    data: Optional[Mapping[str, Any]] = None,
    json_body: Any = None,
    body: Optional[bytes] = None,
    headers: Optional[Mapping[str, str]] = None,
    timeout: float = 30,
    retries: int = 2,
    backoff: float = 2.0,
) -> Tuple[int, bytes, Mapping[str, str]]:
    """Estado, cuerpo y cabeceras de la respuesta."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    url = ascii_url(url)
    hdrs: Dict[str, str] = {"User-Agent": USER_AGENT}
    hdrs.update(headers or {})
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
    elif data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")

    attempt = 0
    while True:
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        delay = backoff * (2 ** attempt)
        try:
            try:
                with _opener.open(req, timeout=timeout) as resp:
                    return resp.status, unpacked(resp.read()), resp.headers
            except urllib.error.HTTPError as exc:
                with exc:  # el error lleva dentro la respuesta: se lee y se cierra
                    error = HttpError(exc.code, exc.read().decode("utf-8", errors="replace"), url)
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                if retry_after and retry_after.isdigit():
                    delay = float(retry_after)
        except (OSError, http.client.HTTPException) as exc:  # sin conexión, o cortada antes de acabar la respuesta
            error = HttpError(0, str(getattr(exc, "reason", exc)), url)
        if attempt >= retries or error.status not in RETRY_STATUS | {0}:
            raise error
        time.sleep(min(delay, 60))
        attempt += 1


def request_json(method: str, url: str, **kwargs: Any) -> Any:
    _, payload = request(method, url, **kwargs)
    if not payload:
        return None
    return json.loads(payload.decode("utf-8"))
