"""Thin AI helpers for the pipeline: one free-model call plus tolerant JSON extraction.

The provider chain (multiple free tiers, rate-limit cooldowns) lives in app/engine/llm.py.
"""

import json
import re
from typing import Any, Dict, Optional

from app.engine import llm


async def complete(prompt: str, temperature: float = 0.3, max_tokens: int = 900) -> Optional[str]:
    return await llm.complete(prompt, temperature=temperature, max_tokens=max_tokens)


def last_error() -> Optional[str]:
    return llm.last_error


def extract_json(text: Optional[str]) -> Dict[str, Any]:
    if not text:
        return {}
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        v = json.loads(t)
        return v if isinstance(v, dict) else {}
    except ValueError:
        pass
    start, depth = t.find("{"), 0
    if start < 0:
        return {}
    for i in range(start, len(t)):
        depth += {"{": 1, "}": -1}.get(t[i], 0)
        if depth == 0:
            try:
                v = json.loads(t[start:i + 1])
                return v if isinstance(v, dict) else {}
            except ValueError:
                return {}
    return {}
