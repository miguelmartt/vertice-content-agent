"""Base de datos y cola: migración desde la 0.2.0, copias, limpieza y trabajos que sobreviven."""

import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from vca import db as storage
from vca.db import DB, KEEP_SNAPSHOTS, SCHEMA
from vca.tasks import MAX_ATTEMPTS, RETRY_DELAYS, TaskQueue

NOW = datetime(2026, 11, 2, 8, 0, tzinfo=timezone.utc)


class StorageCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vca-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def open(self, name="vca.sqlite3"):
        db = DB(self.tmp / name)
        self.addCleanup(db.close)
        return db

    def old_database(self):
        """Una base de datos de la 0.2.0 con una propuesta en cada momento de su vida."""
        conn = sqlite3.connect(self.tmp / "vca.sqlite3")
        conn.executescript(SCHEMA)
        for number, status in enumerate(("measured", "live", "review", "expired", "proposed"), start=1):
            conn.execute(
                "INSERT INTO proposals (created, updated, kind, slug, title, category, target_keyword, keywords, intent, angle, outline, "
                "rationale, features, predicted, status, feedback, draft, pr_number, live_at) VALUES "
                "(?, ?, 'new', ?, 'Título', 'Negocio', 'kw', '[\"a\"]', 'commercial', '', '[]', '', '{\"bias\": 1.0}', 0.5, ?, NULL, "
                "'{\"headline\": \"Ñandú\"}', 7, ?)",
                (NOW.isoformat(), NOW.isoformat(), f"articulo-{number}", status, NOW.isoformat() if number < 3 else None))
        conn.execute("INSERT INTO weights VALUES ('demand', 0.33)")
        conn.execute("INSERT INTO outcomes VALUES (1, 28, ?, 250, 3, 12.0, NULL, 0.6)", (NOW.isoformat(),))
        conn.execute("INSERT INTO meta VALUES ('tg_offset', '7')")
        conn.commit()
        conn.close()


class MigrationTest(StorageCase):
    def test_data_of_020_is_kept(self):
        self.old_database()
        db = self.open()
        db.init()
        self.assertEqual(db.version(), len(storage.MIGRATIONS))
        self.assertEqual([p["status"] for p in db.proposals()], ["measured", "live", "review", "expired", "proposed"])
        old = db.proposal(1)
        self.assertEqual((old["draft"], old["keywords"], old["features"]), ({"headline": "Ñandú"}, ["a"], {"bias": 1.0}))
        self.assertEqual((old["probe"], old["notes"], old["commits"], old["rebuilds"], old["manual"]), (None, None, None, 0, 0))
        self.assertEqual((db.weights(), len(db.outcomes()), db.get_meta("tg_offset")), ({"demand": 0.33}, 1, 7))

    def test_a_copy_is_kept_from_before(self):
        self.old_database()
        self.open().init()
        copy = sqlite3.connect(self.tmp / "backups" / "antes-de-migrar-v0.sqlite3")
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("SELECT COUNT(*) FROM proposals").fetchone()[0], 5)
        self.assertEqual(copy.execute("SELECT COUNT(*) FROM pragma_table_info('proposals') WHERE name = 'probe'").fetchone()[0], 0)

    def test_new_database_needs_no_copy_and_twice_is_harmless(self):
        db = self.open()
        db.init()
        db.init()
        self.assertEqual(db.version(), len(storage.MIGRATIONS))
        self.assertFalse(db.backup_dir.exists())

    def test_a_migration_that_fails_changes_nothing(self):
        self.old_database()
        db = self.open()
        broken = ((*storage.MIGRATIONS[0], "ALTER TABLE no_existe ADD COLUMN x TEXT"),)
        with mock.patch.object(storage, "MIGRATIONS", broken), self.assertRaises(sqlite3.OperationalError):
            db.init()
        self.assertEqual(db.version(), 0)
        db.init()
        self.assertEqual((db.version(), len(db.proposals())), (len(storage.MIGRATIONS), 5))


