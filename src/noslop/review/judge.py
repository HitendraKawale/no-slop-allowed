"""Judge (SPEC §7): build a judge pack from a cut, measure facts, ask the VLM.

Judge pack (images the orchestrator model can read):
  - contact sheet, 2 fps, each tile labelled with time + shot id
  - first-2-seconds strip (6 frames) for the hook
  - keyframe grid, one large frame per shot, labelled
Facts measured in code (trusted over the model): per-shot brightness, silent
stretches, integrated loudness, duration.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from noslop import prompts
from noslop.llm import chat_json, image_part, new_session_id
from noslop.post.editor import Placed
from noslop.schemas import CopyPlan, Judgement, Production
from noslop.tracer import Tracer

TW, TH = 240, 426           # contact sheet tile (9:16)


def _font(size: int):
    for p in ("C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size=size)


def _frames(video: Path, times: list[float], size: tuple[int, int]) -> list[Image.Image]:
    out = []
    with tempfile.TemporaryDirectory() as td:
        for i, t in enumerate(times):
            f = Path(td) / f"{i}.png"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video),
                            "-frames:v", "1", "-vf", f"scale={size[0]}:{size[1]}", str(f)])
            out.append(Image.open(f).convert("RGB") if f.exists()
                       else Image.new("RGB", size, "black"))
    return out


def _label(img: Image.Image, text: str, size: int = 16) -> Image.Image:
    img = img.copy()
    d = ImageDraw.Draw(img)
    f = _font(size)
    w = d.textlength(text, font=f)
    d.rectangle((0, 0, w + 12, size + 8), fill=(0, 0, 0))
    d.text((6, 3), text, font=f, fill=(255, 230, 0))
    return img


def _grid(tiles: list[Image.Image], cols: int) -> Image.Image:
    w, h = tiles[0].size
    rows = (len(tiles) + cols - 1) // cols
    g = Image.new("RGB", (cols * w, rows * h), (20, 20, 20))
    for i, t in enumerate(tiles):
        g.paste(t, ((i % cols) * w, (i // cols) * h))
    return g


def _shot_at(t: float, placed: list[Placed]) -> str:
    sid = placed[0].shot_id
    for p in placed:
        if t >= p.start_s:
            sid = p.shot_id
    return sid


def _audio_facts(video: Path) -> dict:
    r = subprocess.run(["ffmpeg", "-nostats", "-i", str(video), "-af",
                        "ebur128,silencedetect=n=-40dB:d=0.6", "-f", "null", "-"],
                       capture_output=True, text=True).stderr
    lufs = re.findall(r"I:\s+(-?[\d.]+) LUFS", r)
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", r)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r)]
    spans = [(round(s, 2), round(e, 2)) for s, e in zip(starts, ends + [None] * len(starts))
             if e is not None]
    return {"integrated_lufs": float(lufs[-1]) if lufs else None, "silent_spans_s": spans}


@dataclass
class Pack:
    contact: str
    hook: str
    keyframes: str
    facts: dict


def build_pack(cut: Path, placed: list[Placed], out_dir: Path) -> Pack:
    out_dir.mkdir(parents=True, exist_ok=True)
    total = placed[-1].start_s + placed[-1].seg_s
    times = [round(t * 0.5, 2) for t in range(int(total * 2))]
    contact = [_label(f, f"{t:.1f}s {_shot_at(t, placed)}")
               for t, f in zip(times, _frames(cut, times, (TW, TH)))]
    _grid(contact, 9).save(out_dir / "contact.png")

    hook_t = [0.0, 0.33, 0.66, 1.0, 1.33, 1.66]
    _grid([_label(f, f"{t:.2f}s") for t, f in zip(hook_t, _frames(cut, hook_t, (TW, TH)))],
          6).save(out_dir / "hook.png")

    mids = [p.start_s + p.seg_s / 2 for p in placed]
    keys = _frames(cut, mids, (360, 640))
    _grid([_label(k, p.shot_id, 22) for k, p in zip(keys, placed)], 5).save(out_dir / "keys.png")

    brightness = {p.shot_id: round(float(np.asarray(k.convert("L")).mean() / 255), 3)
                  for k, p in zip(keys, placed)}
    facts = {"duration_s": round(total, 2), "shots": len(placed),
             "shot_brightness_0to1": brightness,
             "too_dark_shots": [s for s, b in brightness.items() if b < 0.20],
             "first_frame_brightness": round(float(np.asarray(
                 contact[0].convert("L")).mean() / 255), 3),
             **_audio_facts(cut)}
    return Pack(str(out_dir / "contact.png"), str(out_dir / "hook.png"),
                str(out_dir / "keys.png"), facts)


async def judge_cut(cut: Path, cut_id: str, brand: str, prod: Production, copy: CopyPlan | None,
                    placed: list[Placed], model: str, cfg: dict, tracer: Tracer, work: Path,
                    previous: Judgement | None = None, one_liner: str = ""
                    ) -> tuple[Judgement, Pack]:
    pack = build_pack(cut, placed, work / f"judge_{cut_id}")
    prev = ""
    if previous:
        prev = (f"- The previous cut scored {previous.weighted()} with these issues: "
                + "; ".join(e.note for e in previous.evidence[:8]) + ". Check they are fixed.")
    system = prompts.render("judge", cut_id=cut_id, brand_name=brand, previous_cut_note=prev,
                            ship_threshold=cfg["judge"]["ship_threshold"],
                            facts=json.dumps(pack.facts, indent=1))
    timeline = []
    for pl in placed:
        s = next(x for x in prod.shots if x.id == pl.shot_id)
        sp = next((x for x in (copy.supers if copy else []) if x.shot_id == s.id), None)
        timeline.append(f"{s.id} @{pl.start_s:.1f}s ({pl.seg_s:.1f}s) {s.beat} {s.shot_size} "
                        f"{s.camera_move} | planned: {s.action} | super: "
                        f"{(sp.kicker + ' / ' if sp and sp.kicker else '') + sp.headline if sp else '-'}")
    user = [{"type": "text", "text": (
        f"What the company does (research): {one_liner or 'n/a'}. Score `clarity` on whether a "
        f"stranger would understand this from the film alone, and whether the real product is "
        f"shown (not a metaphor).\n"
        f"Concept: {prod.concept.title if prod.concept else ''}: "
        f"{prod.concept.logline if prod.concept else ''}\nStory: {prod.treatment.story}\n"
        f"Music: {prod.music_prompt}\nLockup: {copy.tagline if copy else prod.end_card.tagline}"
        f" / {copy.cta if copy else prod.end_card.cta}\n\nTimeline:\n" + "\n".join(timeline))},
        {"type": "text", "text": "Contact sheet (2 fps):"}, image_part(pack.contact),
        {"type": "text", "text": "First 2 seconds:"}, image_part(pack.hook),
        {"type": "text", "text": "Keyframe per shot:"}, image_part(pack.keyframes),
        {"type": "text", "text": f"Return the judgement JSON with cut_id '{cut_id}'."}]
    with tracer.step(f"judge_{cut_id}", agent="orchestrator", phase="judge", model=model,
                     inputs={"facts": pack.facts}) as st:
        j, meta = await chat_json(model, system, user, Judgement,
                                  session_id=new_session_id("judge"), max_tokens=10000)
        j.cut_id = cut_id
        # code-enforced hard fails from measured facts
        if pack.facts["silent_spans_s"]:
            span = pack.facts["silent_spans_s"][-1]
            if span[1] - span[0] > 1.0:
                j.hard_fails.append(f"audio silent {span[0]}-{span[1]}s")
        st.output(judgement=j.model_dump(), weighted=j.weighted(), llm_ms=meta["ms"],
                  pack={"contact": pack.contact, "hook": pack.hook, "keys": pack.keyframes})
    return j, pack
