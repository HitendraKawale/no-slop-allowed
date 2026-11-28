"""Code-driven motion graphics: HTML/CSS animations rendered frame-exactly.

Each template is an HTML page whose animations are CSS keyframes. Playwright
pauses every animation and seeks it to t = frame / fps before each screenshot,
so output is deterministic and frame-accurate. Overlays are captured with a
transparent background (PNG RGBA) and composited over the MiniMax footage.

Templates (all 1080x1920, brand palette + a Google Font):
  super_html    ad-style super (kicker + headline) over footage        (transparent)
  lockup_html   brand lockup + tagline + CTA over the final hero shot  (transparent)
  title_html    full-screen kinetic type shot                          (opaque)
  ui_html       product UI in a phone frame: before_after, chat_answer,
                stat_dashboard, notification, screen_scroll            (opaque)
"""

from __future__ import annotations

import asyncio
import html
import re
from dataclasses import dataclass, field
from pathlib import Path

from playwright.async_api import async_playwright

from noslop.graphics.layout import ZONES as ZONE_BANDS  # one source of truth for text zones

W, H, FPS = 1080, 1920, 30
# TikTok / Reels safe area (px): text stays inside it.
SAFE = {"top": int(H * 0.12), "bottom": int(H * 0.80), "left": int(W * 0.07),
        "right": int(W * 0.12)}

# Display fonts that suit short-form ads; the creative director picks one.
FONTS = {
    # condensed / impact grotesques (sport, streetwear, loud retail)
    "Anton": "Anton", "Bebas Neue": "Bebas+Neue", "Oswald": "Oswald:wght@700",
    "League Gothic": "League+Gothic", "Barlow Condensed": "Barlow+Condensed:wght@800",
    # neutral / neo grotesques (tech, SaaS, fintech, corporate)
    "Inter": "Inter:wght@900", "Archivo Black": "Archivo+Black", "Manrope": "Manrope:wght@800",
    "Space Grotesk": "Space+Grotesk:wght@700", "Work Sans": "Work+Sans:wght@800",
    # geometric (Futura / Avenir / Circular-like: modern consumer brands)
    "Jost": "Jost:wght@800", "Montserrat": "Montserrat:wght@900", "Outfit": "Outfit:wght@800",
    # wide / expressive display
    "Syne": "Syne:wght@800", "Unbounded": "Unbounded:wght@800", "Rubik Mono One": "Rubik+Mono+One",
    # serif display (editorial, premium, food, beauty, heritage)
    "DM Serif Display": "DM+Serif+Display", "Playfair Display": "Playfair+Display:wght@800",
    "Fraunces": "Fraunces:wght@800", "Instrument Serif": "Instrument+Serif",
    # slab / rounded / friendly
    "Roboto Slab": "Roboto+Slab:wght@800", "Nunito": "Nunito:wght@900", "Fredoka": "Fredoka:wght@700",
    # mono (developer tools, technical, indie)
    "Space Mono": "Space+Mono:wght@700", "IBM Plex Mono": "IBM+Plex+Mono:wght@700",
    # handwritten accent (sparingly: cafes, kids, crafts)
    "Caveat": "Caveat:wght@700",
}

# Brand font name fragments -> closest free display font.
FONT_HINTS = [
    (("futura", "avenir", "circular", "gotham", "proxima", "geometric", "brandon"), "Jost"),
    (("helvetica", "arial", "neue haas", "akzidenz", "sf pro", "inter", "roboto", "graphik",
      "suisse", "untitled sans", "aktiv", "national", "grotesk"), "Inter"),
    (("condensed", "compressed", "druk", "trade gothic", "knockout", "gothic", "impact",
      "tungsten", "bebas", "oswald", "anton"), "Anton"),
    (("serif", "garamond", "times", "caslon", "tiempos", "canela", "freight", "playfair",
      "georgia", "didot", "bodoni", "quadrant", "gt super", "recoleta", "cooper"), "DM Serif Display"),
    (("mono", "courier", "plex mono", "jetbrains", "menlo", "source code"), "Space Mono"),
    (("rounded", "nunito", "quicksand", "comfortaa", "varela"), "Nunito"),
    (("slab", "rockwell", "archer", "museo slab"), "Roboto Slab"),
    (("wide", "extended", "expanded", "syne", "unbounded", "druk wide"), "Unbounded"),
]


def suggest_font(brand_fonts: list[str]) -> str | None:
    """Closest free display font to the brand's real typography, or None if unknown."""
    for f in brand_fonts:
        name = str(f).lower()
        for keys, choice in FONT_HINTS:
            if any(k in name for k in keys):
                return choice
    return None


