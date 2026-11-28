"""Production: reference plates, then every shot as MiniMax reference-to-video.

Plates are continuity anchors: one full-body reference per cast member, one empty
plate per location, one clean product reference (built from the brand's own site
images). Shot prompts follow MiniMax H3's official prompt guide:

  1. reference roles   "Image 1 is the identity of the person (face, hair, wardrobe)
                        only; it is not a framing or composition reference."
  2. shot              size, angle, lens, subject, action (one clear beat)
  3. camera            official vocabulary + amplitude + speed
                        ("The camera holds a static shot.", "The camera trucks left
                        with small amplitude at slow speed.")
  4. framing hold      the shot size stays constant unless the move changes it
  5. look + constraints

Prompt expansion is disabled (config) so MiniMax does not add its own camera moves.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import time
from pathlib import Path

from noslop.graphics.motion import MotionRenderer, Style, readable_on, title_html, ui_html
from noslop.schemas import FilmShot, Production, canon
from noslop.tools.fal import Asset, FalTools
from noslop.tracer import Tracer

SIZE = {
    "EWS": ("extreme wide shot", "the person small in a large environment"),
    "WS": ("wide shot", "the person seen head to toe with the environment around them"),
    "MS": ("medium shot", "the person seen from the waist up"),
    "MCU": ("medium close-up", "the person seen from the chest up"),
    "CU": ("close-up", "the face or object filling most of the frame"),
    "ECU": ("extreme close-up", "a single detail filling the frame"),
    "MACRO": ("macro close-up", "a tiny product or texture detail filling the frame"),
}
ANGLE = {"eye": "eye-level", "low": "low-angle", "high": "high-angle",
         "overhead": "top-down overhead", "dutch": "dutch-angle", "pov": "first-person POV"}
MOVE = {  # MiniMax H3 official camera vocabulary
    "static": "The camera holds a static shot",
    "push_in": "The camera pushes in", "pull_out": "The camera pulls out",
    "truck_left": "The camera trucks left", "truck_right": "The camera trucks right",
    "pan_left": "The camera pans left", "pan_right": "The camera pans right",
    "tilt_up": "The camera tilts up", "tilt_down": "The camera tilts down",
    "arc_left": "The camera arcs left around the subject",
    "arc_right": "The camera arcs right around the subject",
    "crane_up": "The camera cranes up", "crane_down": "The camera cranes down",
    "follow": "The camera follows the subject, keeping the same distance",
    "handheld": "Handheld camera with subtle natural shake, holding the same framing",
}
TOKEN = re.compile(r"\[([pPlL]\d+)\]")
NO_TEXT = ("Do not introduce any text, letters, captions, logos, watermarks or signage "
           "that are not on the real product.")


def _plate_prompts(p: Production) -> dict[str, tuple[str, str]]:
    t = p.treatment
    out = {}
    for c in p.cast:
        # Full body, not a face close-up: a tight portrait pulls shots toward the face.
        out[canon(c.id)] = ("cast", f"Vertical 9:16 full-body character reference photo of "
                            f"{c.description}. Standing relaxed with a neutral, calm expression, facing the camera, head to toe "
                            "visible with space around them, face clearly visible and evenly "
                            "lit, plain light-grey studio background, natural skin texture, "
                            "sharp focus. No text.")
    for loc in p.locations:
        out[canon(loc.id)] = ("location", f"Vertical 9:16 cinematic photograph of "
                              f"{loc.description}. Empty, no people, well exposed with detail in the shadows. {t.lighting}. "
                              f"{t.color_grade}. No text, no signage.")
    for pr in p.products:
        out[canon(pr.id)] = ("product", f"Clean product reference photo of {pr.description}, "
                             "exactly as in the reference images: accurate shape, materials, "
                             "colours and label. Centred on a seamless neutral background, soft "
                             "studio light, sharp focus. No added text.")
    return out


def _camera(shot: FilmShot) -> str:
    base = MOVE[shot.camera_move]
    if shot.camera_move in ("static", "handheld", "follow"):
        return base + "."
    amp = "" if shot.camera_amplitude == "medium" else f" with {shot.camera_amplitude} amplitude"
    spd = "" if shot.camera_speed == "normal" else f" at {shot.camera_speed} speed"
    return f"{base}{amp}{spd}."


def compile_shot(shot: FilmShot, p: Production, plates: dict[str, Asset]) -> tuple[str, list[str]]:
    """Director-style prompt + ordered reference URLs for one shot."""
    order: list[str] = []
    for tok in TOKEN.findall(shot.action) + list(shot.refs):
        tok = canon(tok)
        if tok in plates and tok not in order:
            order.append(tok)
    order = order[:3]
    noun = {"p": "the person", "L": "the location", "P": "the product"}

    def phrase(m: re.Match) -> str:
        key = canon(m.group(1))
        if key not in order:
            return {"p": "a person", "L": "the location"}.get(key[0], "the product")
        return f"{noun[key[0]]} from Image {order.index(key) + 1}"

    roles = []
    for i, key in enumerate(order, 1):
        if key[0] == "p":
            roles.append(f"Image {i} is the identity of the person (face, hair, body, wardrobe) "
                         "only; it is not a framing or composition reference.")
        elif key[0] == "L":
            roles.append(f"Image {i} is the location: keep its architecture, materials and "
                         "colours, but light it as described below, not as in the image.")
        else:
            roles.append(f"Image {i} is the exact product; keep its shape, colours and label "
                         "consistent with the reference.")

    size_name, size_desc = SIZE[shot.shot_size]
    action = TOKEN.sub(phrase, shot.action).strip()
    if not action.endswith("."):
        action += "."
    changes_size = shot.camera_move in ("push_in", "pull_out", "crane_up", "crane_down")
    hold = ("" if changes_size else
            f" The framing stays a {size_name} for the whole shot; the camera does not move "
            "closer to the subject.")
    t = p.treatment
    angle = ANGLE.get(shot.angle, shot.angle)
    article = "An" if angle[0] in "aeiou" else "A"
    prompt = (f"{' '.join(roles)} "
              f"{article} {angle} {size_name} on a {shot.lens} lens, "
              f"{size_desc}. {action} {_camera(shot)}{hold} "
              f"Lighting: {shot.lighting}. Exposure: the face and the product are clearly lit and "
              f"readable on a phone screen, with a motivated key light; shadows keep detail. "
              f"Colour grade: {t.color_grade}. Premium brand "
              f"commercial cinematography, natural skin texture, fine film grain, vertical "
              f"9:16 composition. {NO_TEXT}")
    return prompt, [plates[k].url for k in order]


def _app_bg(p: Production) -> str:
    """Light app background from the brand style (UI screens are light by default)."""
    bg = p.style.bg
    return bg if readable_on(bg) == "#111111" else "#FBFBF7"


async def render_ui_shots(p: Production, shots: list[FilmShot], out_dir: Path,
                          screenshot: str | None, tag: str = "") -> dict[str, Asset]:
    """Render UI shots in code (real interface in a phone frame) and encode to mp4.
    A 0.4 s lead-in matches the editor's trim, so the animation starts on the cut."""
    if not shots:
        return {}
    style = Style(font=p.style.font, bg=p.style.bg, fg=p.style.fg, accent=p.style.accent)
    out: dict[str, Asset] = {}
    async with MotionRenderer(max_pages=3) as mr:
        async def one(shot: FilmShot) -> None:
            t0 = time.perf_counter()
            dur = shot.duration_s + 0.3
            frames_dir = out_dir / f"ui_{shot.id}{tag}"
            page = (title_html(shot.type_text or shot.on_screen_text or "", dur, style)
                    if shot.kind == "type" else
                    ui_html(shot.ui_template or "before_after", shot.ui_content, dur, style,
                            screenshot, _app_bg(p)))
            pattern = await mr.render(page, dur, frames_dir, False, lead_s=0.4)
            mp4 = out_dir / f"shot_{shot.id}{tag}-ui.mp4"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-framerate", "30", "-i", pattern,
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt",
                            "yuv420p", str(mp4)], check=True)
            out[shot.id] = Asset(path=str(mp4), url="", kind="video", endpoint="code:ui",
                                 seed=None, ms=int((time.perf_counter() - t0) * 1000),
                                 cached=False)

        await asyncio.gather(*(one(s) for s in shots))
    return out


