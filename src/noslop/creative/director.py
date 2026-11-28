"""Creative direction: 3 concepts -> weighted pick -> full production (treatment + shots).

Two LLM calls plus a validation pass. Validation enforces the craft rules the
prompt asks for; violations are sent back to the model once to fix.
"""

from __future__ import annotations

import json
import random
import re

from noslop import prompts
from noslop.graphics.motion import FONTS
from noslop.llm import chat_json, new_session_id
from noslop.schemas import BrandDossier, Brief, Concept, ConceptCritique, ConceptSet, Production, canon
from noslop.tracer import Tracer

TOKEN = re.compile(r"\[([pPlL]\d+)\]")


def _system(brief: Brief, cfg: dict, recent: list[str]) -> str:
    out = cfg["output"]
    return prompts.render(
        "creative", brand_name=brief.name, brand_url=brief.url,
        brief_description=brief.description, recent_formats=", ".join(recent) or "none",
        min_duration_s=out["min_duration_s"], max_duration_s=out["max_duration_s"],
        target_duration_s=out["target_duration_s"], fonts=", ".join(FONTS))


def pick_concept(concepts: list[Concept], rng: random.Random) -> tuple[Concept, list[float]]:
    """Weighted random among concepts that show the real product (product_truth >= 4):
    strong concepts usually win, but runs still vary."""
    truthful = [c for c in concepts if c.scores.get("product_truth", 5) >= 4]
    concepts = truthful or concepts
    weights = []
    for c in concepts:
        s = c.scores
        w = (2 * s.get("hook", 3) + 2 * s.get("brand_fit", 3) + 1.5 * s.get("feasibility", 3)
             + s.get("freshness", 3) + 2 * s.get("product_truth", 3))
        weights.append(max(w, 1) ** 2)
    return rng.choices(concepts, weights=weights, k=1)[0], weights


CRITIC = """You are the executive creative director at a top agency, reviewing three ad
concepts for a vertical TikTok / Instagram Reels spot before anything is shot. Be tough and
specific. Score each concept 1-10 on:
- insight: is it built on a true, specific human tension from the research (not a feature)?
- story: clear character + want, tension shown in the first 3 s, a turn CAUSED by the product,
  an emotional payoff, a final image that lands the message? Or is it a mood reel/montage?
- product_truth: is the real product clearly shown doing its real job?
- hook: would a scroller stop in the first second?
- specificity: real details, real product names, real customer words vs generic stock moments.
- brand_fit: does it feel like this brand and its voice?
- feasibility: can AI video (one action per shot, no legible text in footage, no crowds) plus
  code-rendered UI/type actually make it well?
- claims: flag any product fact the concept states or implies (diet labels, ingredients,
  prices, features, numbers) that the research does not support; lower `product_truth` for it
  and say how to fix it in `improve`.
Pick the `winner` (exact title) and list 3-5 concrete `improve` notes for it: sharpen the
tension, make the turn product-caused, add a callback or button, cut a weak beat."""

WEIGHTS = {"insight": 2, "story": 2.5, "product_truth": 2, "hook": 1.5, "specificity": 1,
           "brand_fit": 1, "feasibility": 1.5}


def pick_reviewed(concepts: list[Concept], critique: ConceptCritique,
                  rng: random.Random) -> tuple[Concept, dict[str, float]]:
    """Critic-weighted pick: the best concept usually wins; a close runner-up sometimes."""
    totals = {}
    for r in critique.reviews:
        totals[r.title] = round(sum(r.scores.get(k, 5) * w for k, w in WEIGHTS.items())
                                / sum(WEIGHTS.values()), 2)
    ok = [c for c in concepts if c.title in totals and totals[c.title] >= 0 and
          next(r for r in critique.reviews if r.title == c.title).scores.get("product_truth", 10) >= 6]
    pool = ok or [c for c in concepts if c.title in totals] or concepts
    best = max(totals.get(c.title, 0) for c in pool)
    close = [c for c in pool if totals.get(c.title, 0) >= best - 0.4]
    return rng.choice(close), totals


