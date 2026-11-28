"""Re-cut an existing run without regenerating footage.

Loads production, dossier and clips from a run folder, runs layout analysis + the
copy/layout pass, and edits a new cut. Used for iterating on text/edit, and by the
judge loop for composer-only revisions.

    uv run python -m noslop.post.recut outputs/02-nike/<run_id>
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from noslop.brief import load_brief
from noslop.config import load_config
from noslop.creative.copywriter import analyse_shots, write_copy
from noslop.post.editor import edit, plan_windows
from noslop.schemas import BrandDossier, CopyPlan, Production
from noslop.tracer import Tracer


def load_run(run_dir: Path) -> dict:
    trace = json.loads((run_dir / "traces.json").read_text(encoding="utf-8"))
    prod_files = sorted(run_dir.glob("production.v*.json"))
    prod = Production.model_validate_json(prod_files[-1].read_text(encoding="utf-8"))
    dossier = BrandDossier.model_validate_json((run_dir / "dossier.json").read_text(
        encoding="utf-8"))
    assets = run_dir / "assets"
    clips = {}
    for s in prod.shots:
        found = sorted(assets.glob(f"shot_{s.id}-*.mp4"))
        if found:
            clips[s.id] = str(found[-1])
    music = sorted(assets.glob("music-*.mp3")) + sorted(assets.glob("music-*.wav"))
    vo = {s.id: str(sorted(assets.glob(f"vo_{s.id}-*.mp3"))[-1])
          for s in prod.shots if list(assets.glob(f"vo_{s.id}-*.mp3"))}
    return {"brief_path": trace["brief"], "prod": prod, "dossier": dossier, "clips": clips,
            "music": str(music[-1]) if music else None, "vo": vo}


def brand_fonts(dossier: BrandDossier) -> list[str]:
    vi = dossier.visual_identity or {}
    fonts = vi.get("fonts") or vi.get("typography") or []
    if isinstance(fonts, str):
        fonts = [fonts]
    if isinstance(fonts, dict):
        fonts = list(fonts.values())
    return [str(f) for f in fonts][:5]


async def copy_and_edit(brief, dossier: BrandDossier, prod: Production, clips: dict[str, str],
                        run_dir: Path, tracer: Tracer, cut_name: str, music: str | None,
                        vo: dict[str, str] | None, feedback: list[str] | None = None,
                        previous: CopyPlan | None = None) -> tuple[Path, CopyPlan, list]:
    cfg = load_config()
    windows = plan_windows(prod, clips)
    layouts = analyse_shots(prod, windows, clips, run_dir / "layout")
    plan = await write_copy(brief, dossier, prod, layouts, brand_fonts(dossier),
                            cfg["models"]["orchestrator"], tracer, feedback, previous)
    (run_dir / f"copy.{cut_name}.json").write_text(plan.model_dump_json(indent=2),
                                                   encoding="utf-8")
    cut = run_dir / "cuts" / f"{cut_name}.mp4"
    cut.parent.mkdir(exist_ok=True)
    _, placed = await edit(prod, clips, brief.name, cut, run_dir / "work" / cut_name, tracer,
                           music=music, vo=vo, copy=plan, layouts=layouts, windows=windows)
    return cut, plan, placed


async def main(run_dir: Path) -> None:
    run = load_run(run_dir)
    brief = load_brief(run["brief_path"])
    n = len(list((run_dir / "cuts").glob("cut_v*.mp4"))) + 1
    tracer = Tracer(run_dir / f"traces.recut_v{n}.json", run["brief_path"], run_dir.name, 0)
    cut, plan, _ = await copy_and_edit(brief, run["dossier"], run["prod"], run["clips"], run_dir,
                                    tracer, f"cut_v{n}", run["music"], run["vo"])
    tracer.finish(cut)
    print(f"cut: {cut}\narc: {plan.arc}")
    for sp in plan.supers:
        print(f"  {sp.shot_id}: [{sp.kicker or ''}] {sp.headline}  ({sp.zone}, {sp.align}, "
              f"emphasis={sp.emphasis})")
    print(f"  lockup: {plan.tagline} / {plan.cta} ({plan.lockup_zone}), font {plan.font}")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
