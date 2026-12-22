"""La línea de órdenes, el bucle del servicio y la demo."""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import vca
from tests.helpers import SITE_URL, AppCase
from vca import __main__ as cli
from vca.http import HttpError

ROOT = Path(__file__).resolve().parent.parent


class CliCase(AppCase):
    def run_cli(self, *argv, **env):
        """Ejecuta `vca …` en este proceso, con la configuración del agente de prueba. Devuelve código, salida y errores."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {**self.app.cfg.env, **env}), mock.patch("vca.app.App", return_value=self.app), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class CommandsTest(CliCase):
    def test_mistakes_are_explained_in_one_line(self):
        missing = str(self.tmp / "no-existe")
        cases = [
            (("--env-file", missing, "status"), {}, 2, "No puedo leer"),
            (("status",), {"VCA_MIN_WORDS": "muchas"}, 2, "VCA_MIN_WORDS"),
            (("run",), {"VCA_BRAND": "", "VCA_GSC_SITE": ""}, 2, "Faltan variables: VCA_GSC_CLIENT_ID"),
        ]
        for argv, env, expected, text in cases:
            code, _, err = self.run_cli(*argv, **env)
            self.assertEqual((code, len(err.strip().splitlines())), (expected, 1), argv)
            self.assertIn(text, err)

    def test_a_failure_is_explained_without_a_traceback_or_secrets(self):
        self.gsc.fail("query", HttpError(403, "token ghp_secreto sin permiso", "https://searchconsole.googleapis.com/x"))
        code, _, err = self.run_cli("research")
        self.assertEqual(code, 1)
        self.assertIn("Error: HTTP 403", err)
        self.assertNotIn("secreto", err)

    def test_env_file(self):
        path = self.tmp / "env"
        path.write_text('VCA_MIN_WORDS="pocas"\n', encoding="utf-8")
        self.assertEqual(self.run_cli("--env-file", str(path), "status")[0], 2)

    def test_status_and_research_are_plain_text(self):
        code, out, _ = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn(f"Estado · v{vca.__version__}", out)
        self.assertNotIn("<b>", out)
        code, out, _ = self.run_cli("research", "--limit", "1")
        self.assertIn("software de gestion a medida", out)
        self.assertNotIn("npm o pnpm", out)

    def test_backup(self):
        code, out, _ = self.run_cli("backup", "--output", str(self.tmp / "mi-copia.sqlite3"))
        self.assertEqual((code, Path(out.strip()).name), (0, "mi-copia.sqlite3"))
        self.assertTrue((self.tmp / "mi-copia.sqlite3").exists())
        self.assertIn("manual-", self.run_cli("backup")[1])
        code, _, err = self.run_cli("backup", VCA_STATE_DIR=str(self.tmp / "otro"))
        self.assertEqual(code, 1)
        self.assertIn("No hay base de datos", err)

    def test_job_runs_here_or_is_left_to_the_service(self):
        self.assertEqual(self.run_cli("plan")[0], 0)
        self.assertEqual(self.llm.tasks(), ["plan"])
        self.db.set_meta("heartbeat", (self.clock - timedelta(minutes=2)).isoformat())
        self.assertIn("se lo dejo en la cola", self.run_cli("plan")[1])
        self.assertEqual(([t.action for t in self.app.tasks.pending()], self.llm.tasks()), (["plan"], ["plan"]))


class CheckTest(CliCase):
    ENV = {"VCA_GSC_CLIENT_ID": "id", "VCA_GSC_CLIENT_SECRET": "secreto", "VCA_GSC_REFRESH_TOKEN": "r"}

    def check(self, *argv, **env):
        def run(cmd, **kwargs):
            return SimpleNamespace(stdout=f"{cmd[0]} 1.0\n", stderr="", returncode=0)

        with mock.patch.object(cli.shutil, "which", side_effect=lambda b: b), mock.patch.object(cli.subprocess, "run", side_effect=run):
            code, out, _ = self.run_cli("check", *argv, CLAUDE_CODE_OAUTH_TOKEN="sk-ant-x", **env)
        return code, out

    def test_everything_in_place(self):
        code, out = self.check()
        self.assertEqual(code, 0, out)
        for text in ("✔ Telegram: @mi_bot", "✔ GitHub: owner/site", "✔ CI de la web: 3 comprobaciones en main",
                     "✔ Web: laravel, 2 artículos, 2 servicios, 1 proyecto", "· Próximo plan: 09-11-2026 08:00"):
            self.assertIn(text, out)
        self.assertNotIn("✘", out)

    def test_risks_are_mentioned_without_failing(self):
        self.tg.groups = True
        self.github.ci = {**self.github.ci, "total": 0}
        code, out = self.check()
        self.assertEqual(code, 0)
        for text in ("/setjoingroups", "El token de GitHub no caduca", "VCA_REQUIRE_CI=0"):
            self.assertIn(text, out)
        self.github.expires = date(2027, 3, 1)
        self.assertIn("El token de GitHub caduca el 01-03-2027", self.check()[1])

    def test_one_failure_does_not_hide_the_rest(self):
        self.gsc.fail("query", HttpError(403, "sin permiso ya29.secreto", "https://searchconsole.googleapis.com/x"))
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("✘ Search Console: HTTP 403", out)
        self.assertIn("✔ Web", out)
        self.assertNotIn("ya29.secreto", out)

    def test_real_call_to_claude_is_optional(self):
        self.check()
        self.assertEqual(self.llm.tasks(), [])
        self.assertIn("✘ Claude Code responde: respuesta inesperada", self.check("--claude")[1])
        self.assertEqual(self.llm.tasks(), ["check"])


class CheckMarkdownTest(CheckTest):
    ENV = {**CheckTest.ENV, "VCA_SITE_TYPE": "astro"}

    def test_everything_in_place(self):
        with mock.patch.object(cli.http, "request", return_value=(200, b"")) as request:
            code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertNotIn("PHP", out)
        self.assertEqual(request.call_args.args[1], f"{SITE_URL}/blog/laravel-queues-horizon-produccion")
        self.assertIn("Los artículos se ven donde los busco", out)

    def test_wrong_address_is_mentioned(self):
        with mock.patch.object(cli.http, "request", side_effect=HttpError(404, "", SITE_URL)):
            code, out = self.check()
        self.assertEqual(code, 0)
        self.assertIn("revisa VCA_POST_URL", out)

    def test_risks_are_mentioned_without_failing(self):
        with mock.patch.object(cli.http, "request", return_value=(200, b"")):
            super().test_risks_are_mentioned_without_failing()

    def test_real_call_to_claude_is_optional(self):
        with mock.patch.object(cli.http, "request", return_value=(200, b"")):
            super().test_real_call_to_claude_is_optional()


class ServiceTest(AppCase):
    def run_service(self, updates=lambda offset: time.sleep(0.01) or []):
        """El servicio de verdad, con sus hilos, durante una sola vuelta."""
        self.tg.updates = updates
        self.beats = []

        def wait(seconds=None):
            self.beats.append(self.db.get_meta("heartbeat"))
            self.app.stop.set()
            return True

        with mock.patch.object(self.app.stop, "wait", side_effect=wait), mock.patch.object(self.app, "worker_loop"):
            # El trabajador se sustituye por uno que solo espera: aquí interesa qué se pone en la cola.
            self.app.worker_loop.side_effect = lambda: [time.sleep(0.01) for _ in iter(self.app.stop.is_set, True)]  # type: ignore[attr-defined]
            return self.app.run_forever()

    def queued(self):
        return sorted(t.action for t in self.app.tasks.pending())

    def test_first_start_waits_for_its_hour(self):
        self.assertTrue(self.run_service())
        self.assertEqual(self.queued(), ["ci", "live"])
        self.assertIn("en marcha", self.tg.text())
        self.assertEqual(self.beats, [self.clock.isoformat()])
        self.assertFalse(self.app.running_elsewhere())  # al parar deja de decir que está en marcha

    def test_what_was_due_while_stopped_is_done_once(self):
        self.db.set_job("plan", self.clock - timedelta(days=15))
        self.run_service()
        self.assertEqual(self.queued(), ["ci", "live", "plan"])

    def test_a_dead_thread_stops_the_service(self):
        def die(offset):
            raise SystemExit

        self.app.stop = mock.Mock(wraps=self.app.stop)
        self.tg.updates = die
        self.app.stop.wait = lambda seconds=None: time.sleep(0.05)
        self.assertFalse(self.app.run_forever())


@unittest.skipUnless(shutil.which("git"), "hace falta git")
class DemoTest(unittest.TestCase):
    def test_whole_cycle_without_configuration(self):
        folder = tempfile.mkdtemp(prefix="vca-test-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("VCA_", "CLAUDE_"))}
        env.update(TMPDIR=folder, TEMP=folder, TMP=folder, PYTHONDONTWRITEBYTECODE="1")
        done = subprocess.run([sys.executable, "-m", "vca", "demo"], cwd=ROOT, env=env, capture_output=True, timeout=300)
        out = done.stdout.decode("utf-8")
        self.assertEqual(done.returncode, 0, out + done.stderr.decode("utf-8", "replace"))
        self.assertIn("Fin de la demo.", out)
        for text in ("PR #1", "Fusionado en main", "Ya está en producción", "a los 56 días"):
            self.assertIn(text, out)
        self.assertNotIn("⚠️ Error", out)
        self.assertNotIn("❌", out)
        self.assertEqual(os.listdir(folder), [])

    def test_version(self):
        done = subprocess.run([sys.executable, "-m", "vca", "--version"], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), vca.__version__)


if __name__ == "__main__":
    unittest.main()
