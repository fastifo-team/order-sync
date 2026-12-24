"""The management software reached over a real network connection, with everything that a network can do."""
import json
import socket
import threading
import unittest
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import TCPServer

from software import Failed, Refused, Software, Unreachable

GOOD = {"GET /products": [{"code": "CH-0142", "name": "Alba chair"}], "GET /orders?reference=S-4811": [{"number": "CC-1"}],
        "GET /orders?reference=S-1%262": [], "POST /orders": {"number": 17},
        "GET /orders?since=2026-12-20": [{"number": "CC-1", "reference": "S-4811", "date": "2026-12-23", "total": 277.0}]}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        what = f"{self.command} {self.path.removeprefix('/api')}"
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.asked.append((what, self.headers["Authorization"], body))
        status, headers, answer = self.server.answer or (200, {}, json.dumps(GOOD.get(what, "?")).encode())
        if status is None:  # says nothing until the test is over
            self.server.over.wait(5)
            return
        self.send_response(status)
        for name, value in {"Content-Length": str(len(answer)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(answer)

    do_POST = do_GET

    def log_message(self, *args):
        pass


class Server(HTTPServer):
    def server_bind(self):  # without asking for the name of this machine: some Macs take half a minute to answer
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class SoftwareTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.server.over = threading.Event()
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.over.set()
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.asked, self.server.answer = [], None
        self.software = Software(f"http://127.0.0.1:{self.server.server_port}/api/", "key", timeout=0.3)

    def fails(self, kind, answer, act=lambda s: s.create({})):
        self.server.answer = answer
        with self.assertRaises(kind) as caught:
            act(self.software)
        return caught.exception

    def test_it_asks_and_understands_the_answers(self):
        self.assertEqual(self.software.products(), {"CH-0142": "Alba chair"})
        self.assertEqual((self.software.find("S-4811"), self.software.find("S-1&2")), ("CC-1", None))
        self.assertEqual(self.software.create({"reference": "S-4811", "customer": "Zoé"}), "17")
        self.assertEqual(self.software.orders(date(2026, 12, 20)), [{"number": "CC-1", "reference": "S-4811", "total": 27700}])
        self.assertEqual({key for _, key, _ in self.server.asked}, {"Bearer key"})
        self.assertEqual(json.loads(self.server.asked[3][2]), {"reference": "S-4811", "customer": "Zoé"})

    def test_a_software_at_rest_is_unreachable_and_says_for_how_long(self):
        for status in (429, 502, 503, 504):
            error = self.fails(Unreachable, (status, {"Retry-After": "120"}, b"<h1>Back soon</h1>"))
            self.assertEqual((str(error), error.wait), (f"HTTP {status}", 120))
        self.assertEqual(self.fails(Unreachable, (503, {"Retry-After": "Fri, 25 Dec 2026 08:00:00 GMT"}, b"")).wait, 0)

    def test_a_refused_key_concerns_every_order(self):
        for status in (401, 403):
            self.assertEqual(str(self.fails(Unreachable, (status, {}, b"{}"))), "key")

    def test_an_error_of_the_software_is_a_failure(self):
        self.assertEqual(str(self.fails(Failed, (500, {}, b"<h1>Oops</h1>"))), "HTTP 500")

    def test_a_refusal_gives_the_reason(self):
        self.assertEqual(str(self.fails(Refused, (422, {}, b'{"error": "Unknown customer"}'))), "Unknown customer")
        self.assertEqual(str(self.fails(Refused, (400, {}, b"{}"))), "HTTP 400")
        self.assertEqual(str(self.fails(Refused, (400, {}, b"[]"))), "HTTP 400")

    def test_a_question_that_is_refused_is_not_a_refusal_of_the_order(self):
        self.fails(Failed, (404, {}, b'{"error": "No such address"}'), lambda s: s.find("S-4811"))

    def test_strange_answers_are_failures_not_crashes(self):
        for answer in (b"", b"<html>", b"[]", b"{}", b"null", b'"text"'):
            self.fails(Failed, (200, {}, answer))
        for answer in (b"{}", b'[{"name": "x"}]', b"[1]", b"null", b'""'):
            self.fails(Failed, (200, {}, answer), lambda s: s.products())
            self.fails(Failed, (200, {}, answer), lambda s: s.find("S-4811"))  # "no" would mean sending it twice
        for answer in (b'[{"reference": "S-1"}]', b'[{"number": 1, "reference": "S-1", "total": "a lot"}]'):
            self.fails(Failed, (200, {}, answer), lambda s: s.orders(date(2026, 12, 20)))

    def test_nobody_answers(self):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        self.software.url = f"http://127.0.0.1:{port}"
        self.assertRegex(str(self.fails(Unreachable, None)), "refused|timed out")  # Windows tries for a while before giving up
        self.software.url = "http://nowhere.invalid"
        self.fails(Unreachable, None)

    def test_the_answer_never_comes(self):
        self.assertIn("timed out", str(self.fails(Unreachable, (None, {}, b""))))
        self.server.over.set()

    def test_the_answer_is_cut_in_the_middle(self):
        self.fails(Unreachable, (201, {"Content-Length": "500"}, b'{"number": "CC'))


if __name__ == "__main__":
    unittest.main()
