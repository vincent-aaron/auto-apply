"""Scout: finds jobs on the enabled sources using the current preferences, removes
duplicates, scores them and returns the best new matches.

Stateless apart from a small in-memory cache that keeps providers from being called
more often than they ask (each source has a minimum refresh time).
"""

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.pipeline.evaluator import evaluate
from app.sourcing import SOURCES
from app.sourcing.base import http_client

log = logging.getLogger("autoapply.scout")

_cache: Dict[Tuple[str, str], Tuple[float, List[Dict[str, Any]]]] = {}


def clear_cache() -> None:
    _cache.clear()


def split_query(query: Optional[str]) -> List[str]:
    """'software developer or ai automation' -> ['software developer', 'ai automation']."""
    if not query:
        return []
    parts = re.split(r"\s+or\s+|,|/|;|\|", query, flags=re.I)
    return [p.strip() for p in parts if p.strip()][:5]


async def refresh_sources(prefs: Dict[str, Any], query: Optional[str] = None, force: bool = False
                          ) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """Fetch from each enabled source (unless fetched recently). Returns (jobs, per-source status)."""
    queries = split_query(query) or (prefs.get("positions") or ["developer"])[:4]
    country = next((l.get("country") for l in prefs.get("locations", []) if l.get("country")), "")
    status: Dict[str, str] = {}
    jobs: List[Dict[str, Any]] = []
    async with http_client() as client:
        async def run(src, q):
            key = (src.name, f"{q.lower()}|{country.lower()}")
            hit = _cache.get(key)
            if not force and hit and (time.monotonic() - hit[0]) / 3600 < src.min_refresh_hours:
                return src.name, hit[1], "cached"
            try:
                got = await src.fetch(client, q, country)
                _cache[key] = (time.monotonic(), got)
                return src.name, got, None
            except Exception as e:  # a source being down must not stop the others
                return src.name, [], f"error: {type(e).__name__}"

        tasks = [run(SOURCES[s], q) for s in prefs.get("sources", []) if s in SOURCES for q in queries]
        for name, got, note in await asyncio.gather(*tasks):
            if note and note.startswith("error"):
                status.setdefault(name, note)
                continue
            jobs += got
            status[name] = note or "ok"
    unique: Dict[str, Dict[str, Any]] = {}
    for j in jobs:
        if not j.get("url") or not j.get("title"):
            continue
        unique.setdefault(j["fingerprint"], j)        # the same job on another board is kept once
    return list(unique.values()), status


def days_since_posted(job: Dict[str, Any]) -> Optional[float]:
    """Age of the posting in days (None if the source gave no date)."""
    raw = (job.get("posted_at") or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400)


def rank(jobs: Iterable[Dict[str, Any]], prefs: Dict[str, Any], profile: Dict[str, Any],
         seen_urls: Iterable[str] = (), query: Optional[str] = None) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Score every job, drop ones already seen and ones that don't fit, and sort best-first."""
    seen = set(seen_urls)
    alternatives = [a.lower().split() for a in split_query(query)]
    max_age = prefs.get("max_age_days")
    out = []
    for job in jobs:
        if job.get("url") in seen:
            continue
        if max_age:
            age = days_since_posted(job)
            if age is not None and age > float(max_age):
                continue                              # too old (undated postings are kept: many boards omit the date)
        if alternatives:
            text = f"{job['title']} {' '.join(job.get('tags') or [])} {job.get('description', '')[:3000]}".lower()
            if not any(all(w in text for w in alt) for alt in alternatives):
                continue
        ev = evaluate(job, prefs, profile)
        if ev["recommended"]:
            out.append((job, ev))
    out.sort(key=lambda p: p[1]["score"], reverse=True)
    return out
