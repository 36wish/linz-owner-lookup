"""Run with: python -m unittest discover tests   (no key or network needed)"""
import contextlib
import http.client
import io
import json
import os
import sys
import threading
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from api import lookup  # noqa: E402

SQUARE = {"type": "Polygon", "coordinates": [[[174.0, -41.0], [174.001, -41.0], [174.001, -41.001], [174.0, -41.0]]]}


def fake_wfs(type_name, cql, *args, **kwargs):
    if type_name == lookup.ol.OWNERS:
        rows = [{"id": 1, "title_no": "T1", "prime_surname": "Sample", "prime_other_names": "Ann"}]
        return [{"properties": r} for r in rows]
    if type_name == lookup.ol.TITLES:
        return [{"properties": {"title_no": n, "id": n}, "geometry": SQUARE} for n in ("T1", "T2")]
    return [{"properties": {"full_address": "2/34A Example Street, Town"},
             "geometry": {"type": "Point", "coordinates": [174.0008, -41.0002]}}]


class Quiet(lookup.handler):
    def log_message(self, *args):
        pass


class LookupTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"LINZ_KEY": "secret-key", "LOOKUP_LOCAL_DEV": "1"})
        env.start()
        self.addCleanup(env.stop)
        wfs = mock.patch.object(lookup.ol, "wfs", side_effect=fake_wfs)
        self.wfs = wfs.start()
        self.addCleanup(wfs.stop)
        lookup._protected.clear()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def post(self, body, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", "/api/lookup", json.dumps(body), {"Content-Type": "application/json", **(headers or {})})
        r = conn.getresponse()
        return r.status, json.loads(r.read())

    def test_person_search(self):
        status, data = self.post({"action": "search", "mode": "person", "surname": "Sample", "limit": 1})
        self.assertEqual(status, 200)
        self.assertEqual(data["results"][0]["owner"], "Ann Sample")
        self.assertTrue(data["hit_limit"])

    def test_title(self):
        status, data = self.post({"action": "title", "title": "t1"})
        self.assertEqual((status, data["title_no"], len(data["owners"])), (200, "T1", 1))
        self.assertTrue(data["shape"])

    def test_area_merges_shared_land(self):
        status, data = self.post({"action": "area", "bbox": [174, -41.01, 174.01, -41]})
        self.assertEqual(status, 200)
        self.assertEqual([p["titles"] for p in data["parcels"]], [["T1", "T2"]])
        self.assertEqual((data["numbers"][0]["n"], data["numbers"][0]["road"]), ("34A", "Example Street"))

    def test_bad_input_never_reaches_linz(self):
        for body in ([], {"action": []}, {"action": "search", "mode": "person", "surname": "%_%"},
                     {"action": "search", "mode": "company", "company": "x"},
                     {"action": "search", "mode": "person", "surname": "A", "limit": 9999},
                     {"action": "search", "mode": "person", "surname": {}},
                     {"action": "title", "title": "x' OR 1=1"},
                     {"action": "area", "bbox": [170, -45, 175, -40]},
                     {"action": "area", "bbox": ["1", 2, 3, 4]}):
            with self.subTest(body=body):
                self.assertEqual(self.post(body)[0], 400)
        self.wfs.assert_not_called()

    def test_other_sites_are_refused(self):
        body = {"action": "title", "title": "T1"}
        self.assertEqual(self.post(body, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.post(body, {"Content-Type": "text/plain"})[0], 415)

    def test_errors_do_not_leak_the_key(self):
        for error in (urllib.error.HTTPError("https://x/;key=secret-key", 403, "no", {}, None),
                      OSError("secret-key")):
            self.wfs.side_effect = error
            log = io.StringIO()
            with contextlib.redirect_stderr(log):
                status, data = self.post({"action": "title", "title": "T1"})
            self.assertEqual(status, 502)
            self.assertNotIn("secret-key", json.dumps(data) + log.getvalue())

    def test_public_deployment_is_refused(self):
        os.environ.pop("LOOKUP_LOCAL_DEV")
        cases = [(401, None, 200), (302, "https://vercel.com/sso-api?url=x", 200),
                 (405, None, 503), (200, None, 503), (403, None, 503),
                 (302, "https://vercel.com.evil.example/", 503)]
        for seen, location, expected in cases:
            with self.subTest(seen=seen, location=location):
                lookup._protected.clear()
                conn = mock.Mock()
                conn.getresponse.return_value.status = seen
                conn.getresponse.return_value.getheader.return_value = location
                with mock.patch.object(lookup.http.client, "HTTPSConnection", return_value=conn):
                    status, _ = self.post({"action": "title", "title": "T1"}, {"Host": "app.vercel.app"})
                self.assertEqual(status, expected)


if __name__ == "__main__":
    unittest.main()