class MaintenanceTest(StorageCase):
    def setUp(self):
        super().setUp()
        self.db = self.open()
        self.db.init()

    def test_backup_can_be_opened_and_is_private(self):
        self.db.set_meta("clave", {"a": 1})
        path = self.db.backup(self.tmp / "otra" / "copia.sqlite3")
        copy = DB(path)
        self.addCleanup(copy.close)
        self.assertEqual(copy.get_meta("clave"), {"a": 1})
        self.assertEqual([p.name for p in path.parent.iterdir() if p.suffix == ".tmp"], [])
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_rotation_keeps_the_copy_from_before_migrating(self):
        for name in ("antes-de-migrar-v0.sqlite3", *(f"vca-2026-11-0{n}.sqlite3" for n in range(1, 6))):
            self.db.backup(self.db.backup_dir / name)
        self.db.rotate_backups(2)
        self.assertEqual([p.name for p in sorted(self.db.backup_dir.iterdir())],
                         ["antes-de-migrar-v0.sqlite3", "vca-2026-11-04.sqlite3", "vca-2026-11-05.sqlite3"])

    def test_old_data_is_pruned(self):
        row = {"query": "q", "page": "p", "clicks": 0, "impressions": 1, "position": 1.0}
        for week in range(KEEP_SNAPSHOTS + 3):
            self.db.save_gsc_snapshot(f"2026-{week // 28 + 1:02}-{week % 28 + 1:02}", [row])
        for at in ("2026-01-01T00:00:00+00:00", "2026-10-30T00:00:00+00:00"):
            self.db.execute("INSERT INTO events (at, kind) VALUES (?, 'x')", (at,))
        self.db.prune(NOW)
        self.assertEqual(self.db.one("SELECT COUNT(DISTINCT snapshot) AS n FROM gsc_rows")["n"], KEEP_SNAPSHOTS)
        self.assertEqual([e["at"][:10] for e in self.db.query("SELECT at FROM events")], ["2026-10-30"])


class TasksTest(StorageCase):
    def setUp(self):
        super().setUp()
        self.db = self.open()
        self.db.init()
        self.clock = 1000.0
        self.tasks = TaskQueue(self.db, clock=lambda: self.clock)

    def test_in_order_and_without_repeating(self):
        self.assertTrue(self.tasks.put("draft", 1, label="a"))
        self.assertTrue(self.tasks.put("draft", 2, label="b"))
        self.assertFalse(self.tasks.put("draft", 1, label="a"))
        first = self.tasks.next()
        self.assertEqual((first.action, first.args, first.attempts), ("draft", (1,), 1))
        self.assertTrue(self.tasks.put("draft", 1))  # el que está en marcha no cuenta como esperando
        self.tasks.done(first)
        self.assertEqual([t.args for t in self.tasks.pending()], [(2,), (1,)])

    def test_retries_wait_more_each_time(self):
        self.tasks.put("plan")
        waits = []
        for _ in range(MAX_ATTEMPTS - 1):
            task = self.tasks.next()
            waits.append(self.tasks.retry(task))
            self.assertIsNone(self.tasks.next())
            self.clock += waits[-1]
        self.assertEqual(tuple(waits), RETRY_DELAYS)
        self.assertEqual(self.tasks.next().attempts, MAX_ATTEMPTS)

    def test_asking_again_brings_a_retry_forward(self):
        self.tasks.put("plan")
        self.tasks.retry(self.tasks.next(), wait=7200)
        self.assertIsNone(self.tasks.next())
        self.assertFalse(self.tasks.put("plan"))
        self.assertEqual(self.tasks.next().attempts, 2)

    def test_recover_gives_up_on_what_keeps_failing(self):
        self.tasks.put("draft", 1)
        self.tasks.put("draft", 2)
        self.tasks.next()
        self.db.execute("UPDATE tasks SET started = 1, attempts = ? WHERE args = '[2]'", (MAX_ATTEMPTS,))
        resumed, dropped = self.tasks.recover()
        self.assertEqual(([t.args for t in resumed], [t.args for t in dropped]), ([(1,)], [(2,)]))
        self.assertEqual([t.args for t in self.tasks.pending()], [(1,)])

    def test_drop_only_what_has_not_started(self):
        self.tasks.put("publish", 1)
        self.tasks.drop("publish", 1)
        self.assertEqual(self.tasks.pending(), [])
        self.tasks.put("publish", 1)
        self.tasks.next()
        self.tasks.drop("publish", 1)
        self.assertEqual(len(self.tasks.pending()), 1)


if __name__ == "__main__":
    unittest.main()
