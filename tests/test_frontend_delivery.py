"""Exercise static requests without listening on a network port."""
import gzip
import io
import time
import unittest
from unittest.mock import patch
import web_server as web


class FrontendDeliveryTest(unittest.TestCase):
    def request(self, path, **headers):
        handler = object.__new__(web.Handler)
        handler.path, handler.headers, handler.wfile = path, headers, io.BytesIO()
        response = {}
        handler.send_response = lambda code: response.update(status=code)
        handler.send_header = response.__setitem__
        handler.end_headers = lambda: None
        handler._handle_get()
        return response, handler.wfile.getvalue()

    def test_anonymous_and_valid_session_never_share_markup(self):
        with patch.dict(web._WEB_SESSIONS, {"test-token": {"expires_at": time.time() + 60}}):
            for signed_in in (False, True, False):
                headers, data = self.request("/login", **{"Accept-Encoding": "br, gzip",
                    "Cookie": "cdp_session=test-token" if signed_in else ""})
                self.assertEqual(headers["Content-Encoding"], "gzip")
                self.assertIn("no-store", headers["Cache-Control"])
                self.assertNotIn("ETag", headers)
                html = gzip.decompress(data)
                self.assertEqual(b"app-booting login-initial" in html, not signed_in)
                self.assertLess(html.index(b"loginFirstPaint()"), html.index(b"<body"))

    def test_asset_negotiation_and_revalidation(self):
        response, plain = self.request("/console_theme.css", **{"Accept-Encoding": "gzip;q=0, br"})
        self.assertNotIn("Content-Encoding", response)
        encoded, data = self.request("/console_theme.css", **{"Accept-Encoding": "gzip;q=0.5"})
        self.assertEqual(encoded["Vary"], "Accept-Encoding")
        self.assertEqual(gzip.decompress(data), plain)
        headers, data = self.request("/console_theme.css", **{"If-None-Match": response["ETag"]})
        self.assertEqual(headers["status"], 304)
        self.assertFalse(data)
        self.assertNotIn("Content-Length", headers)
