"""הרצה ישירה של הכלי, בלי MCP. שימוש: uv run try_fetch.py <url>"""
import asyncio
import sys

sys.stdout.reconfigure(encoding="utf-8")

from server import fetch_rendered_page

url = sys.argv[1] if len(sys.argv) > 1 else "https://example.com"
print(asyncio.run(fetch_rendered_page(url)))
