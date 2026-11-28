"""Shared headless-Chromium browser tool (SPEC §6.4).

One browser per run, shared by both subagents. Each call opens a fresh
context and closes it afterwards; at most `max_pages` run at once.
TinyFish cannot take screenshots, so this is our screenshot source.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import Browser as PWBrowser
from playwright.async_api import Page, Route, async_playwright

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MOBILE_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)
VIEWPORTS = {
    "desktop": {"width": 1440, "height": 900},
    "mobile": {"width": 390, "height": 844},  # tall, suits 9:16 shots
}
TRACKER_HOSTS = (
    "google-analytics.com", "googletagmanager.com", "doubleclick.net",
    "facebook.net", "hotjar.com", "segment.io", "segment.com", "clarity.ms",
    "tiktok.com/i18n/pixel", "bat.bing.com",
)
CONSENT_BUTTON = re.compile(
    r"^\s*(accept( all)?( cookies)?|allow all( cookies)?|agree|i agree|got it|ok(ay)?|continue)\s*$",
    re.I,
)
CONSENT_SELECTORS = (
    "#onetrust-accept-btn-handler",
    "button#truste-consent-button",
    "[data-testid*='accept' i]",
    "button[aria-label*='accept' i]",
)

# Hide fixed/sticky overlays that still cover a big part of the viewport.
HIDE_OVERLAYS_JS = """
() => {
  let hidden = 0;
  for (const el of document.querySelectorAll('body *')) {
    const s = getComputedStyle(el);
    if ((s.position === 'fixed' || s.position === 'sticky') &&
        el.offsetHeight > window.innerHeight * 0.25 &&
        parseInt(s.zIndex || '0') > 0) {
      el.style.setProperty('display', 'none', 'important');
      hidden++;
    }
  }
  document.documentElement.style.overflow = 'auto';
  document.body.style.overflow = 'auto';
  return hidden;
}
"""

# Wait (max 4 s) until on-screen images have loaded and on-screen videos
# have a frame to show, so heroes are not grey placeholders.
WAIT_VISUALS_JS = """
async () => {
  const onScreen = el => { const r = el.getBoundingClientRect();
    return r.bottom > 0 && r.top < innerHeight && r.width > 50; };
  const vids = [...document.querySelectorAll('video')].filter(onScreen);
  vids.forEach(v => { try { v.muted = true; v.play().catch(() => {}); } catch (e) {} });
  const deadline = Date.now() + 4000;
  while (Date.now() < deadline) {
    const imgs = [...document.images].filter(onScreen);
    if (imgs.every(i => i.complete && i.naturalWidth > 0) &&
        vids.every(v => v.readyState >= 2)) return true;
    await new Promise(r => setTimeout(r, 200));
  }
  return false;
}
"""

PAGE_STYLES_JS = """
() => {
  const pick = (sel, n) => [...document.querySelectorAll(sel)].slice(0, n);
  const els = [document.body, ...pick('h1,h2,h3', 20), ...pick('a,button', 40),
               ...pick('header,nav,footer,section,main', 20)];
  const colors = {}, fonts = {};
  const add = (c, w) => {
    if (!c || c === 'rgba(0, 0, 0, 0)' || c === 'transparent') return;
    colors[c] = (colors[c] || 0) + w;
  };
  for (const el of els) {
    const s = getComputedStyle(el);
    add(s.color, 1);
    add(s.backgroundColor, 2);
    const f = s.fontFamily.split(',')[0].replace(/["']/g, '').trim();
    if (f) fonts[f] = (fonts[f] || 0) + 1;
  }
  const meta = n => {
    const m = document.querySelector(`meta[property="${n}"], meta[name="${n}"]`);
    return m ? m.content : null;
  };
  const logo = document.querySelector(
    'header img[alt*="logo" i], img[alt*="logo" i], [class*="logo" i] img, header svg, header img');
  let logo_url = null;
  if (logo && logo.tagName === 'IMG') logo_url = logo.currentSrc || logo.src;
  const icon = document.querySelector('link[rel~="icon"], link[rel="apple-touch-icon"]');
  const images = pick('img', 60)
    .filter(i => i.naturalWidth >= 400)
    .map(i => ({src: i.currentSrc || i.src, alt: i.alt || '', w: i.naturalWidth, h: i.naturalHeight}))
    .slice(0, 15);
  return {
    title: document.title,
    colors, fonts,
    theme_color: meta('theme-color'),
    og_image: meta('og:image'),
    description: meta('description') || meta('og:description'),
    logo_url,
    icon_url: icon ? icon.href : null,
    images,
  };
}
"""


@dataclass
class ScreenshotResult:
    url: str
    final_url: str
    path: str
    title: str
    viewport: str
    selector: str | None
    overlays_hidden: int
    consent_clicked: bool
    og_image: str | None
    ms: int


@dataclass
class PageStyles:
    url: str
    title: str
    palette: list[str]          # hex, most used first
    fonts: list[str]            # most used first
    theme_color: str | None
    og_image: str | None
    description: str | None
    logo_url: str | None
    icon_url: str | None
    images: list[dict] = field(default_factory=list)
    ms: int = 0


class BrowserError(RuntimeError):
    pass


def _rgb_to_hex(c: str) -> str | None:
    m = re.match(r"rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)", c)
    if not m:
        return None
    if m.group(4) is not None and float(m.group(4)) < 0.5:
        return None
    return "#{:02X}{:02X}{:02X}".format(*(int(m.group(i)) for i in (1, 2, 3)))


def _slug(url: str) -> str:
    host = urlparse(url).netloc.replace("www.", "")
    return re.sub(r"[^a-z0-9]+", "-", host.lower()).strip("-") or "page"


class Browser:
    def __init__(self, out_dir: Path, max_pages: int = 3, timeout_s: float = 15,
                 network_idle_s: float = 8):
        self.out_dir = Path(out_dir)
        self.timeout_s = timeout_s
        self.network_idle_s = network_idle_s
        self._sem = asyncio.Semaphore(max_pages)
        self._pw = None
        self._browser: PWBrowser | None = None
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> "Browser":
        await self.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def start(self) -> None:
        async with self._lock:
            if self._browser and self._browser.is_connected():
                return
            if self._pw is None:
                self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(
                headless=True, args=["--disable-blink-features=AutomationControlled"])

    async def close(self) -> None:
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._pw:
            await self._pw.stop()
            self._pw = None

    # ---------- internals ----------

    async def _route(self, route: Route) -> None:
        req = route.request
        # Media is NOT blocked: hero sections are often videos (nike.com) and a
        # blocked video leaves a grey placeholder in the screenshot.
        if any(h in req.url for h in TRACKER_HOSTS):
            await route.abort()
        else:
            await route.continue_()

    async def _open(self, url: str, viewport: str) -> tuple[Page, bool, int]:
        if not (self._browser and self._browser.is_connected()):
            await self.start()  # relaunch once after a crash
        mobile = viewport == "mobile"
        ctx = await self._browser.new_context(
            viewport=VIEWPORTS[viewport],
            device_scale_factor=3 if mobile else 1,
            is_mobile=mobile,
            has_touch=mobile,
            user_agent=MOBILE_USER_AGENT if mobile else USER_AGENT,
            locale="en-US",
        )
        await ctx.route("**/*", self._route)
        page = await ctx.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_s * 1000)
        try:
            await page.wait_for_load_state("networkidle", timeout=self.network_idle_s * 1000)
        except Exception:
            pass  # busy pages never go idle; carry on with what has loaded
        await self._settle(page)
        clicked = await self._dismiss_consent(page)
        hidden = await self._eval(page, HIDE_OVERLAYS_JS)
        await self._eval(page, WAIT_VISUALS_JS)
        return page, clicked, hidden

    async def _settle(self, page: Page, rounds: int = 3) -> None:
        """Wait out client-side redirects (geo / locale / bot checks, e.g. nike.com)."""
        for _ in range(rounds):
            before = page.url
            await page.wait_for_timeout(600)
            if page.url == before:
                return
            try:
                await page.wait_for_load_state("load", timeout=self.timeout_s * 1000)
            except Exception:
                pass

    async def _eval(self, page: Page, js: str):
        """page.evaluate that survives one navigation mid-call."""
        try:
            return await page.evaluate(js)
        except Exception as e:
            if "context was destroyed" not in str(e) and "navigat" not in str(e):
                raise
            await page.wait_for_load_state("load", timeout=self.timeout_s * 1000)
            await self._settle(page)
            return await page.evaluate(js)

    async def _dismiss_consent(self, page: Page) -> bool:
        for sel in CONSENT_SELECTORS:
            try:
                loc = page.locator(sel).first
                if await loc.is_visible(timeout=300):
                    await loc.click(timeout=1500)
                    await page.wait_for_timeout(400)
                    return True
            except Exception:
                continue
        try:
            btn = page.get_by_role("button", name=CONSENT_BUTTON).first
            if await btn.is_visible(timeout=500):
                await btn.click(timeout=1500)
                await page.wait_for_timeout(400)
                return True
        except Exception:
            pass
        return False

    async def _with_page(self, url: str, viewport: str, fn):
        async with self._sem:
            page = None
            try:
                page, clicked, hidden = await asyncio.wait_for(
                    self._open(url, viewport), timeout=self.timeout_s + self.network_idle_s + 5)
                return await asyncio.wait_for(fn(page, clicked, hidden), timeout=self.timeout_s)
            except asyncio.TimeoutError as e:
                raise BrowserError(f"timeout loading {url}") from e
            except BrowserError:
                raise
            except Exception as e:
                raise BrowserError(f"{type(e).__name__}: {e}") from e
            finally:
                if page is not None:
                    await page.context.close()

    # ---------- tools ----------

    async def screenshot(self, url: str, viewport: str = "desktop", full_page: bool = False,
                         selector: str | None = None) -> ScreenshotResult:
        t0 = time.perf_counter()
        key = hashlib.sha1(f"{url}|{viewport}|{full_page}|{selector}".encode()).hexdigest()[:8]
        path = self.out_dir / f"{_slug(url)}-{viewport}{'-full' if full_page else ''}-{key}.png"
        path.parent.mkdir(parents=True, exist_ok=True)

        async def shoot(page: Page, clicked: bool, hidden: int) -> ScreenshotResult:
            if selector:
                await page.locator(selector).first.screenshot(path=str(path), timeout=5000)
            else:
                await page.screenshot(path=str(path), full_page=full_page, timeout=10000)
            og = await self._eval(page, 
                "() => (document.querySelector('meta[property=\"og:image\"]')||{}).content || null")
            return ScreenshotResult(
                url=url, final_url=page.url, path=str(path), title=await page.title(),
                viewport=viewport, selector=selector, overlays_hidden=hidden,
                consent_clicked=clicked, og_image=og,
                ms=int((time.perf_counter() - t0) * 1000))

        return await self._with_page(url, viewport, shoot)

    async def page_styles(self, url: str) -> PageStyles:
        t0 = time.perf_counter()

        async def read(page: Page, clicked: bool, hidden: int) -> PageStyles:
            raw = await self._eval(page, PAGE_STYLES_JS)
            weights: dict[str, int] = {}
            for c, w in raw["colors"].items():
                h = _rgb_to_hex(c)
                if h:
                    weights[h] = weights.get(h, 0) + w
            palette = [h for h, _ in sorted(weights.items(), key=lambda kv: -kv[1])][:8]
            fonts = [f for f, _ in sorted(raw["fonts"].items(), key=lambda kv: -kv[1])][:5]
            return PageStyles(
                url=url, title=raw["title"], palette=palette, fonts=fonts,
                theme_color=raw["theme_color"], og_image=raw["og_image"],
                description=raw["description"], logo_url=raw["logo_url"],
                icon_url=raw["icon_url"], images=raw["images"],
                ms=int((time.perf_counter() - t0) * 1000))

        return await self._with_page(url, "desktop", read)

    async def render_text(self, url: str, max_chars: int = 20000) -> dict:
        """JS-rendered page text; fallback for pages TinyFish cannot fetch."""
        t0 = time.perf_counter()

        async def read(page: Page, clicked: bool, hidden: int) -> dict:
            text = await page.inner_text("body")
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            return {"url": url, "final_url": page.url, "title": await page.title(),
                    "text": text[:max_chars], "truncated": len(text) > max_chars,
                    "ms": int((time.perf_counter() - t0) * 1000)}

        return await self._with_page(url, "desktop", read)


def to_dict(obj) -> dict:
    return asdict(obj)