def validate(p: Production, cfg: dict, product_kind: str = "physical") -> list[str]:
    issues = []
    for s_ in p.shots:
        if not s_.story_purpose.strip():
            issues.append(f"{s_.id} has no story_purpose; every shot must serve a spine beat")
    ui = [s for s in p.shots if s.kind == "ui"]
    footage = [s for s in p.shots if s.kind == "footage"]
    if product_kind == "digital":
        if len(ui) < 2:
            issues.append("digital product: use at least 2 UI shots (kind 'ui') showing the real "
                          "interface, one at the payoff")
        elif not any(s.beat in ("payoff", "brand") for s in ui):
            issues.append("digital product: one UI shot must be at the payoff")
    for s in ui:
        if not s.ui_template or not s.ui_content:
            issues.append(f"{s.id} is a UI shot without ui_template/ui_content")
    for s in p.shots:
        if s.kind == "type" and not (s.type_text or "").strip():
            issues.append(f"{s.id} is a type shot without type_text")
        if s.kind == "footage" and re.search(r"[\"'\u2018\u2019\u201c\u201d][^\"'\u2018\u2019\u201c\u201d]{4,}"
                                             r"[\"'\u2018\u2019\u201c\u201d]", s.action) and re.search(
                r"\b(type|text|words?|sentence|letters?|reads|written|caption|headline|title)\b",
                s.action, re.I):
            issues.append(f"{s.id} asks the video model to show written words; make it a "
                          "kind 'type' shot (kinetic type rendered in code) or remove the words")
    ids = {canon(c.id) for c in p.cast} | {canon(loc.id) for loc in p.locations} | \
          {canon(pr.id) for pr in p.products}
    if not 5 <= len(p.shots) <= 10:
        issues.append(f"use 6-9 shots (got {len(p.shots)})")
    total = p.total_duration_s
    lo, hi = cfg["output"]["min_duration_s"], cfg["output"]["max_duration_s"]
    if not lo <= total <= hi:
        issues.append(f"total duration {total}s must be {lo}-{hi}s")
    for a, b in zip(p.shots, p.shots[1:]):
        if a.shot_size == b.shot_size:
            issues.append(f"{a.id} and {b.id} are both {a.shot_size}; vary shot size every cut")
    for s in p.shots:
        used = {canon(t) for t in TOKEN.findall(s.action)}
        if unknown := used - ids:
            issues.append(f"{s.id} uses unknown refs {sorted(unknown)}")
        if not 1.0 <= s.duration_s <= 3.5:
            issues.append(f"{s.id} duration {s.duration_s}s must be 1.2-3.0s")
        if s.on_screen_text and len(s.on_screen_text.split()) > 6:
            issues.append(f"{s.id} on-screen text over 6 words")
    people = sum(1 for s in footage if re.search(r"\[p\d+\]", s.action))
    if people < len(footage) / 2:
        issues.append(f"people appear in {people}/{len(footage)} live-action shots; need at least half")
    if product_kind != "digital" and not any(
            s.shot_size in ("MACRO", "ECU", "CU") and re.search(r"\[P\d+\]", s.action)
            for s in p.shots):
        issues.append("no product hero shot (MACRO/ECU/CU featuring [P1])")
    pushes = [s.id for s in p.shots if s.camera_move in ("push_in",)]
    if len(pushes) > 2:
        issues.append(f"{len(pushes)} push-ins ({', '.join(pushes)}); at most 2, change size by cutting")
    if any(s.camera_move == "push_in" and s.camera_amplitude == "large" for s in p.shots):
        issues.append("push-ins must be small amplitude")
    if sum(1 for s in p.shots if s.camera_move == "static") < 2:
        issues.append("at least 2 shots must be static (locked off)")
    if sum(1 for s in p.shots if s.on_screen_text) > 3:
        issues.append("on-screen text on more than 3 shots")
    return issues


async def direct(brief: Brief, dossier: BrandDossier, cfg: dict, tracer: Tracer,
                 rng: random.Random, recent: list[str]) -> Production:
    model = cfg["models"]["orchestrator"]
    system = _system(brief, cfg, recent)
    material = json.dumps({"dossier": dossier.model_dump()})[:40000]

    with tracer.step("concepts", agent="orchestrator", phase="concept", model=model,
                     prompt=system[:4000]) as st:
        cs, meta = await chat_json(
            model, system, material + f"\n\nproduct_kind: {dossier.product_kind}.\nDo Step 1 "
            "now: exactly 3 concepts in 3 different formats, each built on a different insight, "
            "each with a full story spine.", ConceptSet, session_id=new_session_id("concepts"))
        st.output(concepts=[c.model_dump() for c in cs.concepts], llm_ms=meta["ms"])

    with tracer.step("critique", agent="orchestrator", phase="concept", model=model) as st:
        try:
            crit, meta = await chat_json(
                model, CRITIC, json.dumps({"brief": brief.model_dump(),
                                           "research": {k: getattr(dossier, k) for k in (
                                               "one_liner", "hero_product", "offering",
                                               "insights", "pain_points", "customer_voice",
                                               "proof_points", "tone_of_voice")},
                                           "concepts": [c.model_dump() for c in cs.concepts]}),
                ConceptCritique, session_id=new_session_id("critique"), max_tokens=4000)
            chosen, totals = pick_reviewed(cs.concepts, crit, rng)
            improve = crit.improve
            st.output(critique=crit.model_dump(), totals=totals, chosen=chosen.title,
                      llm_ms=meta["ms"])
        except Exception as e:  # fall back to self-scores if the critic fails
            chosen, weights = pick_concept(cs.concepts, rng)
            improve = []
            st.output(error=str(e), fallback="self-scores", chosen=chosen.title, weights=weights)

    with tracer.step("production", agent="orchestrator", phase="concept", model=model) as st:
        notes = ("\nCreative director's notes to apply:\n- " + "\n- ".join(improve)) if improve else ""
        ask = (f"{material}\n\nproduct_kind: {dossier.product_kind}{notes}\n"
               f"Chosen concept (Step 2 for this one; every shot serves its spine):\n"
               f"{chosen.model_dump_json(indent=2)}\n\nDo Step 2 now.")
        session = new_session_id("production")
        prod, meta = await chat_json(model, system, ask, Production, session_id=session,
                                     max_tokens=9000)
        issues = validate(prod, cfg, dossier.product_kind)
        st.output(first_issues=issues, llm_ms=meta["ms"], product_kind=dossier.product_kind)
        if issues:
            fix = (f"{ask}\n\nYour previous production:\n{prod.model_dump_json()}\n\n"
                   "It breaks these rules; return the full corrected production JSON:\n- "
                   + "\n- ".join(issues))
            prod, meta = await chat_json(model, system, fix, Production, session_id=session,
                                         max_tokens=12000)
            st.output(remaining_issues=validate(prod, cfg, dossier.product_kind), fix_ms=meta["ms"])
        prod.concept = chosen
        st.output(production=prod.model_dump(), total_duration_s=prod.total_duration_s)
    return prod
