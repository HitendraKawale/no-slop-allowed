"""Parse a markdown brief into a Brief.

Expected shape (briefs/*.md):

    # <Brand / product name>

    URL: <website>

    <one-paragraph description>

Hidden briefs may vary, so this is forgiving: the name falls back to the file
name and the URL to the first http(s) link anywhere in the text.
"""

from __future__ import annotations

import re
from pathlib import Path

from noslop.schemas import Brief


def load_brief(path: str | Path) -> Brief:
    path = Path(path)
    text = path.read_text(encoding="utf-8")

    m = re.search(r"^#\s+(.+?)\s*$", text, re.M)
    name = m.group(1) if m else path.stem.replace("-", " ").title()

    m = (re.search(r"^\s*(?:URL|Website|Site|Link)\s*:\s*(\S+)", text, re.M | re.I)
         or re.search(r"https?://\S+", text))
    url = (m.group(1) if m and m.groups() else m.group(0) if m else "").rstrip(").,>")

    body = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or re.match(r"(?i)^(url|website|site|link)\s*:", s):
            continue
        body.append(s)
    description = " ".join(body)

    if not url:
        raise ValueError(f"{path}: no URL found in brief")
    return Brief(slug=path.stem, name=name, url=url, description=description)
