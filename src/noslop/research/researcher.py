"""Two-round research: understand the company, everything it sells, and its customers.

Round 1 (broad, parallel, no LLM): homepage + up to 5 internal pages that explain the
business (products / shop / menu / plans / pricing / about / how it works), 4 searches,
brand styles + screenshot.
Plan (LLM): what do we still not know? -> <= 3 follow-up searches + <= 5 pages to read
in full (reviews, press, product pages).
Round 2 (parallel): read those pages in full, run the follow-up searches.
Dossier (LLM): written from both rounds: company, offering, hero product, how it works,
use cases, proof points, customer voice, look, casting, warnings, with sources.

A linear stand-in for the async research agent (SPEC §6.2), tuned to stay ~1.5 min.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from urllib.parse import urljoin

from pydantic import BaseModel, ConfigDict, Field
from tinyfish import AsyncTinyFish

from noslop import prompts
from noslop.llm import chat_json, new_session_id
from noslop.research.sources import fetch_many, pick_internal_links, search
from noslop.schemas import BrandDossier, Brief, ResearchPlan
from noslop.tools.site import collect_site


class _Part(BaseModel):
    model_config = ConfigDict(extra="ignore")


class DossierBusiness(_Part):
    """What the company is and sells."""
    product_kind: str = "physical"
    one_liner: str = ""
    summary: str = ""
    company: dict = {}
    offering: list[dict] = Field(default_factory=list, description="<= 8 items")
    hero_product: dict = {}
    how_it_works: list[str] = []
    use_cases: list[str] = []
    differentiators: list[str] = []
    proof_points: list[str] = Field(default_factory=list, description="<= 6, each with source")
    products: list[dict] = []
    sources: list[str] = []


class DossierBrand(_Part):
    """Who it's for, how it looks and talks, what customers feel."""
    audience: list[str] = []
    tone_of_voice: list[str] = []
    visual_identity: dict = {}
    casting: list[str] = []
    customer_voice: list[str] = Field(default_factory=list, description="<= 6 real quotes")
    pain_points: list[str] = []
    insights: list[str] = Field(default_factory=list, description="3-5 human truths")
    messaging: list[str] = []
    trends: list[dict] = []
    competitors: list[str] = []
    warnings: list[str] = []
from noslop.tracer import Tracer

PLAN_SYSTEM = """You are a brand researcher preparing to brief an ad agency. You have the
first round of material about a company. Decide what is still unknown about:
what the company is (founded, where, mission, size), EVERYTHING it sells (products,
services, plans, menu, prices), which product an ad should feature, how customers use it,
what real customers say about it (their actual words), what frustrates them before they
find it (pain points), proof points (numbers, customers, awards, press), and how it looks
and talks.
Return a ResearchPlan: `known` (one paragraph), `gaps` (what's missing), up to 3 web
`queries` that would fill the biggest gaps (specific, e.g. "<brand> reviews reddit",
"<brand> founder story", "<brand> best seller"), and up to 5 `urls` worth reading in full
(pick from the search results and site links you were given: reviews, press articles,
product/menu/pricing pages; never login, cart or social media pages)."""


