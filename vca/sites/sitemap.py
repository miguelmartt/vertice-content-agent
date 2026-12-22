"""Páginas publicadas según el sitemap de la web: sirven para saber a qué se puede enlazar."""

from __future__ import annotations

import html
import json
import logging
import re
from pathlib import Path
from typing import Callable, List, Set, Tuple
from urllib.parse import urlsplit

from .. import http
from ..util import is_transient

log = logging.getLogger("vca.site")

MAX_FILES = 6
MAX_PAGES = 2000
# Listados que existen pero a los que no tiene sentido enlazar desde un artículo.
LISTING_RE = re.compile(r"/(?:tags?|categor(?:y|ies|ia|ias)|authors?|page|pagina)(?:/|$)", re.I)


def _fetch(url: str) -> Tuple[int, bytes]:
    return http.request("GET", url, timeout=20, retries=1)


def known_paths(site_url: str, cache: Path, fetch: Callable[[str], Tuple[int, bytes]] = _fetch) -> List[str]:
    """Las rutas del sitemap o, si la web no responde, las de la última vez: sin ellas parecerían rotos enlaces buenos."""
    try:
        paths = sitemap_paths(site_url, fetch)
    except http.HttpError as exc:
        log.warning("La web no responde y uso el último sitemap que leí: %s", exc)
        return list(json.loads(cache.read_text(encoding="utf-8"))) if cache.is_file() else []
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(paths), encoding="utf-8")
    return paths


def sitemap_paths(site_url: str, fetch: Callable[[str], Tuple[int, bytes]] = _fetch) -> List[str]:
    """Rutas del sitemap (el de robots.txt o el de siempre), siguiendo un índice si lo hay. Si no tiene, ninguna."""
    host = urlsplit(site_url).netloc

    def read(url: str) -> str:
        try:
            return fetch(url)[1].decode("utf-8", errors="replace")
        except http.HttpError as exc:
            if is_transient(exc):
                raise
            log.info("Sin sitemap en %s: %s", url, exc)
            return ""

    pending = re.findall(r"^\s*sitemap:\s*(\S+)", read(f"{site_url}/robots.txt"), flags=re.I | re.M)
    pending = pending or [f"{site_url}/sitemap.xml", f"{site_url}/sitemap-index.xml"]
    paths: List[str] = []
    seen: Set[str] = set()
    while pending and len(seen) < MAX_FILES:
        url = pending.pop(0)
        if url in seen or urlsplit(url).netloc != host:
            continue
        seen.add(url)
        source = read(url)
        found = [html.unescape(u) for u in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", source)]
        if "<sitemapindex" in source:
            pending = found + pending
            continue
        paths += [urlsplit(u).path or "/" for u in found if urlsplit(u).netloc == host]
    return [p for p in dict.fromkeys(paths) if not LISTING_RE.search(p)][:MAX_PAGES]