@dataclass
class Style:
    font: str = "Anton"
    bg: str = "#111111"
    fg: str = "#FFFFFF"
    accent: str = "#FF5A00"
    extra: dict = field(default_factory=dict)


def _lum(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def readable_on(bg: str) -> str:
    return "#111111" if _lum(bg) > 0.55 else "#FFFFFF"


def _head(style: Style, transparent: bool) -> str:
    fam = FONTS.get(style.font, FONTS["Anton"])
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family={fam}&family=Inter:wght@500;700;800&family=Space+Mono&display=block" rel="stylesheet">
<style>
:root {{ --bg:{style.bg}; --fg:{style.fg}; --accent:{style.accent}; }}
html,body {{ margin:0; width:{W}px; height:{H}px; overflow:hidden;
  background:{'transparent' if transparent else 'var(--bg)'}; }}
* {{ box-sizing:border-box; }}
body {{ font-family:'{style.font}', 'Arial Black', Impact, sans-serif; }}
.blob {{ position:absolute; border-radius:50%; background:var(--accent); }}
@keyframes drift {{ from {{ transform:translate(0,0) rotate(0deg) scale(1); }}
                   to {{ transform:translate(-120px,160px) rotate(40deg) scale(1.15); }} }}
@keyframes spin {{ to {{ transform:rotate(360deg); }} }}
</style>"""


def _fit(text: str, max_px: int, min_px: int, chars_per_line: float) -> int:
    longest = max((len(w) for w in text.split()), default=1)
    size = int(W * 0.78 / max(longest, chars_per_line * 0.55) * 1.7)
    return max(min_px, min(max_px, size))


def title_html(text: str, duration_s: float, style: Style) -> str:
    """Full-screen kinetic type: lines slam in from alternating sides over drifting shapes."""
    words = text.upper().split()
    lines, cur = [], ""
    for w in words:
        if len(f"{cur} {w}".strip()) <= 9 or not cur:
            cur = f"{cur} {w}".strip()
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    size = max(110, min(260, int(W * 0.80 / max(len(ln) for ln in lines) * 1.75)))
    rows = "".join(
        f'<div class="ln {"l" if i % 2 == 0 else "r"}{" hi" if i == len(lines) - 1 else ""}" '
        f'style="animation-delay:{120 + i * 160}ms">{html.escape(ln)}</div>'
        for i, ln in enumerate(lines))
    fg = style.fg or readable_on(style.bg)
    return _head(style, False) + f"""
<style>
.stage {{ position:absolute; inset:0; display:flex; flex-direction:column;
  justify-content:center; align-items:center; padding:0 {SAFE['right']}px 0 {SAFE['left']}px; }}
.ln {{ font-size:{size}px; line-height:.95; color:{fg}; opacity:0; white-space:nowrap;
  animation-duration:520ms; animation-fill-mode:forwards;
  animation-timing-function:cubic-bezier(.16,1.3,.3,1); }}
.ln.l {{ animation-name:inl; }} .ln.r {{ animation-name:inr; }}
.ln.hi {{ color:var(--accent); }}
@keyframes inl {{ from {{ opacity:0; transform:translateX(-110%) skewX(18deg); }}
                 to {{ opacity:1; transform:none; }} }}
@keyframes inr {{ from {{ opacity:0; transform:translateX(110%) skewX(-18deg); }}
                 to {{ opacity:1; transform:none; }} }}
.b1 {{ width:620px; height:620px; left:-180px; top:180px; opacity:.9;
  animation:drift {duration_s * 2:.1f}s linear forwards; }}
.b2 {{ width:300px; height:300px; right:-60px; bottom:300px; opacity:.55;
  animation:drift {duration_s * 1.6:.1f}s linear reverse forwards; }}
.ring {{ position:absolute; width:900px; height:900px; left:90px; top:510px;
  border:14px dashed {fg}; border-radius:50%; opacity:.12;
  animation:spin {duration_s * 3:.1f}s linear forwards; }}
</style></head><body><div class="blob b1"></div><div class="blob b2"></div>
<div class="ring"></div><div class="stage">{rows}</div></body></html>"""


def super_html(headline: str, duration_s: float, style: Style, zone: str = "lower",
               align: str = "left", kicker: str | None = None, emphasis: str | None = None,
               luminance: float = 0.3, clutter: float = 0.1) -> str:
    """Ad-style super: small accent kicker over a clean display headline.

    Masked word-by-word reveal, accent bar, colour picked from the zone's brightness,
    a soft local scrim only when the background is busy. No meme stroke.
    """
    t, b = ZONE_BANDS.get(zone, ZONE_BANDS["lower"])
    words = headline.split()
    width = W * (1 - 0.07 - 0.14)
    n = len(words)
    size = 170 if n <= 2 else 138 if n <= 4 else 112
    longest = max((len(w) for w in words), default=4)
    size = int(min(size, width / (longest * 0.60)))
    dark_text = luminance > 0.58
    fg = "#111111" if dark_text else "#FFFFFF"
    shadow = ("0 1px 18px rgba(255,255,255,.55)" if dark_text
              else "0 2px 22px rgba(0,0,0,.55), 0 1px 3px rgba(0,0,0,.45)")
    scrim_rgb = "255,255,255" if dark_text else "0,0,0"
    scrim_a = 0.0 if clutter < 0.16 else min(0.5, 0.25 + clutter)
    key = (emphasis or "").strip(" .,!?").lower()
    spans = []
    for i, w in enumerate(words):
        cls = " em" if key and w.strip(" .,!?").lower() == key else ""
        spans.append(f'<span class="m"><span class="in{cls}" style="animation-delay:'
                     f'{80 + i * 45}ms">{html.escape(w)}</span></span>')
    kick = (f'<div class="kick">{html.escape(kicker)}</div>' if kicker else "")
    exit_ms = max(0, int((duration_s - 0.22) * 1000))
    a = "flex-start" if align == "left" else "center"
    return _head(style, True) + f"""
<style>
.block {{ position:absolute; left:{int(W * 0.07)}px; width:{int(width)}px;
  top:{int(H * t)}px; height:{int(H * (b - t))}px; display:flex; flex-direction:column;
  justify-content:center; align-items:{a}; text-align:{align};
  animation:out 200ms ease-in {exit_ms}ms forwards; }}
@keyframes out {{ to {{ opacity:0; transform:translateY(-12px); }} }}
.scrim {{ position:absolute; left:-60px; right:-60px; top:-40px; bottom:-40px; z-index:-1;
  background:radial-gradient(ellipse at {'30%' if align == 'left' else '50%'} 50%,
    rgba({scrim_rgb},{scrim_a}) 0%, rgba({scrim_rgb},0) 70%); opacity:0;
  animation:fade 300ms ease-out forwards; }}
@keyframes fade {{ to {{ opacity:1; }} }}
.kick {{ font-family:'Inter','Arial',sans-serif; font-weight:800; font-size:{max(48, int(size * 0.42))}px;
  letter-spacing:.12em; text-transform:uppercase; color:var(--accent); margin-bottom:14px;
  opacity:0; animation:up 320ms cubic-bezier(.2,.8,.2,1) 0ms forwards; text-shadow:{shadow}; }}
.head {{ font-size:{size}px; line-height:.94; letter-spacing:-.01em; color:{fg};
  text-transform:uppercase; text-shadow:{shadow}; }}
.m {{ display:inline-block; overflow:hidden; vertical-align:top; padding:0 .08em .06em 0;
  margin-right:.18em; }}
.in {{ display:inline-block; transform:translateY(60%); opacity:0;
  animation:rise 300ms cubic-bezier(.2,.9,.25,1) forwards; }}
.in.em {{ color:var(--accent); }}
@keyframes rise {{ to {{ transform:none; opacity:1; }} }}
@keyframes up {{ from {{ opacity:0; transform:translateY(16px); }} to {{ opacity:1; transform:none; }} }}
.bar {{ height:10px; width:{int(min(width, size * 2.2))}px; background:var(--accent); margin-top:22px;
  transform:scaleX(0); transform-origin:{'left' if align == 'left' else 'center'};
  animation:grow 420ms cubic-bezier(.2,.8,.2,1) 380ms forwards; }}
@keyframes grow {{ to {{ transform:none; }} }}
</style></head><body><div class="block"><div class="scrim"></div>{kick}
<div class="head">{''.join(spans)}</div><div class="bar"></div></div></body></html>"""


def lockup_html(brand: str, tagline: str | None, cta: str | None, duration_s: float,
                style: Style, zone: str = "lower") -> str:
    """Transparent brand lockup laid over the final hero shot (no full-screen card)."""
    up = zone in ("top", "upper")
    letters, size = _brand_letters(brand, 200, 40)
    tag = f'<div class="tag">{html.escape(tagline)}</div>' if tagline else ""
    pill = f'<div class="cta">{html.escape(cta)}</div>' if cta else ""
    return _head(style, True) + f"""
<style>
.scrim {{ position:absolute; inset:0; opacity:0;
  background:linear-gradient(to {'bottom' if up else 'top'}, rgba(0,0,0,.82) 0%, rgba(0,0,0,.55) 38%, rgba(0,0,0,0) 70%);
  animation:fade 500ms ease-out forwards; }}
@keyframes fade {{ to {{ opacity:1; }} }}
.stage {{ position:absolute; left:{SAFE['left']}px; right:{SAFE['right']}px;
  top:{SAFE['top'] if up else int(H * 0.46)}px; bottom:{int(H * 0.50) if up else int(H * 0.26)}px;
  display:flex; flex-direction:column; justify-content:{'flex-start' if up else 'flex-end'};
  align-items:center; gap:34px; text-align:center; }}
.brand {{ font-size:{size}px; line-height:.95; color:#fff; text-shadow:0 6px 30px rgba(0,0,0,.5); }}
.ch {{ display:inline-block; opacity:0; animation:rise 560ms cubic-bezier(.2,1.5,.35,1) forwards; }}
@keyframes rise {{ from {{ opacity:0; transform:translateY(90px) scale(.7); }} to {{ opacity:1; transform:none; }} }}
.word {{ display:inline-block; white-space:nowrap; }}
.tag {{ font-size:{max(54, int(size * 0.34))}px; color:#fff; opacity:0; text-transform:uppercase;
  letter-spacing:.03em; animation:up 450ms ease-out 700ms forwards; }}
@keyframes up {{ from {{ opacity:0; transform:translateY(30px); }} to {{ opacity:1; transform:none; }} }}
.cta {{ font-size:{max(46, int(size * 0.27))}px; padding:22px 56px; border-radius:999px; opacity:0;
  background:var(--accent); color:{readable_on(style.accent)}; text-transform:uppercase;
  animation:popin 420ms cubic-bezier(.2,1.8,.4,1) 1050ms forwards; }}
@keyframes popin {{ from {{ opacity:0; transform:scale(.3); }} to {{ opacity:1; transform:none; }} }}
</style></head><body><div class="scrim"></div>
<div class="stage"><div class="brand">{letters}</div>{tag}{pill}</div></body></html>"""


# ---------- product UI shots (digital products): crisp, true interface in a phone ----------

def _phone(style: Style, inner: str, duration_s: float, app_bg: str, extra_css: str = "",
           clock: str = "9:41") -> str:
    """Full-frame shot: brand background, drifting accent shape, a phone that settles in
    and floats, the app screen inside. `inner` is the screen's HTML."""
    return _head(style, False) + f"""
<style>
.bgblob {{ position:absolute; width:900px; height:900px; border-radius:50%; left:-260px;
  top:-160px; background:var(--accent); opacity:.22; filter:blur(40px);
  animation:drift {duration_s * 2:.1f}s linear forwards; }}
.stage {{ position:absolute; inset:0; perspective:1600px; }}
.phone {{ position:absolute; left:100px; top:110px; width:880px; height:1700px; border-radius:116px;
  background:#0B0B0C; box-shadow:0 60px 120px rgba(0,0,0,.35), 0 0 0 3px rgba(255,255,255,.06) inset;
  transform-origin:50% 60%; animation:settle 650ms cubic-bezier(.2,.9,.25,1) forwards,
  float {duration_s * 2:.1f}s ease-in-out 650ms forwards; transform:translateY(80px) rotateX(14deg) scale(.96); }}
@keyframes settle {{ to {{ transform:none; }} }}
@keyframes float {{ to {{ transform:translateY(-14px) scale(1.025); }} }}
.screen {{ position:absolute; inset:22px; border-radius:84px; overflow:hidden; background:{app_bg};
  font-family:'Inter','Arial',sans-serif; color:#1A1A1A; }}
.notch {{ position:absolute; top:22px; left:50%; width:200px; height:56px; margin-left:-100px;
  border-radius:40px; background:#0B0B0C; z-index:5; }}
.status {{ position:absolute; top:34px; left:64px; right:64px; display:flex; justify-content:space-between;
  font-weight:700; font-size:30px; color:#1A1A1A; }}
.app {{ position:absolute; top:130px; left:56px; right:56px; bottom:56px; }}
.apptitle {{ font-family:'{style.font}','Inter',sans-serif; font-size:72px; line-height:1.02; color:#141414; }}
.appsub {{ margin-top:12px; font-size:32px; color:#8A8A85; letter-spacing:.02em; }}
.rule {{ height:5px; background:var(--accent); margin:30px 0 40px; width:150px; }}
{extra_css}
</style></head><body><div class="bgblob"></div><div class="stage"><div class="phone">
<div class="notch"></div><div class="screen"><div class="status"><span>{clock}</span><span>&#9679;&#9679;&#9679;</span></div>
<div class="app">{inner}</div></div></div></div></body></html>"""


def ui_notes_html(content: dict, duration_s: float, style: Style, app_bg: str = "#FBFBF7") -> str:
    """Before -> after: raw input appears line by line (notes, a request, messy data), a
    sweep passes, then the finished result (headings + items) builds in. Works for any
    product that turns X into Y."""
    rough = [str(x) for x in (content.get("before") or content.get("rough") or [])][:5]
    sections = content.get("sections", [])[:3]
    title = html.escape(str(content.get("title", "Notes")))
    d = duration_s
    step = min(0.22, (d * 0.38) / max(len(rough), 1))
    t_enh = 0.2 + step * len(rough) + 0.1
    t_sum = t_enh + 0.35
    item_step = min(0.12, max(0.05, (d - t_sum - 0.3) / max(sum(len(s.get("items", [])) + 1
                                                             for s in sections), 1)))
    rough_html = "".join(
        f'<div class="rl" style="animation-delay:{int((0.2 + i * step) * 1000)}ms">'
        f"{html.escape(line)}</div>" for i, line in enumerate(rough))
    k, sec_html = 0, ""
    for sec in sections:
        sec_html += (f'<div class="sh" style="animation-delay:{int((t_sum + k * item_step) * 1000)}ms">'
                     f'{html.escape(str(sec.get("heading", "")))}</div>')
        k += 1
        for it in sec.get("items", [])[:3]:
            sec_html += (f'<div class="it" style="animation-delay:{int((t_sum + k * item_step) * 1000)}ms">'
                         f'<span class="cb"></span>{html.escape(str(it))}</div>')
            k += 1
    css = f"""
.rough {{ position:relative; animation:away 300ms ease-in {int(t_sum * 1000 - 120)}ms forwards; }}
@keyframes away {{ to {{ opacity:0; transform:translateY(-30px); height:0; }} }}
.rl {{ font-family:'Space Mono','Courier New',monospace; font-size:50px; line-height:1.5; color:#55554F;
  clip-path:inset(0 100% 0 0); animation:type {int(step * 1000 + 120)}ms steps(14) forwards; }}
@keyframes type {{ to {{ clip-path:inset(0 0 0 0); }} }}
.enh {{ position:absolute; left:-40px; right:-40px; top:330px; height:560px; opacity:0;
  background:linear-gradient(100deg, transparent 0%, var(--accent) 45%, transparent 90%);
  mix-blend-mode:multiply; animation:sweep 420ms ease-in-out {int(t_enh * 1000)}ms forwards; }}
@keyframes sweep {{ 0% {{ opacity:.0; transform:translateX(-80%); }} 30% {{ opacity:.55; }}
  100% {{ opacity:0; transform:translateX(80%); }} }}
.pill {{ display:inline-block; margin-top:22px; padding:10px 26px; border-radius:999px; font-size:30px;
  font-weight:800; letter-spacing:.08em; text-transform:uppercase; background:var(--accent);
  color:{readable_on(style.accent)}; opacity:0; animation:pop 260ms ease-out {int(t_enh * 1000)}ms forwards; }}
@keyframes pop {{ from {{ opacity:0; transform:scale(.6); }} to {{ opacity:1; transform:none; }} }}
.summary {{ position:absolute; top:330px; left:0; right:0; }}
.sh {{ font-size:34px; font-weight:800; letter-spacing:.12em; text-transform:uppercase; color:#141414;
  margin:40px 0 16px; opacity:0; animation:rise 280ms ease-out forwards; }}
.it {{ font-size:50px; line-height:1.25; color:#1E1E1E; margin:18px 0; display:flex; gap:20px;
  align-items:flex-start; opacity:0; animation:rise 280ms ease-out forwards; }}
.cb {{ flex:none; width:38px; height:38px; margin-top:8px; border-radius:8px; border:4px solid var(--accent); }}
@keyframes rise {{ from {{ opacity:0; transform:translateY(18px); }} to {{ opacity:1; transform:none; }} }}"""
    sub = html.escape(str(content.get("subtitle", "")))
    done = html.escape(str(content.get("after_label", "Done")))
    inner = (f'<div class="apptitle">{title}</div><div class="appsub">{sub}</div>'
             f'<div class="pill">&#10022; {done}</div><div class="rule"></div>'
             f'<div class="rough">{rough_html}</div><div class="enh"></div>'
             f'<div class="summary">{sec_html}</div>')
    return _phone(style, inner, duration_s, app_bg, css)


def ui_chat_html(content: dict, duration_s: float, style: Style, app_bg: str = "#FBFBF7") -> str:
    """User question types in, a thinking indicator, then the answer streams in."""
    q = str(content.get("question", ""))
    ans = [str(x) for x in content.get("answer", [])][:4]
    title = html.escape(str(content.get("title", "Ask")))
    d = duration_s
    q_span = min(0.7, d * 0.25)
    per_char = q_span / max(len(q), 1)
    t_think = 0.25 + q_span + 0.05
    t_ans = t_think + min(0.35, d * 0.12)
    a_step = min(0.18, max(0.08, (d - t_ans - 0.25) / max(len(ans), 1)))
    words, k, parts = q.split(" "), 0, []
    for w in words:
        chars = "".join(f'<span class="ch" style="animation-delay:{int((0.25 + (k + j) * per_char) * 1000)}ms">'
                        f'{html.escape(c)}</span>' for j, c in enumerate(w))
        parts.append(f'<span class="qw">{chars}</span>')
        k += len(w) + 1
    q_html = " ".join(parts)
    a_html = "".join(f'<div class="al" style="animation-delay:{int((t_ans + i * a_step) * 1000)}ms">'
                     f'<span class="dot"></span>{html.escape(line)}</div>' for i, line in enumerate(ans))
    css = f"""
.q {{ margin-left:auto; max-width:86%; background:var(--accent); color:{readable_on(style.accent)};
  font-size:52px; line-height:1.25; padding:32px 40px; border-radius:44px 44px 12px 44px; width:fit-content; }}
.qw {{ display:inline-block; white-space:nowrap; }}
.ch {{ opacity:0; animation:on 1ms linear forwards; }}
@keyframes on {{ to {{ opacity:1; }} }}
.think {{ margin-top:34px; display:flex; gap:12px; opacity:0;
  animation:on 1ms linear {int(t_think * 1000)}ms forwards, off 1ms linear {int(t_ans * 1000)}ms forwards; }}
@keyframes off {{ to {{ opacity:0; height:0; margin:0; }} }}
.think span {{ width:18px; height:18px; border-radius:50%; background:#B5B5AE; }}
.a {{ margin-top:30px; background:#FFFFFF; border:2px solid #ECECE6; border-radius:40px 40px 40px 10px;
  padding:30px 34px; box-shadow:0 10px 30px rgba(0,0,0,.06); opacity:0;
  animation:on 1ms linear {int(t_ans * 1000)}ms forwards; }}
.al {{ font-size:50px; line-height:1.28; color:#1E1E1E; margin:10px 0; display:flex; gap:18px;
  opacity:0; animation:rise 260ms ease-out forwards; }}
.dot {{ flex:none; width:18px; height:18px; border-radius:50%; background:var(--accent); margin-top:22px; }}
@keyframes rise {{ from {{ opacity:0; transform:translateY(14px); }} to {{ opacity:1; transform:none; }} }}"""
    inner = (f'<div class="apptitle">{title}</div><div class="rule"></div>'
             f'<div class="q">{q_html}</div><div class="think"><span></span><span></span><span></span></div>'
             f'<div class="a">{a_html}</div>')
    return _phone(style, inner, duration_s, app_bg, css)


def ui_screen_html(content: dict, duration_s: float, style: Style, screenshot: str | None) -> str:
    """The real product page (site screenshot) scrolling inside the phone, with an
    optional highlight label."""
    import base64
    import mimetypes
    img = ""
    if screenshot and Path(screenshot).exists():
        mime = mimetypes.guess_type(screenshot)[0] or "image/png"
        data = base64.b64encode(Path(screenshot).read_bytes()).decode()
        img = f'<img class="shot" src="data:{mime};base64,{data}">'
    hl = content.get("highlight")
    label = (f'<div class="hl">{html.escape(str(hl))}</div>' if hl else "")
    css = f"""
.app {{ top:0; left:0; right:0; bottom:0; }}
.shot {{ width:100%; display:block; animation:scroll {duration_s:.2f}s cubic-bezier(.45,0,.25,1) 300ms forwards; }}
@keyframes scroll {{ to {{ transform:translateY(-24%); }} }}
.hl {{ position:absolute; left:50%; bottom:180px; transform:translateX(-50%) scale(.6); opacity:0;
  padding:18px 34px; border-radius:999px; background:var(--accent); color:{readable_on(style.accent)};
  font-family:'{style.font}','Inter',sans-serif; font-size:40px; white-space:nowrap;
  box-shadow:0 14px 40px rgba(0,0,0,.25); animation:pop 300ms cubic-bezier(.2,1.6,.4,1)
  {int(duration_s * 450)}ms forwards; }}
@keyframes pop {{ to {{ opacity:1; transform:translateX(-50%); }} }}"""
    return _phone(style, img + label, duration_s, "#FFFFFF", css)


def ui_stats_html(content: dict, duration_s: float, style: Style, app_bg: str = "#FBFBF7") -> str:
    """Dashboard: metric cards slide in and integer values count up; a bar chart grows."""
    stats = content.get("stats", [])[:3]
    bars = [float(b) for b in content.get("bars", []) if isinstance(b, (int, float))][:8]
    title = html.escape(str(content.get("title", "Overview")))
    sub = html.escape(str(content.get("subtitle", "")))
    count_ms = int(min(1.2, duration_s * 0.45) * 1000)
    cards, props = "", []
    for i, st in enumerate(stats):
        raw = str(st.get("value", "")).strip()
        m = re.match(r"^(\D*)(\d[\d,]*)(\D*)$", raw)
        delay = int((0.15 + i * 0.12) * 1000)
        if m and int(m.group(2).replace(",", "")) <= 10_000_000:
            n = int(m.group(2).replace(",", ""))
            props.append(
                f"@property --n{i} {{ syntax:'<integer>'; initial-value:0; inherits:false; }}\n"
                f".v{i} {{ --n{i}:0; counter-reset:c{i} var(--n{i}); "
                f"animation:cnt{i} {count_ms}ms cubic-bezier(.2,.8,.2,1) {delay + 150}ms forwards; }}\n"
                f".v{i}::after {{ content:counter(c{i}); }}\n"
                f"@keyframes cnt{i} {{ to {{ --n{i}:{n}; }} }}\n")
            value = f'{html.escape(m.group(1))}<span class="v{i}"></span>{html.escape(m.group(3))}'
        else:
            value = html.escape(raw)
        delta = html.escape(str(st.get("delta", "") or ""))
        cards += (f'<div class="card" style="animation-delay:{delay}ms"><div class="lab">'
                  f'{html.escape(str(st.get("label", "")))}</div><div class="val">{value}</div>'
                  + (f'<div class="dl">{delta}</div>' if delta else "") + "</div>")
    top = max(bars) if bars else 1
    t_bars = 0.15 + len(stats) * 0.12 + 0.2
    bar_html = "".join(
        f'<div class="bar" style="height:{max(6, b / top * 100):.0f}%;animation-delay:'
        f'{int((t_bars + i * 0.06) * 1000)}ms"></div>' for i, b in enumerate(bars))
    css = "".join(props) + f"""
.card {{ background:#FFFFFF; border:2px solid #ECECE6; border-radius:36px; padding:30px 36px;
  margin-bottom:24px; box-shadow:0 10px 30px rgba(0,0,0,.05); opacity:0;
  animation:rise 320ms cubic-bezier(.2,.8,.2,1) forwards; }}
.lab {{ font-size:28px; font-weight:700; letter-spacing:.08em; text-transform:uppercase; color:#8A8A85; }}
.val {{ font-family:'{style.font}','Inter',sans-serif; font-size:96px; line-height:1.05; color:#141414; }}
.dl {{ display:inline-block; margin-top:6px; padding:6px 18px; border-radius:999px; font-size:28px;
  font-weight:800; background:var(--accent); color:{readable_on(style.accent)}; }}
.chart {{ display:flex; align-items:flex-end; gap:18px; height:260px; margin-top:20px; }}
.bar {{ flex:1; background:var(--accent); border-radius:14px 14px 4px 4px; transform:scaleY(0);
  transform-origin:bottom; animation:grow 420ms cubic-bezier(.2,.8,.2,1) forwards; }}
@keyframes grow {{ to {{ transform:none; }} }}
@keyframes rise {{ from {{ opacity:0; transform:translateY(24px); }} to {{ opacity:1; transform:none; }} }}"""
    inner = (f'<div class="apptitle">{title}</div><div class="appsub">{sub}</div><div class="rule"></div>'
             f'{cards}' + (f'<div class="chart">{bar_html}</div>' if bars else ""))
    return _phone(style, inner, duration_s, app_bg, css)


def ui_notify_html(content: dict, duration_s: float, style: Style) -> str:
    """Lock screen: big clock, then notifications slide in and stack (delivery, banking,
    calendar, messaging, order status...)."""
    items = content.get("items", [])[:4]
    step = min(0.45, max(0.18, (duration_s - 0.6) / max(len(items), 1)))
    clock = html.escape(str(content.get("time", "9:41")))
    date = html.escape(str(content.get("date", "Monday")))
    notes = "".join(
        f'<div class="nt" style="animation-delay:{int((0.35 + i * step) * 1000)}ms">'
        f'<div class="ic"></div><div class="tx"><div class="hd"><b>{html.escape(str(it.get("app", "")))}</b>'
        f'<span>{html.escape(str(it.get("time", "now")))}</span></div>'
        f'<div class="bd">{html.escape(str(it.get("text", "")))}</div></div></div>'
        for i, it in enumerate(items))
    css = f"""
.screen {{ background:linear-gradient(180deg, {style.bg} 0%, #1C1C1E 120%); }}
.status {{ color:#FFFFFF; }}
.clock {{ text-align:center; color:#FFFFFF; font-family:'Inter',sans-serif; font-weight:500;
  font-size:190px; line-height:1; margin-top:60px; text-shadow:0 4px 30px rgba(0,0,0,.25); }}
.date {{ text-align:center; color:rgba(255,255,255,.85); font-size:40px; font-weight:700; margin-top:10px; }}
.stack {{ position:absolute; left:0; right:0; top:460px; display:flex; flex-direction:column; gap:20px; }}
.nt {{ display:flex; gap:22px; padding:26px 28px; border-radius:40px; background:rgba(255,255,255,.9);
  box-shadow:0 14px 40px rgba(0,0,0,.18); opacity:0;
  transform:translateY(-60px) scale(.96); animation:drop 420ms cubic-bezier(.2,1.3,.35,1) forwards; }}
@keyframes drop {{ to {{ opacity:1; transform:none; }} }}
.ic {{ flex:none; width:76px; height:76px; border-radius:20px; background:var(--accent); }}
.tx {{ flex:1; min-width:0; }}
.hd {{ display:flex; justify-content:space-between; font-size:28px; color:#1A1A1A; }}
.hd span {{ color:#8A8A85; }}
.bd {{ font-size:40px; line-height:1.26; color:#1A1A1A; margin-top:4px; }}"""
    inner = f'<div class="clock">{clock}</div><div class="date">{date}</div><div class="stack">{notes}</div>'
    return _phone(style, inner, duration_s, style.bg, css, clock=clock)


def ui_html(template: str, content: dict, duration_s: float, style: Style,
            screenshot: str | None = None, app_bg: str = "#FBFBF7") -> str:
    if template == "chat_answer":
        return ui_chat_html(content, duration_s, style, app_bg)
    if template == "screen_scroll":
        return ui_screen_html(content, duration_s, style, screenshot)
    if template == "stat_dashboard":
        return ui_stats_html(content, duration_s, style, app_bg)
    if template == "notification":
        return ui_notify_html(content, duration_s, style)
    return ui_notes_html(content, duration_s, style, app_bg)  # before_after / notes_to_summary


def _brand_letters(brand: str, delay0: int, step: int) -> tuple[str, int]:
    """Letter-by-letter spans grouped per word (words never break mid-word); returns
    (html, font_size) sized by the longest word so long names go onto two lines."""
    words = brand.upper().split()
    longest = max((len(w) for w in words), default=4)
    size = max(110, min(230, int(W * 0.76 / max(longest, 4) * 1.55)))
    out, i = [], 0
    for w in words:
        chars = "".join(f'<span class="ch" style="animation-delay:{delay0 + (i + j) * step}ms">'
                        f"{html.escape(c)}</span>" for j, c in enumerate(w))
        out.append(f'<span class="word">{chars}</span>')
        i += len(w)
    return " ".join(out), size


SEEK_JS = """t => { for (const a of document.getAnimations()) { a.pause(); a.currentTime = t; } }"""


class MotionRenderer:
    """Renders template HTML to PNG frame sequences with a shared headless Chromium."""

    def __init__(self, max_pages: int = 3):
        self._sem = asyncio.Semaphore(max_pages)
        self._pw = None
        self._browser = None

    async def __aenter__(self) -> "MotionRenderer":
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=True)
        return self

    async def __aexit__(self, *exc) -> None:
        await self._browser.close()
        await self._pw.stop()

    async def render(self, page_html: str, duration_s: float, out_dir: Path,
                     transparent: bool, lead_s: float = 0.0) -> str:
        """Write frames to out_dir/f_0000.png… and return the ffmpeg input pattern."""
        out_dir.mkdir(parents=True, exist_ok=True)
        frames = max(1, round((duration_s + lead_s) * FPS))
        async with self._sem:
            page = await self._browser.new_page(viewport={"width": W, "height": H})
            try:
                await page.set_content(page_html, wait_until="networkidle", timeout=20000)
                await page.evaluate("document.fonts.ready.then(() => true)")
                for i in range(frames):
                    await page.evaluate(SEEK_JS, max(0.0, i / FPS - lead_s) * 1000)
                    await page.screenshot(path=str(out_dir / f"f_{i:04d}.png"),
                                          omit_background=transparent)
            finally:
                await page.close()
        return str(out_dir / "f_%04d.png")
