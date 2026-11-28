"""System prompts. Each role's prompt is a markdown file in this folder.

`{{attention}}` pulls in the shared short-attention rules (attention.md), so the
director, the copywriter and the judge all apply the same standard.

Used by the pipeline:
  research.md   research/researcher.py   writing the dossier
  creative.md   creative/director.py     concepts + production plan
  copy.md       creative/copywriter.py   supers, tagline, CTA, placement
  judge.md      review/judge.py          scoring each cut
Reserved for the planned async agents (SPEC §5-6; checks use orchestrator.md):
  orchestrator.md, asset_builder.md
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

DIR = Path(__file__).parent
ROLES = ("orchestrator", "creative", "judge", "research", "asset_builder", "copy")
_PLACEHOLDER = re.compile(r"\{\{\s*(\w+)\s*\}\}")


@cache
def _read(name: str) -> str:
    return (DIR / f"{name}.md").read_text(encoding="utf-8")


def render(role: str, **values: object) -> str:
    """Return the system prompt for `role` with every {{placeholder}} filled.

    Raises KeyError naming any placeholder that has no value, so a missing
    variable fails loudly instead of reaching the model as literal braces.
    """
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}; expected one of {ROLES}")
    values = {"attention": _read("attention").strip(), **values}
    text = _read(role)
    missing = sorted({m for m in _PLACEHOLDER.findall(text) if m not in values})
    if missing:
        raise KeyError(f"prompt {role!r} needs values for: {', '.join(missing)}")
    return _PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), text)


def placeholders(role: str) -> set[str]:
    """Names a role's prompt expects (excluding the shared attention block)."""
    return set(_PLACEHOLDER.findall(_read(role))) - {"attention"}
