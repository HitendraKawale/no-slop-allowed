"""LLM client: every model goes through OpenCode's OpenAI-compatible endpoint."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import time
import uuid
from pathlib import Path
from typing import TypeVar

from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError

from noslop.config import load_config

T = TypeVar("T", bound=BaseModel)


USER_AGENT = "noslop-agent/0.1"


def new_session_id(prefix: str = "noslop") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:16]}"


def client(session_id: str | None = None) -> AsyncOpenAI:
    """OpenCode Go client. Go routes by `x-opencode-session` (one stable ID per
    conversation, for routing and prompt caching) and asks clients to send their
    own user agent rather than a generic SDK name."""
    cfg = load_config()["llm"]
    return AsyncOpenAI(
        base_url=cfg["base_url"], api_key=os.environ[cfg["api_key_env"]],
        timeout=180, max_retries=2,
        default_headers={"User-Agent": USER_AGENT,
                         "x-opencode-session": session_id or new_session_id()})


def image_part(path: str | Path) -> dict:
    """Chat-completions image block from a local file (sent as a data URI)."""
    mime = mimetypes.guess_type(str(path))[0] or "image/png"
    data = base64.b64encode(Path(path).read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


def _extract_json(text: str) -> str:
    text = text.strip()
    if m := re.search(r"```(?:json)?\s*(.*?)```", text, re.S):
        return m.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text


async def chat_json(model: str, system: str, user: list[dict] | str, schema: type[T],
                    max_tokens: int = 8000, retries: int = 1,
                    session_id: str | None = None) -> tuple[T, dict]:
    """Ask for JSON matching `schema`; validate with pydantic; retry once with the error.

    Returns (parsed, meta) where meta has latency, token usage and raw text.
    """
    sys_prompt = (f"{system}\n\n## Output schema\nReturn only one JSON object that "
                  f"validates against this JSON Schema. No prose, no markdown fences.\n"
                  f"{json.dumps(schema.model_json_schema())}")
    messages = [{"role": "system", "content": sys_prompt},
                {"role": "user", "content": user}]
    c = client(session_id)
    meta: dict = {"attempts": 0, "usage": []}
    t0 = time.perf_counter()
    for attempt in range(retries + 1):
        meta["attempts"] = attempt + 1
        resp = await c.chat.completions.create(model=model, messages=messages,
                                               max_tokens=max_tokens)
        text = resp.choices[0].message.content or ""
        meta["raw"] = text
        if resp.usage:
            meta["usage"].append(resp.usage.model_dump())
        try:
            parsed = schema.model_validate_json(_extract_json(text))
            meta["ms"] = int((time.perf_counter() - t0) * 1000)
            return parsed, meta
        except (ValidationError, ValueError) as e:
            if attempt == retries:
                raise
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": f"That JSON was invalid: {e}. "
                                                     "Return only the corrected JSON object."}]
    raise RuntimeError("unreachable")
