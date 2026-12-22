"""GitHub: lectura de CI (check runs o, si el token no puede, GitHub Actions), PR y caducidad del token."""

import unittest
from datetime import date
from unittest import mock

from vca import github
from vca.http import HttpError

FORBIDDEN = '{"message":"Resource not accessible by personal access token"}'


def fake_api(runs, check_runs_error=None, statuses=()):
    calls = []

    def request_json(method, url, **kwargs):
        calls.append(url)
        if url.endswith("/check-runs"):
            if check_runs_error:
                raise HttpError(check_runs_error, FORBIDDEN, url)
            return {"check_runs": runs}
        if url.endswith("/actions/runs"):
            return {"workflow_runs": runs}
        if url.endswith("/status"):
            return {"total_count": len(statuses), "statuses": list(statuses)}
        raise AssertionError(f"llamada inesperada a {url}")

    return request_json, calls


class ChecksTest(unittest.TestCase):
    def setUp(self):
        self.gh = github.GitHub("token", "miguelmartt/verticedev")

    def checks(self, runs, **kwargs):
        request_json, calls = fake_api(runs, **kwargs)
        with mock.patch.object(github.http, "request_json", side_effect=request_json):
            return self.gh.checks("abc123"), calls

    def test_reads_check_runs(self):
        result, calls = self.checks([{"name": "php-tests", "status": "completed", "conclusion": "success"}])
        self.assertTrue(result["ok"])
        self.assertEqual(result["source"], "checks")
        self.assertFalse(any(c.endswith("/actions/runs") for c in calls))

    def test_falls_back_to_actions_when_token_cannot_read_checks(self):
        result, _ = self.checks([{"name": "Security", "status": "in_progress", "conclusion": None}], check_runs_error=403)
        self.assertEqual(result["source"], "actions")
        self.assertEqual(result["pending"], ["Security"])
        self.assertFalse(result["ok"])

    def test_failed_workflow_run_is_reported(self):
        result, _ = self.checks([{"name": "Security", "status": "completed", "conclusion": "failure"}], check_runs_error=403)
        self.assertEqual(result["failed"], ["Security"])
        self.assertFalse(result["ok"])

    def test_green_workflow_run_is_ok(self):
        result, _ = self.checks([{"name": "Security", "status": "completed", "conclusion": "success"}], check_runs_error=404)
        self.assertTrue(result["ok"])

    def test_other_errors_are_raised(self):
        with self.assertRaises(HttpError):
            self.checks([], check_runs_error=401)

    def test_commit_statuses_count_too(self):
        green = {"name": "Tests", "status": "completed", "conclusion": "success"}
        waiting, _ = self.checks([green], statuses=[{"context": "deploy/preview", "state": "pending"}])
        broken, _ = self.checks([green], statuses=[{"context": "deploy/preview", "state": "failure"}])
        self.assertEqual((waiting["total"], waiting["pending"], waiting["ok"]), (2, ["deploy/preview"], False))
        self.assertEqual((broken["failed"], broken["ok"]), (["deploy/preview"], False))

    def test_a_commit_without_checks_is_not_ok(self):
        self.assertFalse(self.checks([])[0]["ok"])


class PullRequestTest(unittest.TestCase):
    def setUp(self):
        self.gh = github.GitHub("token", "ana/web")
        self.calls = []

    def api(self, *answers):
        pending = list(answers)

        def request_json(method, url, json_body=None, **kwargs):
            self.calls.append((method, url.replace("https://api.github.com/repos/ana/web", ""), json_body))
            answer = pending.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return mock.patch.object(github.http, "request_json", side_effect=request_json)

    def test_an_open_pr_of_the_branch_is_reused(self):
        with self.api([{"number": 7, "html_url": "u"}], {}):
            self.assertEqual(self.gh.open_pr("contenido/x", "main", "Título", "Texto"), (7, "u"))
        self.assertEqual(self.calls[1], ("PATCH", "/pulls/7", {"title": "Título", "body": "Texto"}))

    def test_a_pr_whose_answer_got_lost_is_found(self):
        exists = HttpError(422, "A pull request already exists for ana:contenido/x.", "u")
        with self.api([], exists, [{"number": 7, "html_url": "u"}]):
            self.assertEqual(self.gh.open_pr("contenido/x", "main", "Título", "Texto"), (7, "u"))
        for error, *rest in ((HttpError(422, "No commits between main and contenido/x", "u"), []), (HttpError(403, "", "u"),)):
            with self.api([], error, *rest), self.assertRaises(HttpError) as caught:
                self.gh.open_pr("contenido/x", "main", "Título", "Texto")
            self.assertIs(caught.exception, error)

    def test_state_of_a_pr_merged_by_hand(self):
        with self.api({"state": "closed", "merged_at": "2026-11-09T14:04:00Z", "head": {"sha": "abc"}}):
            self.assertEqual(self.gh.pr(70), {"open": False, "merged": True, "merged_at": "2026-11-09T14:04:00Z", "head_sha": "abc"})

    def test_merge_is_tied_to_the_checked_commit(self):
        with self.api({"sha": "fusion"}):
            self.assertEqual(self.gh.merge(7, "Título", "abc", "squash"), "fusion")
        self.assertEqual(self.calls, [("PUT", "/pulls/7/merge", {"merge_method": "squash", "commit_title": "Título", "sha": "abc"})])

    def test_deleting_a_branch_that_is_gone_is_fine(self):
        with self.api(HttpError(422, "Reference does not exist", "u")):
            self.gh.delete_branch("contenido/x")
        with self.api(HttpError(403, "", "u")), self.assertRaises(HttpError):
            self.gh.delete_branch("contenido/x")

    def test_token_expiry(self):
        for header, expected in (("2026-12-01 10:00:00 UTC", date(2026, 12, 1)), ("2027-01-02 10:00:00 +0100", date(2027, 1, 2)), ("", None)):
            headers = {"github-authentication-token-expiration": header} if header else {}
            with mock.patch.object(github.http, "exchange", return_value=(200, b"{}", headers)):
                self.assertEqual(self.gh.token_expires(), expected)


if __name__ == "__main__":
    unittest.main()
