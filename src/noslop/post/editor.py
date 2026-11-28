"""Editor (SPEC §6.5, v2): MiniMax takes -> a graded, cut, scored 1080x1920 film.

Per shot: trim the used window of the take, cover-crop to 1080x1920 (never stretch),
apply one grade for the whole film, and composite code-rendered motion graphics:
ad-style supers placed by the copy/layout pass, and the brand lockup on the final
hero shot. Shots are joined with xfade transitions; music + voiceover are mixed and
loudness-normalised to -14 LUFS.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from noslop.graphics.layout import ShotLayout
from noslop.graphics.motion import FPS, H, MotionRenderer, Style, W, lockup_html, super_html
from noslop.schemas import CopyPlan, Production
from noslop.tracer import Tracer

X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
        "-r", str(FPS)]
# ffmpeg xfade transition and its length for each transition_in
TRANSITIONS = {"cut": ("fade", 0.04), "match": ("fade", 0.08), "whip": ("smoothleft", 0.22),
               "fade": ("fade", 0.35)}
# One subtle grade for every shot so AI takes feel like one film. Kept light: phones
# punish crushed shadows, so no heavy vignette and a small lift in the shadows.
GRADE = ("eq=contrast=1.05:saturation=1.07:gamma=1.04,"
         "vignette=angle=PI/9,noise=alls=3:allf=t+u")


def _ff(args: list[str]) -> None:
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg: {r.stderr.strip()[:1200]}")


def _duration(path: str) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", path], capture_output=True, text=True).stdout
    return float(json.loads(out)["format"]["duration"])


@dataclass
class Placed:
    shot_id: str
    start_s: float          # where the shot starts in the final film
    seg_s: float


def plan_windows(p: Production, clips: dict[str, str]) -> dict[str, tuple[float, float]]:
    """(start in take, segment length) per shot; shared by layout analysis and the edit."""
    shots = [s for s in p.shots if s.id in clips]
    trans = [0.0] + [TRANSITIONS[s.transition_in][1] for s in shots[1:]]
    out = {}
    for k, s in enumerate(shots):
        seg = s.duration_s + (trans[k + 1] if k + 1 < len(shots) else 0)
        length = _duration(clips[s.id])
        start = 0.4 if length >= seg + 0.4 else max(0.0, length - seg)
        out[s.id] = (start, seg)
    return out


async def edit(p: Production, clips: dict[str, str], brand: str, out: Path, work: Path,
               tracer: Tracer, music: str | None = None, vo: dict[str, str] | None = None,
               copy: CopyPlan | None = None, layouts: dict[str, ShotLayout] | None = None,
               windows: dict[str, tuple[float, float]] | None = None
               ) -> tuple[Path, list[Placed]]:
    work.mkdir(parents=True, exist_ok=True)
    shots = [s for s in p.shots if s.id in clips]
    if not shots:
        raise RuntimeError("no clips to edit")
    windows = windows or plan_windows(p, clips)
    layouts = layouts or {}
    font = copy.font if copy else p.style.font
    style = Style(font=font, bg=p.style.bg, fg=p.style.fg, accent=p.style.accent)
    supers = {sp.shot_id: sp for sp in copy.supers} if copy else {}
    tagline = copy.tagline if copy else p.end_card.tagline
    cta = copy.cta if copy else p.end_card.cta
    lockup_zone = copy.lockup_zone if copy else "lower"

    with tracer.step("motion_graphics", agent="composer", phase="compose") as st:
        overlays: dict[str, str] = {}
        async with MotionRenderer(max_pages=3) as mr:
            jobs = {}
            for k, s in enumerate(shots):
                seg = windows[s.id][1]
                if k == len(shots) - 1:
                    jobs[s.id] = mr.render(lockup_html(brand, tagline, cta, seg, style,
                                                       zone=lockup_zone),
                                           seg, work / f"mg_{s.id}", True)
                elif s.id in supers:
                    sp = supers[s.id]
                    z = layouts[s.id].zones[sp.zone] if s.id in layouts else None
                    jobs[s.id] = mr.render(super_html(
                        sp.headline, seg, style, zone=sp.zone, align=sp.align, kicker=sp.kicker,
                        emphasis=sp.emphasis, luminance=z.luminance if z else 0.3,
                        clutter=z.clutter if z else 0.1), seg, work / f"mg_{s.id}", True)
                elif not copy and s.on_screen_text:   # no copy pass: director's text, best zone
                    zone = layouts[s.id].best if s.id in layouts else "lower"
                    jobs[s.id] = mr.render(super_html(s.on_screen_text, seg, style, zone=zone),
                                           seg, work / f"mg_{s.id}", True)
            for sid, pattern in zip(jobs, await asyncio.gather(*jobs.values())):
                overlays[sid] = pattern
        st.output(overlays=list(overlays), font=font, lockup_zone=lockup_zone)

    with tracer.step("edit", agent="composer", phase="compose",
                     inputs={"shots": [s.id for s in shots], "grade": GRADE}) as st:
        seg_files = []
        for k, s in enumerate(shots):
            start, seg = windows[s.id]
            frames = round(seg * FPS)
            base = (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={W}:{H},setsar=1,fps={FPS},tpad=stop_mode=clone:stop_duration=3,"
                    f"{GRADE}")
            f = work / f"seg_{k:02d}_{s.id}.mp4"
            if s.id in overlays:
                _ff(["-ss", f"{start:.2f}", "-i", clips[s.id], "-framerate", str(FPS), "-i",
                     overlays[s.id], "-filter_complex",
                     f"[0:v]{base}[b];[b][1:v]overlay=0:0:eof_action=pass,format=yuv420p",
                     "-frames:v", str(frames), *X264, "-an", str(f)])
            else:
                _ff(["-ss", f"{start:.2f}", "-i", clips[s.id], "-vf", f"{base},format=yuv420p",
                     "-frames:v", str(frames), *X264, "-an", str(f)])
            seg_files.append(f)

        # xfade chain
        segs = [windows[s.id][1] for s in shots]
        placed = [Placed(shots[0].id, 0.0, segs[0])]
        if len(seg_files) == 1:
            video, total = seg_files[0], segs[0]
        else:
            chain, cur, last = [], segs[0], "[0:v]"
            for k in range(1, len(seg_files)):
                kind, t = TRANSITIONS[shots[k].transition_in]
                offset = cur - t
                tag = f"[v{k}]"
                chain.append(f"{last}[{k}:v]xfade=transition={kind}:duration={t}:"
                             f"offset={offset:.3f}{tag}")
                placed.append(Placed(shots[k].id, offset, segs[k]))
                cur = offset + segs[k]
                last = tag
            total = cur
            video = work / "joined.mp4"
            inputs = [x for f in seg_files for x in ("-i", str(f))]
            _ff([*inputs, "-filter_complex", ";".join(chain), "-map", last, *X264, str(video)])

        # audio: music bed (+ voiceover lines at their shots), loudness to -14 LUFS
        a_inputs, a_filters, labels = [], [], []
        if music:
            a_inputs += ["-i", music]
            vol = 0.35 if vo else 0.9
            a_filters.append(f"[1:a]atrim=0:{total:.3f},volume={vol},"
                             f"afade=t=out:st={max(total - 0.6, 0):.3f}:d=0.6[m]")
            labels.append("[m]")
        n = len(a_inputs) // 2 + 1
        for pl in placed:
            if vo and pl.shot_id in vo:
                a_inputs += ["-i", vo[pl.shot_id]]
                ms = int((pl.start_s + 0.15) * 1000)
                a_filters.append(f"[{n}:a]adelay={ms}|{ms},volume=1.6[vo{n}]")
                labels.append(f"[vo{n}]")
                n += 1
        if labels:
            a_filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0,"
                             f"loudnorm=I=-14:TP=-1.5:LRA=11[a]")
            _ff(["-i", str(video), *a_inputs, "-filter_complex", ";".join(a_filters),
                 "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                 "-t", f"{total:.3f}", "-movflags", "+faststart", str(out)])
        else:
            _ff(["-i", str(video), "-f", "lavfi", "-i",
                 "anullsrc=channel_layout=stereo:sample_rate=48000", "-map", "0:v", "-map",
                 "1:a", "-c:v", "copy", "-c:a", "aac", "-t", f"{total:.3f}",
                 "-movflags", "+faststart", str(out)])
        st.output(cut=str(out), total_s=round(total, 2),
                  timeline=[pl.__dict__ for pl in placed])
    return out, placed
