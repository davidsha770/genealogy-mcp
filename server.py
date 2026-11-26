import asyncio
import re
import time
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
from mcp.server.fastmcp import FastMCP
from playwright.async_api import async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

USER_AGENT = "GenealogyResearchMCP/0.1 (personal genealogy research tool; polite, rate-limited)"
MIN_DELAY_SECONDS = 4.0     # מרווח מינימלי בין בקשות לאותו אתר
PAGE_TIMEOUT_MS = 30_000
MAX_CHARS = 30_000          # מגביל את גודל התשובה שחוזרת ל-Claude

mcp = FastMCP("genealogy")

_last_request: dict[str, float] = {}   # host -> זמן הבקשה האחרונה
_host_locks: dict[str, asyncio.Lock] = {}
_robots_cache: dict[str, RobotFileParser | None] = {}


def _load_robots(origin: str) -> RobotFileParser | None:
    """מוריד ומפרש robots.txt. מחזיר None אם הכול מותר (אין קובץ)."""
    resp = httpx.get(origin + "/robots.txt", headers={"User-Agent": USER_AGENT},
                     timeout=15, follow_redirects=True)
    if resp.status_code in (401, 403) or resp.status_code >= 500:
        lines = ["User-agent: *", "Disallow: /"]   # זהירות: חוסמים
    elif resp.status_code >= 400:
        return None                                 # 404 וכד' = אין הגבלות
    else:
        lines = resp.text.splitlines()
    rp = RobotFileParser()
    rp.parse(lines)
    return rp


async def _robots_allows(url: str) -> bool:
    p = urlparse(url)
    origin = f"{p.scheme}://{p.netloc}"
    if origin not in _robots_cache:
        _robots_cache[origin] = await asyncio.to_thread(_load_robots, origin)
    rp = _robots_cache[origin]
    return True if rp is None else rp.can_fetch(USER_AGENT, url)


async def _wait_politely(host: str) -> None:
    lock = _host_locks.setdefault(host, asyncio.Lock())
    async with lock:
        wait = _last_request.get(host, 0) + MIN_DELAY_SECONDS - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request[host] = time.monotonic()


def _clean(text: str) -> str:
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)          # רווחים צמודים לירידת שורה
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


@mcp.tool()
async def fetch_rendered_page(url: str) -> str:
    """פותח דף אינטרנט בדפדפן (כולל JavaScript) ומחזיר את הטקסט שלו.

    מכבד robots.txt. אם הדף חסום, מוחזרת הודעה שהמשתמש צריך לפתוח אותו בעצמו.
    """
    try:
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.netloc:
            return f"שגיאה: כתובת לא תקינה (נדרש http/https): {url}"

        if not await _robots_allows(url):
            return (f"הדף חסום לכלים אוטומטיים לפי robots.txt של {p.netloc}. "
                    f"לא ניגשתי אליו. אנא פתח אותו בעצמך בדפדפן: {url}")

        await _wait_politely(p.netloc)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                ctx = await browser.new_context(user_agent=USER_AGENT)
                page = await ctx.new_page()
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
                try:  # מחכים שהתוכן הדינמי ייטען; אם האתר "פעיל" כל הזמן - ממשיכים בכל זאת
                    await page.wait_for_load_state("networkidle", timeout=10_000)
                except PlaywrightTimeoutError:
                    pass
                text = _clean(await page.inner_text("body"))
                title = await page.title()
                status = resp.status if resp else "?"
            finally:
                await browser.close()

        if isinstance(status, int) and status >= 400:
            return f"האתר החזיר סטטוס HTTP {status} עבור {url}\n\n{text[:2000]}"
        note = f"\n\n[נחתך ל-{MAX_CHARS} תווים]" if len(text) > MAX_CHARS else ""
        return f"כותרת: {title}\nכתובת: {url}\n\n{text[:MAX_CHARS]}{note}"

    except Exception as e:  # כל שגיאה חוזרת כטקסט ולא מפילה את השרת
        return f"שגיאה בטעינת {url}: {type(e).__name__}: {e}"


# ---------------------------------------------------------------------------
# סשן דפדפן אינטראקטיבי: דפדפן אחד נשאר פתוח בין קריאות, כדי למלא טפסים וללחוץ.
# robots.txt וההשהיה נאכפים על כל ניווט (גם כזה שנגרם מלחיצה או שליחת טופס).
# ---------------------------------------------------------------------------

_session: dict = {}
_blocked_urls: list[str] = []


async def _guard_navigation(route):
    req = route.request
    if req.resource_type == "document" and req.is_navigation_request():
        if not await _robots_allows(req.url):
            _blocked_urls.append(req.url)
            await route.abort()
            return
        await _wait_politely(urlparse(req.url).netloc)
    await route.continue_()


