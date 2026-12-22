import unittest
from datetime import datetime, timedelta, timezone

from vca.scheduler import ScheduleError, is_due, last_due, parse
from vca.util import zone


class ScheduleTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse("every 15m").minutes, 15)
        self.assertEqual(parse("07:30").kind, "daily")
        weekly = parse("lun 08:00")
        self.assertEqual((weekly.kind, weekly.weekday, weekly.hour), ("weekly", 0, 8))
        self.assertEqual(parse("1 09:00").day, 1)
        with self.assertRaises(ScheduleError):
            parse("25:00")
        with self.assertRaises(ScheduleError):
            parse("cada día")

    def test_weekly_last_due(self):
        thursday = datetime(2026, 10, 29, 12, 0)
        self.assertEqual(last_due(parse("mon 08:00"), thursday), datetime(2026, 10, 26, 8, 0))
        monday_early = datetime(2026, 11, 2, 7, 0)
        self.assertEqual(last_due(parse("mon 08:00"), monday_early), datetime(2026, 10, 26, 8, 0))

    def test_monthly_clamps_day(self):
        self.assertEqual(last_due(parse("31 09:00"), datetime(2026, 11, 30, 10, 0)), datetime(2026, 11, 30, 9, 0))
        self.assertEqual(last_due(parse("1 09:00"), datetime(2026, 11, 1, 8, 0)), datetime(2026, 10, 1, 9, 0))

    def test_is_due(self):
        s = parse("07:30")
        now = datetime(2026, 10, 30, 7, 31)
        self.assertTrue(is_due(s, now, datetime(2026, 10, 29, 7, 30)))
        self.assertFalse(is_due(s, now, datetime(2026, 10, 30, 7, 30)))
        self.assertFalse(is_due(s, now, None))

    def runs(self, spec, start, hours=30):
        """A qué horas de Madrid se lanza un trabajo si el servicio mira cada medio minuto, como hace de verdad."""
        madrid = zone("Europe/Madrid")
        last, runs = start.astimezone(madrid).isoformat(), []
        for tick in range(0, hours * 3600, 30):
            now = (start + timedelta(seconds=tick)).astimezone(madrid)
            if is_due(parse(spec), now, datetime.fromisoformat(last)):
                last = now.isoformat()
                runs.append(last)
        return runs

    def test_the_night_the_clock_changes_every_job_runs_once(self):
        if zone("Europe/Madrid").utcoffset(datetime(2027, 7, 1)) == zone("Europe/Madrid").utcoffset(datetime(2027, 1, 1)):
            self.skipTest("este sistema no tiene la base de datos de zonas horarias")
        spring, autumn = datetime(2027, 3, 27, 12, tzinfo=timezone.utc), datetime(2027, 10, 30, 12, tzinfo=timezone.utc)
        for spec in ("02:30", "sun 02:30"):
            self.assertEqual(self.runs(spec, spring, hours=24), ["2027-03-28T03:30:00+02:00"], spec)
            self.assertEqual(self.runs(spec, autumn, hours=24), ["2027-10-31T02:30:00+02:00"], spec)
        self.assertEqual(self.runs("28 02:30", spring, hours=24), ["2027-03-28T03:30:00+02:00"])
        self.assertEqual(self.runs("31 02:30", autumn, hours=24), ["2027-10-31T02:30:00+02:00"])
        self.assertEqual(self.runs("07:30", spring), ["2027-03-28T07:30:00+02:00"])
        self.assertEqual(self.runs("07:30", autumn), ["2027-10-31T07:30:00+01:00"])

    def test_interval(self):
        s = parse("every 2m")
        now = datetime(2026, 10, 30, 12, 0)
        self.assertTrue(is_due(s, now, None))
        self.assertFalse(is_due(s, now, now - timedelta(minutes=1)))
        self.assertTrue(is_due(s, now, now - timedelta(minutes=2)))


if __name__ == "__main__":
    unittest.main()
