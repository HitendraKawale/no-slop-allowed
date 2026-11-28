"""The full run: brief -> research -> creative direction -> production -> edit -> judge loop.

    1. research     two-round web research -> BrandDossier          (research/)
    2. direct       3 concepts -> critic -> production plan          (creative/director.py)
    3. produce      reference plates + MiniMax shots + code UI/type,
                    music and voiceover in parallel                  (production/, tools/fal.py)
    4. copy + edit  supers placed on the real frames, grade, overlays,
                    transitions, audio mix -> cut_v1                 (creative/copywriter.py, post/)
    5. judge loop   judge -> revise (re-shoot failed shots only) -> re-cut, <= max_cuts;
                    the best-scoring cut ships as final.mp4          (review/)

Every step is recorded in traces.json as it happens (tracer.py).
"""

from __future__ import annotations

import asyncio
import json
import random
import shutil
import time
from datetime import datetime
from pathlib import Path

from noslop.brief import load_brief
from noslop.config import load_config
from noslop.creative.director import direct
from noslop.post.recut import copy_and_edit
from noslop.production.producer import produce
from noslop.research import research
from noslop.review.judge import judge_cut
from noslop.review.revise import apply_edits, plan_revision, reshoot
from noslop.tools.fal import FalTools
from noslop.tracer import Tracer


def _history(slug_dir: Path) -> list[str]:
    f = slug_dir / "history.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def _site_images(site: dict) -> list[str]:
    urls = [i["src"] for i in site.get("images", []) if str(i.get("src", "")).startswith("http")]
    og = site.get("og_image")
    return ([og] if og and og.startswith("http") else []) + urls