async def _get_page():
    if "page" not in _session or _session["page"].is_closed():
        if "page" in _session:
            try:
                await _session["browser"].close()
                await _session["pw"].stop()
            except Exception:
                pass
        pw = await async_playwright().start()
        browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context(user_agent=USER_AGENT)
        await ctx.route("**/*", _guard_navigation)
        page = await ctx.new_page()
        page.set_default_timeout(PAGE_TIMEOUT_MS)
        _session.update(pw=pw, browser=browser, page=page)
    return _session["page"]


async def _settle(page) -> None:
    try:
        await page.wait_for_load_state("domcontentloaded")
        await page.wait_for_load_state("networkidle", timeout=10_000)
    except PlaywrightTimeoutError:
        pass


async def _snapshot(page) -> str:
    # רשימות בחירה ענקיות (select) נספרות כטקסט ומציפות את התוצאה; מסתירים אותן זמנית
    hide = await page.add_style_tag(content="select{display:none !important}")
    try:
        text = _clean(await page.inner_text("body"))
    finally:
        await hide.evaluate("e => e.remove()")
    note = f"\n\n[נחתך ל-{MAX_CHARS} תווים]" if len(text) > MAX_CHARS else ""
    return f"כותרת: {await page.title()}\nכתובת: {page.url}\n\n{text[:MAX_CHARS]}{note}"


def _blocked_message() -> str:
    urls, _blocked_urls[:] = list(_blocked_urls), []
    return ("הניווט נחסם לפי robots.txt, ולא ניגשתי אל: " + ", ".join(urls)
            + ". אנא פתח את הדף בעצמך בדפדפן.") if urls else ""


@mcp.tool()
async def browser_open(url: str) -> str:
    """פותח כתובת בסשן הדפדפן המשותף (נשאר פתוח בין קריאות) ומחזיר את טקסט הדף."""
    try:
        page = await _get_page()
        await page.goto(url, wait_until="domcontentloaded")
        await _settle(page)
        return _blocked_message() or await _snapshot(page)
    except Exception as e:
        return _blocked_message() or f"שגיאה בפתיחת {url}: {type(e).__name__}: {e}"


@mcp.tool()
async def browser_form_fields() -> str:
    """מציג את שדות הטופס בדף הנוכחי (שם, סוג, אפשרויות), כדי לדעת מה למלא."""
    try:
        page = await _get_page()
        return await page.evaluate("""() => [...document.querySelectorAll('input,select,textarea,button')]
          .filter(e => e.type !== 'hidden')
          .map(e => [e.tagName.toLowerCase(), e.type, 'name=' + e.name, 'id=' + e.id,
                     e.tagName === 'SELECT' ? (e.options.length > 12
                        ? 'options(' + e.options.length + ' total, first 12)=' + [...e.options].slice(0, 12).map(o => o.value).join('|') + '|...'
                        : 'options=' + [...e.options].map(o => o.value).join('|')) : '',
                     e.type === 'checkbox' || e.type === 'radio' ? 'value=' + e.value : ''
          ].filter(Boolean).join(' ')).join('\\n')""") or "לא נמצאו שדות."
    except Exception as e:
        return f"שגיאה: {type(e).__name__}: {e}"


@mcp.tool()
async def browser_fill(fields: dict[str, str]) -> str:
    """ממלא שדות בדף הנוכחי. המפתח הוא name או id של השדה.

    טקסט: הערך הוא התוכן. רשימה נפתחת: value של האפשרות. תיבת סימון: "true" או "false".
    """
    try:
        page = await _get_page()
        done = []
        for key, value in fields.items():
            loc = page.locator(f'[name="{key}"], [id="{key}"]').first
            tag = await loc.evaluate("e => e.tagName.toLowerCase()")
            kind = await loc.evaluate("e => e.type")
            if tag == "select":
                await loc.select_option(value)
            elif kind in ("checkbox", "radio"):
                await loc.set_checked(value.lower() in ("true", "1", "on", "yes"))
            else:
                await loc.fill(value)
            done.append(key)
        return "מולאו: " + ", ".join(done)
    except Exception as e:
        return f"שגיאה במילוי: {type(e).__name__}: {e}"


@mcp.tool()
async def browser_click(selector: str) -> str:
    """לוחץ על אלמנט (תחביר Playwright, למשל 'text=Next' או 'input[type=submit]') ומחזיר את הדף שנטען."""
    try:
        page = await _get_page()
        await page.locator(selector).first.click()
        await _settle(page)
        return _blocked_message() or await _snapshot(page)
    except Exception as e:
        return _blocked_message() or f"שגיאה בלחיצה: {type(e).__name__}: {e}"


if __name__ == "__main__":
    mcp.run()  # stdio: Claude מפעיל את התהליך ומדבר איתו דרך stdin/stdout
