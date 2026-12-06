import http.client
import json
import sys
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from server import Handler


class StubTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def request(self, method, path):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        try:
            connection.request(method, path)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_home_page_is_a_placeholder(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        try:
            connection.request("GET", "/")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn("text/html", response.getheader("Content-Type"))
            self.assertIn("заглушка", response.read().decode("utf-8"))
        finally:
            connection.close()

    def test_health_endpoints(self):
        for path in ("/healthz", "/readyz"):
            self.assertEqual(self.request("GET", path), (200, {"status": "ok"}))

    def test_generation_is_explicitly_unimplemented(self):
        self.assertEqual(self.request("POST", "/api/v1/resumes"), (501, {"error": "not_implemented"}))

    def test_missing_route(self):
        self.assertEqual(self.request("GET", "/missing")[0], 404)