async def produce(p: Production, fal: FalTools, tracer: Tracer, seed: int,
                  site_images: list[str], screenshot: str | None = None
                  ) -> tuple[dict[str, Asset], dict[str, Asset]]:
    """Returns (plates by token, clips by shot id). Failed shots are left out."""
    plates: dict[str, Asset] = {}
    with tracer.step("reference_plates", agent="asset_builder", phase="build",
                     model=fal.cfg["image"]) as st:
        specs = _plate_prompts(p)

        async def plate(tok: str, kind: str, prompt: str) -> None:
            refs = site_images[:2] if kind == "product" else []
            try:
                plates[tok] = await fal.generate_image(prompt, name=f"plate_{tok}", refs=refs,
                                                       seed=seed, step=st)
            except Exception:
                if refs:  # site images can be unusable; retry from the description alone
                    plates[tok] = await fal.generate_image(prompt, name=f"plate_{tok}",
                                                           seed=seed, step=st)
                else:
                    raise

        await asyncio.gather(*(plate(t, k, pr) for t, (k, pr) in specs.items()))
        for c in p.cast:
            c.portrait = plates[canon(c.id)].path
        for loc in p.locations:
            loc.plate = plates[canon(loc.id)].path
        for pr in p.products:
            pr.plate = plates[canon(pr.id)].path
        st.output(plates={k: v.path for k, v in plates.items()})

    clips: dict[str, Asset] = {}
    with tracer.step("shots", agent="asset_builder", phase="build",
                     model=fal.cfg["video_ref"]) as st:
        async def one(i: int, shot: FilmShot) -> None:
            prompt, refs = compile_shot(shot, p, plates)
            # Generate only a little longer than the edit needs: long takes drift and the
            # model fills spare seconds with extra camera travel.
            gen_s = round(min(6.0, max(2.5, shot.duration_s + 0.8)) * 2) / 2
            for fast in (False, True):  # H3 Max, then Turbo as the fallback
                try:
                    clips[shot.id] = await fal.reference_to_video(
                        prompt, refs, name=f"shot_{shot.id}", duration=gen_s,
                        seed=seed + i, fast=fast, step=st)
                    return
                except Exception:
                    continue

        footage = [s for s in p.shots if s.kind == "footage"]
        ui = [s for s in p.shots if s.kind in ("ui", "type")]
        ui_clips, _ = await asyncio.gather(
            render_ui_shots(p, ui, fal.dir, screenshot),
            asyncio.gather(*(one(i, s) for i, s in enumerate(footage))))
        clips.update(ui_clips)
        st.output(clips={k: v.path for k, v in clips.items()}, ui_shots=list(ui_clips),
                  missing=[s.id for s in p.shots if s.id not in clips])
    return plates, clips
