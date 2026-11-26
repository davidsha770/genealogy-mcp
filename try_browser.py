"""בדיקה ישירה של כלי הדפדפן האינטראקטיבי. שימוש: uv run try_browser.py"""
import asyncio
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
import server as s


async def main():
    await s.browser_open("https://www.montefioreendowment.org.uk/census-search/")
    print(await s.browser_form_fields())
    print("---", await s.browser_fill({"search-mode": "advanced", "search-surname": "Mahdawi", "search-surnamemode": "exact"}))
    out = await s.browser_click("input[type=submit], button[type=submit]")
    m = re.search(r"\d+ matches", out)
    print(m.group(0) if m else "no count")
    print(out[-1800:])

asyncio.run(main())
