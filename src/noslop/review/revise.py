"""Turn a judgement into concrete changes and apply them (SPEC §7.3).

One director call converts the judge's actions into a RevisionPlan (rewritten shots,
retimes, order, removals, copy notes, music change). Code then applies it: only the
regenerated shots go back to MiniMax; everything else is a cheap re-edit.
"""

from __future__ import annotations

import asyncio
import json

from noslop.creative.director import validate
from noslop.llm import chat_json, new_session_id
from noslop.production.producer import compile_shot, render_ui_shots
from noslop.schemas import FilmShot, Judgement, Production, RevisionPlan
from noslop.tools.fal import Asset, FalTools
from noslop.tracer import Tracer

MAX_REGEN = 3

SYSTEM = """You are the commercial director revising your own film from the judge's notes.
Turn the judge's actions into a RevisionPlan:
- For each `regenerate_shot` (max 3, the ones that hurt the film most): set regenerate=true and
  write the full new shot in `new` (same id, same beat, duration within 0.4 s of the original,
  same cast/location/product tokens [p1] [L1] [P1]). Rewrite `action` so the new take shows
  exactly what the judge asked for, as ONE clear, simple, physically plausible action. Fix
  continuity explicitly (e.g. "he is holding the product from the reference", "now outside on the street
  outside"). Keep light readable on a phone: motivated light on faces and product.
  Camera: use the vocabulary (static, truck_left/right, pan, tilt, arc, crane, follow, handheld,
  push_in/pull_out) with small amplitude unless the shot needs more; prefer static or sideways.
- `retime`: set duration_s (1.2-3.0 s) on that shot.
- `reorder`: set `order` to the full list of shot ids in the new order (keep the last shot last).
- `remove_shot`: add to `remove` (never remove the last shot).
- `change_text`: copy the judge's note into `copy_feedback`.
- `swap_music` or audio problems (e.g. silence at the end): write a complete new instrumental
  `music_prompt` that keeps energy to the very end and ends on a hit; never ask for silence.
Never write text, logos or captions into footage. Return only the RevisionPlan JSON."""


async def plan_revision(prod: Production, j: Judgement, model: str, tracer: Tracer,
                        cut_id: str) -> RevisionPlan:
    user = json.dumps({"production": prod.model_dump(exclude={"concept"}),
                       "judgement": j.model_dump()})[:60000]
    with tracer.step(f"revise_plan_{cut_id}", agent="orchestrator", phase="revise",
                     model=model) as st:
        rev, meta = await chat_json(model, SYSTEM, user, RevisionPlan,
                                    session_id=new_session_id("revise"), max_tokens=10000)
        regen = [r for r in rev.shots if r.regenerate and r.new]
        for r in regen[MAX_REGEN:]:
            r.regenerate = False
        st.output(plan=rev.model_dump(), llm_ms=meta["ms"])
    return rev


def apply_edits(prod: Production, rev: RevisionPlan) -> tuple[Production, list[str]]:
    """Returns the revised production (new version) and ids of shots to regenerate."""
    p = prod.model_copy(deep=True)
    p.version += 1
    by_id = {s.id: s for s in p.shots}
    regen = []
    for r in rev.shots:
        if r.shot_id not in by_id:
            continue
        if r.regenerate and r.new and len(regen) < MAX_REGEN:
            new = FilmShot.model_validate({**r.new.model_dump(), "id": r.shot_id})
            by_id[r.shot_id] = new
            regen.append(r.shot_id)
        if r.duration_s:
            by_id[r.shot_id].duration_s = max(1.2, min(3.0, r.duration_s))
    last = p.shots[-1].id
    ids = [s.id for s in p.shots]
    if rev.order and set(rev.order) == set(ids):
        ids = [i for i in rev.order if i != last] + [last]
    ids = [i for i in ids if i not in set(rev.remove) - {last}]
    p.shots = [by_id[i] for i in ids]
    if rev.music_prompt:
        p.music_prompt = rev.music_prompt
    return p, regen


async def reshoot(p: Production, shot_ids: list[str], plates: dict[str, Asset], fal: FalTools,
                  tracer: Tracer, seed: int, cut_id: str,
                  screenshot: str | None = None) -> dict[str, Asset]:
    out: dict[str, Asset] = {}
    ui = [s for s in p.shots if s.id in shot_ids and s.kind in ("ui", "type")]
    out.update(await render_ui_shots(p, ui, fal.dir, screenshot, tag=f"_v{p.version}"))
    shot_ids = [sid for sid in shot_ids if sid not in out]
    with tracer.step(f"reshoot_{cut_id}", agent="asset_builder", phase="revise",
                     model=fal.cfg["video_ref"], inputs={"shots": shot_ids}) as st:
        async def one(i: int, sid: str) -> None:
            shot = next(s for s in p.shots if s.id == sid)
            prompt, refs = compile_shot(shot, p, plates)
            gen_s = round(min(6.0, max(2.5, shot.duration_s + 0.8)) * 2) / 2
            for fast in (False, True):
                try:
                    out[sid] = await fal.reference_to_video(
                        prompt, refs, name=f"shot_{sid}_v{p.version}", duration=gen_s,
                        seed=seed + 100 * p.version + i, fast=fast, step=st)
                    return
                except Exception:
                    continue

        await asyncio.gather(*(one(i, s) for i, s in enumerate(shot_ids)))
        st.output(reshot={k: v.path for k, v in out.items()},
                  failed=[s for s in shot_ids if s not in out], issues=validate_soft(p))
    return out


def validate_soft(p: Production) -> list[str]:
    from noslop.config import load_config
    return validate(p, load_config())
