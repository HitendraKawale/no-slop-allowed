"""Data schemas shared by all agents (SPEC §8)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Brief(_Model):
    slug: str
    name: str
    url: str
    description: str


class BrandDossier(_Model):
    summary: str
    product_kind: Literal["physical", "digital", "service"] = "physical"
    one_liner: str = Field(default="", description="what the company/product does, in plain words")
    company: dict = Field(default_factory=dict,
                          description="what the company is: founded, based, size, mission, story")
    offering: list[dict] = Field(default_factory=list,
                                 description="everything it sells: name, what it is, price if found")
    hero_product: dict = Field(default_factory=dict,
                               description="the one product/service the ad should feature + why")
    proof_points: list[str] = []      # numbers, customers, awards, press, with sources
    customer_voice: list[str] = []    # real customer quotes/phrases from reviews, with sources
    pain_points: list[str] = []       # the problems/frustrations the product removes, with sources
    insights: list[str] = []          # human truths about the audience an ad can be built on
    how_it_works: list[str] = []      # 2-4 concrete steps
    use_cases: list[str] = []         # real-life moments where it's used
    differentiators: list[str] = []   # what makes it different from alternatives
    audience: list[str] = []
    tone_of_voice: list[str] = []
    visual_identity: dict = {}      # palette (hex), typography, photo/art style
    casting: list[str] = []         # how the brand shows people
    products: list[dict] = []       # name, what it is, key features, image refs
    messaging: list[str] = []
    trends: list[dict] = []         # trend, why it fits, source url
    competitors: list[str] = []
    warnings: list[str] = []
    screenshots: list[str] = []
    sources: list[str] = []


class ResearchPlan(_Model):
    """Round-2 plan: what research still doesn't know and how to find out."""
    known: str = ""
    gaps: list[str] = []
    queries: list[str] = Field(default_factory=list, description="<= 3 follow-up web searches")
    urls: list[str] = Field(default_factory=list, description="<= 5 pages to read in full")


class StorySpine(_Model):
    character: str = Field(description="who, specifically (fictional adult)")
    want: str = Field(description="what they want in this moment")
    tension: str = Field(description="what's in the way, shown physically in the first 3 s")
    turn: str = Field(description="how the product enters and causes the change")
    payoff: str = Field(description="the emotional release, shown on a face")
    final_image: str = Field(description="the last image; lands the message, loops to the open")
    message: str = Field(description="the one thing a viewer should take away, one line")


class Concept(_Model):
    title: str
    format: str
    insight: str = Field(default="", description="the human truth it's built on (from research)")
    logline: str
    hook: str
    people: str
    spine: StorySpine | None = None
    why_it_fits: str
    scores: dict[str, int] = {}


class ConceptReview(_Model):
    title: str
    scores: dict[str, float] = Field(description="insight, story, product_truth, hook, "
                                                 "specificity, brand_fit, feasibility (1-10)")
    notes: str


class ConceptCritique(_Model):
    reviews: list[ConceptReview]
    winner: str
    improve: list[str] = Field(default_factory=list,
                               description="concrete changes that would make the winner better")


class CastMember(_Model):
    id: str
    description: str
    portrait: str | None = None


# ---------- production (director-level, v2) ----------

def canon(token: str) -> str:
    """Canonical ref token: lowercase p = person, capital P = product, L = location."""
    t = token.strip().strip("[]")
    if not t:
        return t
    head = {"p": "p", "P": "P", "l": "L", "L": "L"}.get(t[0], t[0])
    return head + t[1:]


class ConceptSet(_Model):
    concepts: list[Concept]


class Treatment(_Model):
    story: str
    visual_style: str
    lighting: str
    color_grade: str
    lens_language: str
    production_design: str
    music: str
    sound_design: str
    edit_rhythm: str


class Location(_Model):
    id: str
    description: str
    plate: str | None = None        # generated reference image (path)


class Product(_Model):
    id: str
    description: str
    plate: str | None = None


