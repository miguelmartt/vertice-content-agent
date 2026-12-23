"""Las webs que el agente sabe leer y escribir."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict

from ..config import Config, ConfigError
from .base import ManualChanges, NothingToPublish, OwnVersion, Site, SiteData, SiteError
from .laravel import LaravelSite
from .markdown import PRESETS, MarkdownSite, Preset, fill
from .sitemap import known_paths

__all__ = ["ManualChanges", "NothingToPublish", "OwnVersion", "Site", "SiteData", "SiteError", "build_site"]

FIELDS = ("title", "description", "date", "modified", "category", "excerpt", "keywords")


def markdown_preset(cfg: Config) -> Preset:
    """Las costumbres del generador con los cambios de la configuración."""
    base = PRESETS[cfg.site_type]
    unknown = sorted(set(cfg.front_matter) - set(FIELDS))
    if unknown:
        raise ConfigError(f"VCA_FRONT_MATTER: no conozco {', '.join(unknown)}. Los campos son: {', '.join(FIELDS)}")
    fields = {name: key for name, key in {**base.fields, **cfg.front_matter}.items() if key}
    missing = [name for name in ("title", "description", "date") if name not in fields]
    if missing:
        raise ConfigError(f"VCA_FRONT_MATTER: {', '.join(missing)} no puede quedarse sin clave")
    preset = replace(
        base,
        content_dir=cfg.content_dir or base.content_dir,
        content_file=cfg.content_file or base.content_file,
        post_url=cfg.post_url or base.post_url,
        fields=fields,
        extra={**base.extra, **cfg.front_matter_extra},
    )
    for name, pattern in (("VCA_CONTENT_FILE", preset.content_file), ("VCA_POST_URL", preset.post_url)):
        try:
            fill(pattern, "slug", "2026-01-01")
        except (KeyError, IndexError, ValueError):
            raise ConfigError(f"{name}: solo valen {{slug}}, {{date}}, {{year}}, {{month}}, {{day}}, "
                              "{category} y {categories}") from None
        if "{slug}" not in pattern:
            raise ConfigError(f"{name} tiene que llevar {{slug}}")
    if not preset.post_url.startswith("/"):
        raise ConfigError("VCA_POST_URL tiene que empezar por /")
    return preset


def build_site(cfg: Config) -> Site:
    common: Dict[str, Any] = {
        "directory": cfg.site_dir, "repo": cfg.github_repo, "token": cfg.github_token, "base": cfg.github_base,
        "git_bin": cfg.git_bin, "author_name": cfg.git_author_name, "author_email": cfg.git_author_email,
    }
    if cfg.site_type == "laravel":
        return LaravelSite(**common, php_bin=cfg.php_bin)
    return MarkdownSite(
        **common, preset=markdown_preset(cfg), profile=cfg.site_profile, categories=cfg.categories,
        configured=[name for name, key in cfg.front_matter.items() if key],
        sitemap=(lambda: known_paths(cfg.site_url, cfg.site_dir.parent / "sitemap.json")) if cfg.site_url else None,
    )
