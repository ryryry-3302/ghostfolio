"""Gateway helpers: tab injection and redirect rewriting (pure functions; needs .deps for httpx)."""
import os
import sys
import unittest
from pathlib import Path

DEPS = Path(__file__).resolve().parent.parent / ".deps"
sys.path.insert(0, str(DEPS))
os.environ.setdefault("ANALYTICS_DATABASE_URL", "postgresql://unused@127.0.0.1:1/x")
os.environ.setdefault("JWT_SECRET_KEY", "test")

try:
    from gf_analytics.api import gateway as gw
except ImportError as e:  # deps not installed
    gw = None
    REASON = str(e)


@unittest.skipIf(gw is None, "gateway deps not installed")
class GatewayHelpers(unittest.TestCase):
    def test_inject_before_body_close(self):
        out = gw.inject_tab(b"<html><body><app-root></app-root></body></html>")
        self.assertEqual(out, b"<html><body><app-root></app-root>" + gw.TAB_SCRIPT + b"</body></html>")

    def test_inject_idempotent_and_without_body(self):
        once = gw.inject_tab(b"<p>x</p>")
        self.assertEqual(once, b"<p>x</p>" + gw.TAB_SCRIPT)
        self.assertEqual(gw.inject_tab(once), once)

    def test_rewrite_location(self):
        up = "http://127.0.0.1:3335"
        self.assertEqual(gw.rewrite_location("http://127.0.0.1:3335/en", up), "/en")
        self.assertEqual(gw.rewrite_location("http://127.0.0.1:3335", up), "/")
        self.assertEqual(gw.rewrite_location("/en/home", up), "/en/home")
        self.assertEqual(gw.rewrite_location("https://example.org/x", up), "https://example.org/x")

    def test_wants_html(self):
        self.assertTrue(gw.wants_html("GET", "text/html,application/xhtml+xml"))
        self.assertFalse(gw.wants_html("GET", "application/json"))
        self.assertFalse(gw.wants_html("POST", "text/html"))

    def test_hop_by_hop_dropped(self):
        raw = [(b"Host", b"a"), (b"Connection", b"keep-alive"), (b"Cookie", b"c=1"), (b"Accept-Encoding", b"gzip")]
        self.assertEqual(gw.forward_headers(raw), [(b"Cookie", b"c=1"), (b"Accept-Encoding", b"gzip")])
        self.assertEqual(gw.forward_headers(raw, drop={b"accept-encoding"}), [(b"Cookie", b"c=1")])


if __name__ == "__main__":
    unittest.main()
