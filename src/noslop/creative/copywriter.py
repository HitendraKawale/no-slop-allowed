"""Copy + layout pass: the LLM sees the real frames and writes/places the supers.

Runs after the shots exist. Each shot is analysed (layout.py) on the exact window
the editor will use; the model gets annotated frames with zone costs, the dossier
and the plan, and returns a CopyPlan. Code then enforces placement: a super whose
zone has a face, or is much more cluttered than the best zone, is moved.
"""

from __future__ import annotations

import json
from pathlib import Path

from noslop import prompts
from noslop.graphics.layout import ShotLayout, analyse
from noslop.graphics.motion import FONTS, suggest_font
from noslop.llm import chat_json, image_part, new_session_id
from noslop.schemas import BrandDossier, Brief, CopyPlan, Production
from noslop.tracer import Tracer

MAX_SUPERS = 3


def analyse_shots(p: Production, windows: dict[str, tuple[float, float]], clips: dict[str, str],
                  out_dir: Path) -> dict[str, ShotLayout]:
    return {sid: analyse(sid, clips[sid], start, dur, out_dir / f"{sid}.png")
            for sid, (start, dur) in windows.items()}


def enforce(plan: CopyPlan, layouts: dict[str, ShotLayout], p: Production,
            last_shot: str) -> list[str]:
    """Fix placement and length problems in place; return what was changed."""
    notes = []
    durations = {s.id: s.duration_s for s in p.shots}
    kept = []
    for sp in plan.supers:
        if sp.shot_id not in layouts or sp.shot_id == last_shot:
            notes.append(f"dropped super on {sp.shot_id} (missing shot or lockup shot)")
            continue
        if next((s.kind for s in p.shots if s.id == sp.shot_id), "footage") in ("ui", "type"):
            notes.append(f"dropped super on {sp.shot_id} (shot already carries the words)")
            continue
        if durations.get(sp.shot_id, 0) < 1.2:
            notes.append(f"dropped super on {sp.shot_id} (shot too short to read)")
            continue
        words = sp.headline.split()
        if len(words) > 6:
            sp.headline = " ".join(words[:6])
            notes.append(f"trimmed headline on {sp.shot_id} to 6 words")
        lay = layouts[sp.shot_id]
        chosen, best = lay.zones[sp.zone], lay.zones[lay.best]
        if chosen.face > 0.02 or chosen.cost > best.cost + 0.12:
            notes.append(f"moved {sp.shot_id} super {sp.zone}->{lay.best} "
                         f"(face {chosen.face:.2f}, cost {chosen.cost:.2f} vs {best.cost:.2f})")
            sp.zone = lay.best
        kept.append(sp)
    if len(kept) > MAX_SUPERS:
        notes.append(f"kept first {MAX_SUPERS} of {len(kept)} supers")
        kept = kept[:MAX_SUPERS]
    plan.supers = kept
    if last_shot in layouts:
        lz = layouts[last_shot].zones
        up, low = lz["upper"].cost + 3 * lz["upper"].face, lz["lower"].cost + 3 * lz["lower"].face
        want = "upper" if up < low - 0.05 else "lower"
        if want != plan.lockup_zone and abs(up - low) > 0.08:
            notes.append(f"moved lockup {plan.lockup_zone}->{want}")
            plan.lockup_zone = want
    if plan.font not in FONTS:
        notes.append(f"unknown font {plan.font!r} -> Anton")
        plan.font = "Anton"
    return notes


async def write_copy(brief: Brief, dossier: BrandDossier, p: Production,
                     layouts: dict[str, ShotLayout], brand_fonts: list[str], model: str,
                     tracer: Tracer, feedback: list[str] | None = None,
                     previous: CopyPlan | None = None) -> CopyPlan:
    hint = suggest_font(brand_fonts)
    system = prompts.render("copy", brand_name=brief.name, fonts=", ".join(FONTS),
                            brand_fonts=(", ".join(brand_fonts) or "unknown")
                            + (f"; closest free match by style: {hint}" if hint else ""))
    plan_text = {
        "concept": p.concept.model_dump() if p.concept else None,
        "story": p.treatment.story,
        "director_draft_supers": {s.id: s.on_screen_text for s in p.shots if s.on_screen_text},
        "director_draft_end_card": p.end_card.model_dump(),
        "dossier": {k: getattr(dossier, k) for k in ("one_liner", "hero_product", "how_it_works",
                                                     "summary", "differentiators", "proof_points",
                                                     "customer_voice", "tone_of_voice",
                                                     "messaging", "audience", "warnings")},
    }
    user: list[dict] = [{"type": "text", "text": json.dumps(plan_text)[:20000]}]
    last_id = p.shots[-1].id
    for s in p.shots:
        if s.id not in layouts:
            continue
        lay = layouts[s.id]
        if s.kind in ("ui", "type"):
            user.append({"type": "text", "text": f"Shot {s.id} ({s.beat}, {s.duration_s}s): "
                                                 f"{s.kind} shot, already carries its own words "
                                                 f"(no super). {s.action[:160]}"})
            continue
        if s.duration_s < 1.4 and s.id != last_id:
            user.append({"type": "text", "text": f"Shot {s.id} ({s.beat}, {s.duration_s}s, "
                                                 f"{s.shot_size}): too short for a super. "
                                                 f"{s.action[:160]}"})
            continue
        user.append({"type": "text", "text": (
            f"Shot {s.id} ({s.beat}, {s.duration_s}s, {s.shot_size}): {s.action[:220]} | "
            f"zone costs {lay.summary()} | faces detected: {lay.faces}")})
        if lay.annotated:
            user.append(image_part(lay.annotated))
    if feedback:
        user.append({"type": "text", "text": (
            "The judge reviewed the previous cut. Previous copy: "
            + (previous.model_dump_json() if previous else "n/a")
            + "\nFix these notes:\n- " + "\n- ".join(feedback))})
    user.append({"type": "text", "text": "Write and place the supers, tagline, CTA and lockup."})

    with tracer.step("copy_layout", agent="orchestrator", phase="compose", model=model,
                     prompt=system[:4000]) as st:
        plan, meta = await chat_json(model, system, user, CopyPlan,
                                     session_id=new_session_id("copy"))
        st.output(draft=plan.model_dump(), llm_ms=meta["ms"])
        notes = enforce(plan, layouts, p, p.shots[-1].id)
        st.output(plan=plan.model_dump(), enforced=notes,
                  layouts={k: v.summary() for k, v in layouts.items()})
    return plan
