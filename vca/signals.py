"""Señales que salen de cruzar datos de Search Console: poco CTR, páginas que compiten entre sí y caídas."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

from .drafts import clean_path
from .util import normalize

# CTR orientativo en las diez primeras posiciones. Solo sirve para ver lo que queda muy por debajo.
EXPECTED_CTR = (0.28, 0.15, 0.11, 0.08, 0.06, 0.045, 0.035, 0.03, 0.025, 0.02)
MIN_EXPECTED_CLICKS = 3     # con menos, no tener clics puede ser casualidad

MIN_RIVAL_IMPRESSIONS = 10
MIN_RIVAL_SHARE = 0.2

MIN_FALL_IMPRESSIONS = 50
FALL_RATIO = 0.6


@dataclass
class PageStats:
    impressions: int = 0
    clicks: int = 0
    position: Optional[float] = None


def page_path(url: str) -> str:
    return clean_path(urlsplit(url).path or "/")


def by_page(rows: Iterable[Mapping[str, Any]]) -> Dict[str, PageStats]:
    """Totales por ruta. Junta las variantes de una misma página (con ancla, con www, con barra final)."""
    pages: Dict[str, PageStats] = {}
    weighted: Dict[str, float] = {}
    for row in rows:
        path = page_path(row["page"])
        page = pages.setdefault(path, PageStats())
        page.impressions += int(row["impressions"])
        page.clicks += int(row["clicks"])
        weighted[path] = weighted.get(path, 0.0) + float(row.get("position") or 0) * int(row["impressions"])
    for path, page in pages.items():
        if page.impressions:
            page.position = round(weighted[path] / page.impressions, 1)
    return pages


def low_ctr(impressions: int, clicks: int, position: Optional[float]) -> bool:
    """Sale en la primera página, pero entra menos de la mitad de la gente que cabría esperar."""
    if not position or position > 10.5:
        return False
    expected = impressions * EXPECTED_CTR[min(10, max(1, round(position))) - 1]
    return expected >= MIN_EXPECTED_CLICKS and clicks < expected / 2


def rivals(rows: Iterable[Mapping[str, Any]], slug_at: Callable[[str], str]) -> List[Dict[str, Any]]:
    """Búsquedas en las que dos o más artículos del blog se reparten las impresiones (canibalización)."""
    queries: Dict[str, Dict[str, int]] = {}
    names: Dict[str, str] = {}
    for row in rows:
        slug = slug_at(page_path(row["page"]))
        if slug:
            key = normalize(row["query"])
            names.setdefault(key, row["query"])
            articles = queries.setdefault(key, {})
            articles[slug] = articles.get(slug, 0) + int(row["impressions"])
    found = []
    for key, articles in queries.items():
        total = sum(articles.values())
        competing = {slug: count for slug, count in articles.items()
                     if count >= MIN_RIVAL_IMPRESSIONS and count >= total * MIN_RIVAL_SHARE}
        if len(competing) > 1:
            found.append({"consulta": names[key], "impresiones": total,
                          "articulos": dict(sorted(competing.items(), key=lambda kv: kv[1], reverse=True))})
    return sorted(found, key=lambda item: item["impresiones"], reverse=True)


def falling(now: Mapping[str, PageStats], before: Mapping[str, PageStats]) -> Dict[str, Tuple[int, int]]:
    """Páginas que han perdido más del 40 % de sus impresiones frente al periodo anterior: ruta → (antes, ahora)."""
    out = {}
    for path, old in before.items():
        current = now[path].impressions if path in now else 0
        if old.impressions >= MIN_FALL_IMPRESSIONS and current < old.impressions * FALL_RATIO:
            out[path] = (old.impressions, current)
    return out
