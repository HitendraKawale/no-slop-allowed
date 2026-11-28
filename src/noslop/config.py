"""Load config.yaml and .env from the repo root."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]

REQUIRED_KEYS = {
    "fal": "FAL_KEY",
    "tinyfish": "TINYFISH_API_KEY",
    "llm": "OPENCODE_API_KEY",
}


@lru_cache(maxsize=1)
def load_config(path: Path | None = None) -> dict[str, Any]:
    load_dotenv(ROOT / ".env")
    with open(path or ROOT / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def missing_keys(*services: str) -> list[str]:
    """Names of env vars that are not set for the given services."""
    load_dotenv(ROOT / ".env")
    return [REQUIRED_KEYS[s] for s in services if not os.environ.get(REQUIRED_KEYS[s])]