async def research(brief: Brief, model: str, run_dir: Path, tracer: Tracer,
                   browser_cfg: dict, plan_model: str | None = None) -> tuple[BrandDossier, dict]:
    """Returns (dossier, site) where site has palette, fonts, screenshot, product images."""
    tf = AsyncTinyFish()
    queries = [f"what is {brief.name}", f"{brief.name} products and prices",
               f"{brief.name} reviews what customers say", f"{brief.name} ad campaign"]

    # ---- round 1: broad ----
    with tracer.step("research_round1", agent="research", phase="research",
                     inputs={"url": brief.url, "queries": queries}) as st:
        async def home_and_pages():
            texts, links = await fetch_many(tf, [brief.url], 9000, links=True)
            home = next(iter(texts.values()), "")
            internal = pick_internal_links(brief.url, next(iter(links.values()), []))
            pages, _ = await fetch_many(tf, internal, 5000)
            return home, pages, next(iter(links.values()), [])

        site, (home, pages, site_links), *results = await asyncio.gather(
            collect_site(brief.url, run_dir / "assets" / "screenshots", browser_cfg),
            home_and_pages(), *(search(tf, q) for q in queries))
        if len(home) < 1500 and site.get("text"):
            home = site["text"][:9000]  # TinyFish thin (JS-heavy sites): use rendered text
        searches = dict(zip(queries, results))
        st.tool_call("tinyfish.fetch", {"url": brief.url},
                     {"chars": len(home), "internal_pages": list(pages)})
        for q, r in searches.items():
            st.tool_call("tinyfish.search", {"query": q},
                         {"n": len(r), "top": [x.get("title") for x in r[:3]]})
        st.tool_call("browser.page_styles+screenshot", {"url": brief.url},
                     {k: site.get(k) for k in ("palette", "fonts", "og_image", "screenshot")})

    round1 = {"brief": brief.model_dump(), "homepage": home, "site_pages": pages,
              "site_links": [urljoin(brief.url, h) for h in site_links][:120],
              "search_results": searches,
              "brand_styles": {k: site.get(k) for k in ("palette", "fonts", "theme_color",
                                                         "description")}}

    # ---- plan the second round ----
    with tracer.step("research_plan", agent="research", phase="research", model=model) as st:
        try:
            plan, meta = await chat_json(plan_model or model, PLAN_SYSTEM,
                                         json.dumps(round1)[:35000], ResearchPlan,
                                         session_id=new_session_id("rplan"), max_tokens=2000)
        except Exception as e:  # never block research on the planner
            plan, meta = ResearchPlan(gaps=[f"planner failed: {e}"]), {"ms": 0}
        st.output(plan=plan.model_dump(), llm_ms=meta.get("ms"))

    # ---- round 2: deep reading ----
    with tracer.step("research_round2", agent="research", phase="research",
                     inputs={"queries": plan.queries[:3], "urls": plan.urls[:5]}) as st:
        follow = plan.queries[:3]
        follow_results = await asyncio.gather(*(search(tf, q, 5) for q in follow))
        # read the planned pages plus the top result of each follow-up search
        to_read = list(plan.urls[:5]) + [r[0]["url"] for r in follow_results
                                         if r and r[0].get("url")]
        to_read = [u for u in dict.fromkeys(to_read)
                   if not any(s in u for s in ("facebook.com", "instagram.com", "tiktok.com",
                                               "x.com/", "twitter.com", "youtube.com"))][:7]
        deep, _ = await fetch_many(tf, to_read, 4500)
        for q, r in zip(follow, follow_results):
            st.tool_call("tinyfish.search", {"query": q},
                         {"n": len(r), "top": [x.get("title") for x in r[:3]]})
        st.tool_call("tinyfish.fetch", {"urls": to_read},
                     {"read": list(deep), "chars": sum(len(v) for v in deep.values())})

    material = {**round1, "research_plan": plan.model_dump(),
                "follow_up_searches": dict(zip(follow, follow_results)),
                "pages_read_in_full": deep,
                "product_images_on_site": site.get("images", [])[:10]}
    material.pop("site_links", None)

    # ---- write the dossier: two halves in parallel (shorter outputs = much faster) ----
    system = prompts.render("research", brand_name=brief.name, brand_url=brief.url,
                            brief_description=brief.description, max_tool_calls=0,
                            research_budget_s=90)
    system += ("\n\n## This run\nCollection is already done (two rounds: the site, searches, "
               "then pages read in full); the material is below. Write from it only. Be "
               "compact: short entries (<= 25 words each), no padding, cite sources inline.")
    business_ask = (
        "Fill ONLY these fields (what the company is and sells):\n"
        "- `product_kind`: `physical` (a thing you hold, wear or consume), `digital` "
        "(software, app, website, AI tool) or `service` (incl. restaurants, charities, banks).\n"
        "- `one_liner`: what the company does, in plain words a stranger understands.\n"
        "- `summary`: 2-3 sentences.\n"
        "- `company`: {founded, based, size, mission, story} (short).\n"
        "- `offering`: what it sells, <= 8 items, each {name, what_it_is, price, who_its_for}.\n"
        "- `hero_product`: {name, why} the one product/service the ad should feature.\n"
        "- `how_it_works` (2-4 steps), `use_cases` (3-5 real moments), `differentiators` (3-5).\n"
        "- `proof_points`: <= 6 (numbers, customers, awards, press) with source.\n"
        "- `products`: the hero product as {name, what_it_is, reference_images: [urls]}.\n"
        "- `sources`: the URLs you used.")
    brand_ask = (
        "Fill ONLY these fields (audience, voice, look, feelings):\n"
        "- `audience` (3-5), `tone_of_voice` (3-6, with real example lines), `messaging` "
        "(real lines from the site, <= 6).\n"
        "- `visual_identity`: {palette: hex list, fonts, style notes}.\n"
        "- `casting`: how the brand shows people (3-5).\n"
        "- `customer_voice`: <= 6 real quotes from reviews, with source.\n"
        "- `pain_points`: 3-5 frustrations the product removes, in the customer's terms.\n"
        "- `insights`: 3-5 human truths about the audience an ad could be built on (a "
        "specific tension people feel, not a feature), grounded in the material.\n"
        "- `trends` (<= 3, {name, why}), `competitors` (<= 4), `warnings` (things to avoid, "
        "incl. name collisions and claims not to make).")
    payload = json.dumps(material)[:70000]
    with tracer.step("research_dossier", agent="research", phase="research", model=model,
                     prompt=system[:4000]) as st:
        (biz, m1), (brand, m2) = await asyncio.gather(
            chat_json(model, system + "\n\n" + business_ask, payload, DossierBusiness,
                      session_id=new_session_id("dossier-biz"), max_tokens=6000),
            chat_json(model, system + "\n\n" + brand_ask, payload, DossierBrand,
                      session_id=new_session_id("dossier-brand"), max_tokens=6000))
        kind = biz.product_kind if biz.product_kind in ("physical", "digital", "service") \
            else "physical"
        dossier = BrandDossier.model_validate({**brand.model_dump(), **biz.model_dump(),
                                               "product_kind": kind})
        dossier.screenshots = [p for p in [site.get("screenshot")] if p]
        st.output(dossier=dossier.model_dump(), llm_ms=max(m1["ms"], m2["ms"]),
                  usage=[*m1["usage"], *m2["usage"]])
    (run_dir / "dossier.json").write_text(dossier.model_dump_json(indent=2), encoding="utf-8")
    return dossier, site
