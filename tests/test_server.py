"""בדיקות לשרת.

הרצה (מתיקיית הפרויקט):
    uv run python -m unittest discover -s tests -v                 # בדיקות בלי רשת
    RUN_NETWORK=1 uv run python -m unittest discover -s tests -v   # כולל רשת ודפדפן אמיתי
ב-PowerShell: $env:RUN_NETWORK=1; uv run python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

NETWORK = unittest.skipUnless(os.environ.get("RUN_NETWORK"), "דורש רשת ודפדפן (RUN_NETWORK=1)")


class FakePage:
    """דף מזויף: wait_for_load_state('networkidle') זורק את השגיאה שנתנו לו."""
    def __init__(self, exc):
        self.exc = exc

    async def wait_for_load_state(self, state, **kwargs):
        if state == "networkidle":
            raise self.exc


class TestClean(unittest.TestCase):
    def test_collapses_whitespace_and_blank_lines(self):
        self.assertEqual(server._clean("  a \t  b \n\n\n\n c  "), "a b\n\nc")

    def test_keeps_punctuation(self):
        self.assertEqual(server._clean("Cohen, Esther (1839)!"), "Cohen, Esther (1839)!")


class TestSettle(unittest.IsolatedAsyncioTestCase):
    async def test_playwright_timeout_is_swallowed(self):
        await server._settle(FakePage(server.PlaywrightTimeoutError("timed out")))

    async def test_other_errors_propagate(self):
        # שגיאה שאינה timeout (למשל הקלדה שגויה בקוד) אסור שתיבלע בשקט
        with self.assertRaises(TypeError):
            await server._settle(FakePage(TypeError("unexpected keyword 'timeot'")))


class TestInputValidation(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_url_returns_text_not_exception(self):
        out = await server.fetch_rendered_page("not a url")
        self.assertIn("שגיאה", out)

    async def test_non_http_scheme_rejected(self):
        out = await server.fetch_rendered_page("file:///etc/passwd")
        self.assertIn("שגיאה", out)


@NETWORK
class TestNetwork(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_example_com(self):
        out = await server.fetch_rendered_page("https://example.com")
        self.assertIn("Example Domain", out)

    async def test_robots_blocked_page_is_not_fetched(self):
        out = await server.fetch_rendered_page("https://www.google.com/search?q=cohen")
        self.assertIn("robots.txt", out)

    async def test_session_recovers_after_browser_closes(self):
        server._session.clear()
        first = await server.browser_open("https://example.com")
        self.assertIn("Example Domain", first)
        await server._session["browser"].close()          # מדמים קריסה
        second = await server.browser_open("https://example.com")
        self.assertIn("Example Domain", second)


if __name__ == "__main__":
    unittest.main()
