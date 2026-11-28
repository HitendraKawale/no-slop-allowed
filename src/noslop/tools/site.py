"""One-call site collection with the shared browser tool: styles, screenshot, text."""

from __future__ import annotations

import asyncio
from pathlib import Path

from noslop.tools.browser import Browser, BrowserError, to_dict


async def collect_site(url: str, out_dir: Path, cfg: dict) -> dict:
    out: dict = {}
    async with Browser(out_dir, cfg["max_pages"], cfg["timeout_s"], cfg["network_idle_s"]) as br:
        styles, shot, text = await asyncio.gather(
            br.page_styles(url), br.screenshot(url, "mobile"), br.render_text(url),
            return_exceptions=True)
    if not isinstance(styles, BaseException):
        out.update(to_dict(styles))
    if not isinstance(shot, BaseException):
        out["screenshot"] = shot.path
    if not isinstance(text, BaseException):
        out["text"] = text["text"]
    out["errors"] = [str(x) for x in (styles, shot, text) if isinstance(x, (BrowserError,
                                                                            Exception))]
    return out
