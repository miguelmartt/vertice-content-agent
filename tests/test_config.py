"""Configuración: valores por defecto, y un error que dice qué variable está mal."""

import unittest
from unittest import mock

from vca import util
from vca.config import Config, ConfigError
from vca.sites import build_site, markdown_preset


def config(**env):
    return Config.from_env({"VCA_TIMEZONE": "UTC", **env})


class DefaultsTest(unittest.TestCase):
    def test_020_configuration_still_means_the_same(self):
        cfg = config(VCA_SEEDS="agentes de ia, servidor mcp,", VCA_PLAN_SCHEDULE="mon 08:00", VCA_SITE_URL="https://a.es/")
        self.assertEqual((cfg.site_type, cfg.merge_method, cfg.require_ci, cfg.github_base), ("laravel", "merge", True, "main"))
        self.assertEqual((cfg.seeds, cfg.site_url, cfg.local_areas), (["agentes de ia", "servidor mcp"], "https://a.es", []))
        self.assertEqual((cfg.cooldown_days, cfg.remind_days, cfg.backups), (28, 3, 7))

    def test_missing_names_the_variables(self):
        self.assertEqual(config(VCA_TELEGRAM_TOKEN="1:a").missing("telegram", "profile"),
                         ["VCA_TELEGRAM_CHAT_ID", "VCA_BRAND", "VCA_OWNER", "VCA_AUTHOR"])

    def test_secrets_are_not_in_the_representation_of_the_environment(self):
        self.assertNotIn("valor-privado", repr(config(OTRA="valor-privado")))


class MistakesTest(unittest.TestCase):
    CASES = {
        "VCA_PROPOSALS_PER_WEEK": ("tres", "0", "-1"),
        "VCA_SUGGEST_DELAY": ("rápido", "-1"),
        "VCA_COOLDOWN_DAYS": ("-1",),
        "VCA_PLAN_SCHEDULE": ("lunes 08:00", "25:00", "08h"),
        "VCA_TELEGRAM_CHAT_ID": ("-100123", "@usuario"),
        "VCA_SITE_TYPE": ("wordpress",),
        "VCA_MERGE_METHOD": ("fast-forward",),
        "VCA_FRONT_MATTER": ("date", "=pubDate"),
        "VCA_FRONT_MATTER_EXTRA": ("author: Ana", "[1]", "3"),
    }

    def test_each_error_names_its_variable(self):
        for name, values in self.CASES.items():
            for value in values:
                with self.assertRaises(ConfigError, msg=f"{name}={value}") as caught:
                    config(**{name: value})
                self.assertIn(name, str(caught.exception))

    def test_unknown_time_zone(self):
        with mock.patch.object(util, "available_timezones", return_value={"Europe/Madrid"}), \
                self.assertRaisesRegex(ConfigError, "VCA_TIMEZONE"):
            config(VCA_TIMEZONE="Europe/Murcia")

    def test_spanish_decimals_are_understood(self):
        self.assertEqual(config(VCA_SUGGEST_DELAY="1,5").suggest_delay, 1.5)


class MarkdownTest(unittest.TestCase):
    def test_presets_can_be_adjusted(self):
        preset = markdown_preset(config(
            VCA_SITE_TYPE="astro", VCA_CONTENT_DIR="/src/posts/", VCA_POST_URL="/articulos/{slug}/",
            VCA_FRONT_MATTER="date=fecha, modified=", VCA_FRONT_MATTER_EXTRA='{"author": "Ana"}'))
        self.assertEqual((preset.content_dir, preset.post_url, preset.extra["author"]), ("src/posts", "/articulos/{slug}/", "Ana"))
        self.assertEqual(preset.fields["date"], "fecha")
        self.assertNotIn("modified", preset.fields)

    def test_mistakes_are_explained(self):
        for env, text in (({"VCA_FRONT_MATTER": "fecha=date"}, "no conozco fecha"), ({"VCA_FRONT_MATTER": "title="}, "title no puede quedarse sin clave"),
                          ({"VCA_POST_URL": "/{titulo}"}, "VCA_POST_URL: solo valen"), ({"VCA_POST_URL": "/blog/"}, "tiene que llevar {slug}"),
                          ({"VCA_POST_URL": "blog/{slug}"}, "tiene que empezar por /"), ({"VCA_CONTENT_FILE": "{slug"}, "VCA_CONTENT_FILE")):
            with self.assertRaises(ConfigError, msg=str(env)) as caught:
                markdown_preset(config(VCA_SITE_TYPE="hugo", **env))
            self.assertIn(text, str(caught.exception))

    def test_each_type_builds_its_site(self):
        names = {kind: type(build_site(config(VCA_SITE_TYPE=kind))).__name__ for kind in ("laravel", "astro", "hugo", "jekyll", "markdown")}
        self.assertEqual(names, {"laravel": "LaravelSite", **dict.fromkeys(("astro", "hugo", "jekyll", "markdown"), "MarkdownSite")})


if __name__ == "__main__":
    unittest.main()