async def run(brief_path: str, seed: int | None = None, out_root: str = "outputs") -> Path:
    cfg = load_config()
    seed = seed if seed is not None else random.randrange(1_000_000)
    rng = random.Random(seed)
    brief = load_brief(brief_path)
    slug_dir = Path(out_root) / brief.slug
    run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{seed}"
    run_dir = slug_dir / run_id
    (run_dir / "assets").mkdir(parents=True, exist_ok=True)
    tracer = Tracer(run_dir / "traces.json", brief_path, run_id, seed,
                    models={**cfg["models"], **{k: v for k, v in cfg["fal"].items()
                                                if isinstance(v, str)}})
    t0 = time.perf_counter()
    with tracer.step("parse_brief", agent="orchestrator", phase="parse") as st:
        st.output(brief=brief.model_dump())

    # 1. research (site text, brand styles, screenshots, searches -> dossier)
    dossier, site = await research(brief, cfg["models"]["research"], run_dir, tracer,
                                   cfg["browser"], cfg["models"].get("research_planner"))

    # 2. creative direction (3 concepts -> pick -> treatment + shot list)
    recent = _history(slug_dir)[-3:]
    prod = await direct(brief, dossier, cfg, tracer, rng, recent)
    (run_dir / "production.v1.json").write_text(prod.model_dump_json(indent=2), encoding="utf-8")

    # 3. production: plates + shots, with music and voiceover in parallel
    fal = FalTools(cfg["fal"], run_dir / "assets")

    async def music_job():
        with tracer.step("music", agent="asset_builder", phase="build",
                         model=cfg["fal"]["music"]) as st:
            try:
                return (await fal.music(prod.music_prompt, prod.total_duration_s + 1.5,
                                        step=st)).path
            except Exception as e:
                st.output(fallback=f"no music: {e}")
                return None

    async def vo_job():
        lines = {s.id: s.vo_line for s in prod.shots if s.vo_line}
        if not (prod.voice and lines):
            return {}
        with tracer.step("voiceover", agent="asset_builder", phase="build",
                         model=cfg["fal"]["tts"]) as st:
            out = {}
            for sid, a in zip(lines, await asyncio.gather(
                    *(fal.speech(t, name=f"vo_{sid}", step=st) for sid, t in lines.items()),
                    return_exceptions=True)):
                if not isinstance(a, BaseException):
                    out[sid] = a.path
            return out

    (plates, clips), music, vo = await asyncio.gather(
        produce(prod, fal, tracer, seed, _site_images(site), site.get("screenshot")), music_job(), vo_job())

    # 4. copy + layout pass on the real frames, then edit (grade, supers, transitions, audio)
    clip_paths = {k: v.path for k, v in clips.items()}
    cut, copy_plan, placed = await copy_and_edit(brief, dossier, prod, clip_paths, run_dir,
                                                 tracer, "cut_v1", music, vo)

    # 5. judge loop: judge -> revise (re-shoot only failed shots, re-copy, re-edit) -> judge
    jcfg = cfg["judge"]
    model = cfg["models"]["orchestrator"]
    cuts: list[dict] = []
    previous = None
    for i in range(1, jcfg["max_cuts"] + 1):
        cut_id = f"cut_v{i}"
        try:
            j, _ = await judge_cut(cut, cut_id, brief.name, prod, copy_plan, placed, model, cfg,
                                   tracer, run_dir, previous, dossier.one_liner)
            score = j.weighted()
        except Exception as e:  # a broken judge never blocks shipping
            j, score = None, -1.0
            tracer.set(judge_error=str(e))
        cuts.append({"cut_id": cut_id, "path": str(cut), "weighted": score,
                     "verdict": j.verdict if j else None,
                     "hard_fails": j.hard_fails if j else [],
                     "production_version": prod.version})
        tracer.set(iterations=cuts)
        elapsed = time.perf_counter() - t0
        gain = score - cuts[-2]["weighted"] if len(cuts) > 1 else 99
        if (j is None or (j.verdict == "ship" and score >= jcfg["ship_threshold"]
                          and not j.hard_fails)
                or i == jcfg["max_cuts"] or gain < jcfg["min_gain"]
                or elapsed > cfg["budgets"]["no_new_iteration_after_s"]):
            break
        rev = await plan_revision(prod, j, model, tracer, cut_id)
        prod, regen = apply_edits(prod, rev)
        (run_dir / f"production.v{prod.version}.json").write_text(
            prod.model_dump_json(indent=2), encoding="utf-8")
        reshoot_job = reshoot(prod, regen, plates, fal, tracer, seed, cut_id,
                              site.get("screenshot")) if regen else None

        async def new_music():
            if not rev.music_prompt:
                return music
            with tracer.step(f"music_{cut_id}", agent="asset_builder", phase="revise") as st:
                try:
                    return (await fal.music(prod.music_prompt, prod.total_duration_s + 1.5,
                                            name=f"music_v{prod.version}", step=st)).path
                except Exception as e:
                    st.output(fallback=f"kept previous music: {e}")
                    return music

        if reshoot_job:
            new_clips, music = await asyncio.gather(reshoot_job, new_music())
        else:
            new_clips, music = {}, await new_music()
        clip_paths.update({k: v.path for k, v in new_clips.items()})
        clip_paths = {k: v for k, v in clip_paths.items() if any(s.id == k for s in prod.shots)}
        previous = j
        cut, copy_plan, placed = await copy_and_edit(
            brief, dossier, prod, clip_paths, run_dir, tracer, f"cut_v{i + 1}", music, vo,
            feedback=rev.copy_feedback or None, previous=copy_plan)

    best = max(cuts, key=lambda c: c["weighted"])
    final = run_dir / "final.mp4"
    shutil.copyfile(best["path"], final)
    tracer.finish(final, chosen_concept=prod.concept.model_dump() if prod.concept else None,
                  copy_plan=copy_plan.model_dump(), iterations=cuts,
                  final_choice={"cut_id": best["cut_id"], "weighted": best["weighted"],
                                "reason": "highest judged score (best cut ships, not latest)"},
                  total_s=round(time.perf_counter() - t0, 1))
    for name in ("final.mp4", "traces.json"):
        shutil.copyfile(run_dir / name, slug_dir / name)
    hist = _history(slug_dir) + [prod.concept.format if prod.concept else "unknown"]
    (slug_dir / "history.json").write_text(json.dumps(hist), encoding="utf-8")
    return final
