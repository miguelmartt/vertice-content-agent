"""Red: reintentos, errores sin secretos, Telegram y Search Console. Contra un servidor local, sin salir a internet."""

import gzip
import json
import threading
import unittest
import urllib.parse
import urllib.request
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from vca import gsc, http, telegram
from vca.http import HttpError
from vca.telegram import Telegram, TelegramError


class Handler(BaseHTTPRequestHandler):
    def respond(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.server.requests.append((self.path, dict(self.headers), self.rfile.read(length)))
        status, body, headers = self.server.answers.pop(0) if self.server.answers else (200, b"{}", {})
        self.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = respond

    def log_message(self, *args):
        pass


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.answers, self.server.requests = [], []
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        patcher = mock.patch.object(http.time, "sleep", side_effect=lambda s: self.sleeps.append(s))
        self.sleeps = []
        patcher.start()
        self.addCleanup(patcher.stop)

    def answers(self, *answers):
        for status, body, *headers in answers:
            body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            self.server.answers.append((status, body, headers[0] if headers else {}))

    def bodies(self):
        return [json.loads(body) for _, _, body in self.server.requests]


class RequestTest(ServerCase):
    def test_retries_what_passes_and_respects_the_wait(self):
        self.answers((503, {}), (429, {}, {"Retry-After": "7"}), (200, {"ok": 1}))
        self.assertEqual(http.request_json("GET", self.url), {"ok": 1})
        self.assertEqual(self.sleeps, [2.0, 7.0])

    def test_waits_a_minute_at_most(self):
        self.answers((429, {}, {"Retry-After": "86400"}), (200, {}))
        http.request("GET", self.url)
        self.assertEqual(self.sleeps, [60])

    def test_errors_that_repeat_are_not_retried(self):
        self.answers((404, {"message": "Not Found"}))
        with self.assertRaises(HttpError) as caught:
            http.request("GET", self.url + "/x?clave=secreta")
        self.assertEqual((caught.exception.status, caught.exception.transient, self.sleeps), (404, False, []))
        self.assertNotIn("secreta", str(caught.exception))

    def test_giving_up_is_transient(self):
        self.answers(*[(502, {})] * 3)
        with self.assertRaises(HttpError) as caught:
            http.request("GET", self.url)
        self.assertTrue(caught.exception.transient)

    def test_an_answer_cut_short_is_retried(self):
        cut = {"Content-Length": "999"}
        self.answers((200, {"ok": 0}, cut), (404, {}, cut), (200, {"ok": 1}))
        self.assertEqual(http.request_json("GET", self.url), {"ok": 1})
        self.answers((200, {}, cut))
        with self.assertRaises(HttpError) as caught:
            http.request("GET", self.url, retries=0)
        self.assertTrue(caught.exception.transient)

    def test_compressed_answers_are_unpacked(self):
        page = b"<loc>https://ana.es/servicios</loc>"
        self.answers((200, gzip.compress(page), {"Content-Encoding": "gzip"}), (200, gzip.compress(page)), (200, page),
                     (200, b"\x1f\x8bno es gzip"))
        self.assertEqual([http.request("GET", self.url)[1] for _ in range(4)], [page, page, page, b"\x1f\x8bno es gzip"])
        with mock.patch.object(http, "MAX_UNPACKED", 1000):
            self.assertEqual(len(http.unpacked(gzip.compress(b"a" * 10_000_000))), 1000)

    def test_accents_in_the_path_are_encoded_like_a_browser_does(self):
        self.assertEqual(http.ascii_url("https://a.es/posts/año nuevo/?q=ñ&b=%20"), "https://a.es/posts/a%C3%B1o%20nuevo/?q=%C3%B1&b=%20")
        for same in ("https://a.es", "https://a.es/a%C3%B1o/?a=1&b=(x)", "https://api.github.com/repos/o/r/git/refs/heads/contenido/x_1.2-a"):
            self.assertEqual(http.ascii_url(same), same)
        http.request("GET", self.url + "/posts/año/", params={"q": "ñ"})
        self.assertEqual(self.server.requests[-1][0], "/posts/a%C3%B1o/?q=%C3%B1")

    def test_no_connection(self):
        self.server.shutdown()
        self.server.server_close()
        with self.assertRaises(HttpError) as caught:
            http.request("GET", self.url, timeout=1, retries=1)
        self.assertEqual((caught.exception.status, caught.exception.transient), (0, True))


class TelegramTest(ServerCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(telegram, "API", self.url + "/bot{token}/{method}")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tg = Telegram("123:AAsecreto", "42")

    def test_message_with_buttons(self):
        self.answers((200, {"ok": True, "result": {"message_id": 9}}))
        self.assertEqual(self.tg.send("<b>Hola</b>", [[("Sí", "draft:1")]]), 9)
        body = self.bodies()[0]
        self.assertEqual((body["chat_id"], body["parse_mode"]), ("42", "HTML"))
        self.assertEqual(body["reply_markup"], {"inline_keyboard": [[{"text": "Sí", "callback_data": "draft:1"}]]})

    def test_long_message_puts_the_buttons_at_the_end(self):
        self.answers(*[(200, {"ok": True, "result": {"message_id": n}}) for n in range(2)])
        self.tg.send("a" * 3000 + "\n" + "b" * 3000, [[("Sí", "x")]])
        self.assertEqual(["reply_markup" in body for body in self.bodies()], [False, True])

    def test_broken_html_is_sent_as_plain_text(self):
        self.answers((400, {"ok": False, "description": "Bad Request: can't parse entities: tag"}),
                     (200, {"ok": True, "result": {"message_id": 3}}))
        self.assertEqual(self.tg.send("<b>a &amp; b"), 3)
        self.assertEqual(self.bodies()[1]["text"], "a & b")
        self.assertNotIn("parse_mode", self.bodies()[1])

    def test_errors_hide_the_token_and_say_if_they_pass(self):
        self.answers((403, {"ok": False, "description": "Forbidden: bot was blocked by the user"}))
        with self.assertRaises(TelegramError) as blocked:
            self.tg.send("hola")
        self.answers(*[(502, b"<html>Bad Gateway</html>")] * 3)
        with self.assertRaises(TelegramError) as down:
            self.tg.send("hola")
        self.answers((200, b"<html>mantenimiento</html>"))
        with self.assertRaises(TelegramError) as strange:
            self.tg.send("hola")
        self.assertEqual([e.exception.transient for e in (blocked, down, strange)], [False, True, True])
        self.assertNotIn("AAsecreto", str(blocked.exception) + str(down.exception))

    def test_document(self):
        self.answers((200, {"ok": True, "result": {}}))
        self.tg.send_document("borrador.html", "¡Hola!".encode("utf-8"), "Léelo")
        path, headers, body = self.server.requests[0]
        self.assertTrue(path.endswith("/sendDocument"))
        self.assertIn("multipart/form-data; boundary=", headers["Content-Type"])
        self.assertIn('filename="borrador.html"'.encode(), body)
        self.assertIn("¡Hola!".encode("utf-8"), body)


class SearchConsoleTest(ServerCase):
    def setUp(self):
        super().setUp()
        for name, value in (("API", self.url), ("TOKEN_URL", self.url + "/token"), ("MAX_ROWS_PER_CALL", 2)):
            patcher = mock.patch.object(gsc, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.gsc = gsc.SearchConsole("id", "secreto", "refresco", "sc-domain:a.es")

    def rows(self, *queries):
        return 200, {"rows": [{"keys": [q], "clicks": 1.0, "impressions": 10.0, "ctr": 0.1, "position": 4.5} for q in queries]}

    def test_reads_every_page_with_one_token(self):
        self.answers((200, {"access_token": "t", "expires_in": 3600}), self.rows("a", "b"), self.rows("c"))
        rows = self.gsc.query(date(2026, 1, 1), date(2026, 1, 31), ["query"], row_limit=10)
        self.assertEqual([(r["query"], r["impressions"]) for r in rows], [("a", 10), ("b", 10), ("c", 10)])
        paths = [path for path, _, _ in self.server.requests]
        self.assertEqual(paths.count("/token"), 1)
        self.assertTrue(paths[1].startswith("/webmasters/v3/sites/sc-domain%3Aa.es/"))
        self.assertEqual([body.get("startRow") for body in (json.loads(b) for _, _, b in self.server.requests[1:])], [0, 2])

    def test_page_without_data(self):
        self.answers((200, {"access_token": "t"}), (200, {}))
        self.assertEqual(self.gsc.page_totals("https://a.es/x", date(2026, 1, 1), date(2026, 1, 2)),
                         {"clicks": 0, "impressions": 0, "position": None})

    def test_revoked_permission_says_how_to_fix_it(self):
        self.answers((400, {"error": "invalid_grant"}))
        with self.assertRaises(HttpError) as caught:
            self.gsc.inspect("https://a.es/x")
        self.assertIn("gsc-auth", str(caught.exception))
        self.assertFalse(caught.exception.transient)


class AuthorizeTest(ServerCase):
    def authorize(self, answer):
        """Hace de navegador: Google devuelve al usuario a la dirección local con la respuesta que toque."""
        asked = {}

        def browser(url):
            asked.update({k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()})
            back = asked["redirect_uri"] + "?" + urllib.parse.urlencode(answer(asked))
            threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=5).read(), daemon=True).start()

        with mock.patch.object(gsc.webbrowser, "open", side_effect=browser), mock.patch("builtins.print"), \
                mock.patch.object(gsc, "TOKEN_URL", self.url + "/token"):
            token = gsc.authorize("id", "secreto", timeout=5)
        return token, asked

    def test_code_is_exchanged_for_a_token(self):
        self.answers((200, {"refresh_token": "1//nuevo"}))
        token, asked = self.authorize(lambda q: {"code": "c", "state": q["state"]})
        self.assertEqual((token, asked["code_challenge_method"], asked["scope"]), ("1//nuevo", "S256", gsc.SCOPE))
        sent = urllib.parse.parse_qs(self.server.requests[0][2].decode())
        self.assertEqual((sent["code"], sent["redirect_uri"]), (["c"], [asked["redirect_uri"]]))

    def test_foreign_answers_are_refused(self):
        with self.assertRaisesRegex(RuntimeError, "código de autorización válido"):
            self.authorize(lambda q: {"code": "c", "state": "otro"})
        with self.assertRaisesRegex(RuntimeError, "access_denied"):
            self.authorize(lambda q: {"error": "access_denied"})
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