class FilmShot(_Model):
    id: str
    beat: Literal["hook", "build", "payoff", "brand"]
    duration_s: float = Field(description="length in the edit, 1.2-3.0 s")
    shot_size: Literal["EWS", "WS", "MS", "MCU", "CU", "ECU", "MACRO"]
    angle: Literal["eye", "low", "high", "overhead", "dutch", "pov"] = "eye"
    lens: str = "35mm"
    # MiniMax H3 camera vocabulary (official prompt guide): one move per shot,
    # with explicit amplitude and speed. Push-in/zoom are rationed by the validator.
    camera_move: Literal["static", "push_in", "pull_out", "truck_left", "truck_right",
                         "pan_left", "pan_right", "tilt_up", "tilt_down", "arc_left",
                         "arc_right", "crane_up", "crane_down", "follow", "handheld"] = "static"
    camera_amplitude: Literal["small", "medium", "large"] = "small"
    camera_speed: Literal["slow", "normal", "fast"] = "slow"
    lighting: str
    action: str = Field(description="present tense; cast/location/product as [p1] [L1] [P1]")
    refs: list[str] = []
    on_screen_text: str | None = None
    vo_line: str | None = None
    transition_in: Literal["cut", "match", "whip", "fade"] = "cut"
    story_purpose: str = Field(default="", description="which spine beat this shot serves and how")
    # "ui" shots are rendered in code (the real product interface in a phone frame),
    # not generated: AI video can't draw legible interfaces.
    kind: Literal["footage", "ui", "type"] = "footage"
    type_text: str | None = Field(default=None, description="for kind=type: <= 8 words")
    ui_template: Literal["before_after", "notes_to_summary", "chat_answer", "screen_scroll",
                         "stat_dashboard", "notification"] | None = None
    ui_content: dict = Field(default_factory=dict, description="strings for the UI template")


class FilmStyle(_Model):
    font: str = "Anton"
    bg: str = "#111111"
    fg: str = "#FFFFFF"
    accent: str = "#FF5A00"


class EndCard(_Model):
    tagline: str
    cta: str | None = None


class Super(_Model):
    shot_id: str
    headline: str = Field(description="<= 6 words, adds meaning the picture can't show")
    kicker: str | None = Field(default=None, description="<= 3 words, optional label")
    emphasis: str | None = Field(default=None, description="one word from the headline")
    zone: Literal["top", "upper", "middle", "lower"] = "lower"
    align: Literal["left", "center"] = "left"


class CopyPlan(_Model):
    arc: str
    supers: list[Super]
    tagline: str
    cta: str | None = None
    lockup_zone: Literal["upper", "lower"] = "lower"
    font: str = "Anton"


class ShotRevision(_Model):
    shot_id: str
    duration_s: float | None = None
    regenerate: bool = False
    new: FilmShot | None = Field(default=None, description="full rewritten shot if regenerate")


class RevisionPlan(_Model):
    notes: str = ""
    shots: list[ShotRevision] = []
    order: list[str] | None = None
    remove: list[str] = []
    copy_feedback: list[str] = []
    music_prompt: str | None = None


class Production(_Model):
    version: int = 1
    concept: Concept | None = None
    treatment: Treatment
    cast: list[CastMember]
    locations: list[Location]
    products: list[Product]
    shots: list[FilmShot]
    music_prompt: str
    voice: str | None = None
    style: FilmStyle = FilmStyle()
    end_card: EndCard

    @property
    def total_duration_s(self) -> float:
        return round(sum(s.duration_s for s in self.shots), 2)


# ---------- judge ----------

RUBRIC_WEIGHTS = {
    "hook": 0.25, "retention": 0.15, "brand_fit": 0.15, "visual_quality": 0.15,
    "clarity": 0.10, "sound_off": 0.10, "originality": 0.10,
}
HARD_FAIL_CAP = 5.0


class Scores(_Model):
    hook: float = Field(description="0-10")
    retention: float = Field(description="0-10")
    brand_fit: float = Field(description="0-10")
    visual_quality: float = Field(description="0-10")
    clarity: float = Field(description="0-10")
    sound_off: float = Field(description="0-10")
    originality: float = Field(description="0-10")


class Evidence(_Model):
    criterion: str
    shot_id: str | None = None
    t: str | None = Field(default=None, description="timestamp, e.g. '0.0-1.5s'")
    note: str


class Action(_Model):
    action: Literal["retime", "reorder", "trim", "change_text", "change_transition",
                    "remove_shot", "swap_music", "rewrite_vo", "regenerate_shot",
                    "add_shot", "research"]
    shot_id: str | None = None
    detail: str


class Judgement(_Model):
    cut_id: str
    scores: Scores
    hard_fails: list[str] = []
    evidence: list[Evidence] = []
    verdict: Literal["ship", "revise"]
    actions: list[Action] = []

    def weighted(self) -> float:
        """Recomputed in code; the model's own arithmetic is not trusted."""
        s = self.scores.model_dump()
        w = sum(s[k] * v for k, v in RUBRIC_WEIGHTS.items())
        return round(min(w, HARD_FAIL_CAP) if self.hard_fails else w, 2)
