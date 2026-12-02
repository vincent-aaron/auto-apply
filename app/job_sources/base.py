"""Shared plumbing for job sources that use free, public job-board APIs.

Every source:
  * calls a documented public API (no HTML scraping),
  * caches responses in memory and respects the provider's rate guidance,
  * credits the provider and keeps the original listing URL so the user
    always applies through the original post.

`parse()` is a pure function (payload -> list of job dicts) so it can be
tested offline against saved JSON fixtures.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)

# Generic client name only; no personal details are sent to providers.
USER_AGENT = "AutoApply/0.1 (open-source job search assistant)"
HTTP_TIMEOUT = 20.0

# --------------------------------------------------------------------------
# Location eligibility for applicants based in the Philippines
# --------------------------------------------------------------------------
_PH_WORDS = ("philippines", "pilipinas", "manila", "makati", "cebu", "davao",
             "quezon city", "taguig", "pasig", "bgc")
_WORLDWIDE_WORDS = ("worldwide", "anywhere", "global", "globally", "all countries",
                    "international", "remote - world", "fully remote (any")
_APAC_PATTERNS = (r"\bapac\b", r"\basia\b", r"\basia[- ]pacific\b", r"\bsouth[- ]?east asia\b",
                  r"\bsea region\b", r"\b(gmt|utc)\s*\+\s*8\b")

ELIGIBLE = {"philippines", "worldwide", "apac"}


def classify_eligibility(*parts: Optional[str]) -> Tuple[str, str]:
    """Decide whether a remote posting is open to someone in the Philippines.

    Returns (eligibility, label) where eligibility is one of:
      philippines | worldwide | apac   -> open to PH applicants
      restricted                       -> limited to other countries/regions
      unspecified                      -> the posting doesn't say
    """
    text = " | ".join(p.strip() for p in parts if p and str(p).strip())
    low = text.lower()
    if not low:
        return "unspecified", "Location not stated"
    if any(w in low for w in _PH_WORDS):
        return "philippines", "Philippines"
    if any(w in low for w in _WORLDWIDE_WORDS):
        return "worldwide", "Worldwide"
    if any(re.search(p, low) for p in _APAC_PATTERNS):
        return "apac", "APAC"
    return "restricted", re.sub(r"\s+", " ", text)[:80]


# --------------------------------------------------------------------------
# Text / salary helpers
# --------------------------------------------------------------------------
def html_to_text(value: Optional[str], limit: int = 15000) -> str:
    """Convert an HTML job description to readable plain text."""
    if not value:
        return ""
    raw = html.unescape(str(value))
    try:
        from bs4 import BeautifulSoup
        text = BeautifulSoup(raw, "html.parser").get_text("\n")
    except Exception:  # pragma: no cover - bs4 is a hard dependency
        text = re.sub(r"<[^>]+>", " ", raw)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text[:limit]


_PERIOD_TO_MONTH = {"year": 1 / 12, "yearly": 1 / 12, "annual": 1 / 12, "annually": 1 / 12,
                    "month": 1, "monthly": 1, "week": 4.33, "weekly": 4.33,
                    "day": 21.7, "daily": 21.7, "hour": 160, "hourly": 160}


def to_monthly(value: Any, period: Optional[str]) -> Optional[float]:
    """Normalise a salary figure to a monthly amount (same currency)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    factor = _PERIOD_TO_MONTH.get((period or "year").lower().strip(), 1 / 12)
    return round(v * factor)


def parse_salary_text(text: Optional[str]) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """Parse simple free-text salaries such as "$60k - $80k" or "$40/hour".

    Returns monthly (min, max, currency). Anything ambiguous returns Nones.
    """
    if not text:
        return None, None, None
    low = text.lower().replace(",", "")
    currency = "USD" if "$" in low or "usd" in low else ("EUR" if "€" in low or "eur" in low else
                                                         ("GBP" if "£" in low or "gbp" in low else None))
    if not currency:
        return None, None, None
    nums = re.findall(r"(\d+(?:\.\d+)?)\s*(k)?", low)
    values = [float(n) * (1000 if k else 1) for n, k in nums if float(n) > 0]
    if not values:
        return None, None, None
    period = "hour" if re.search(r"/\s*h(ou)?r|per hour|hourly", low) else \
        ("month" if re.search(r"/\s*mo|per month|monthly", low) else "year")
    if period == "year" and max(values) < 1000:
        return None, None, None  # e.g. "$50" without a period: too ambiguous
    lo, hi = min(values), max(values)
    return to_monthly(lo, period), to_monthly(hi, period), currency


# --------------------------------------------------------------------------
# Query relevance (applied locally to broad feeds)
# --------------------------------------------------------------------------
_GENERIC = {"developer", "developers", "engineer", "engineers", "engineering", "software",
            "junior", "senior", "remote", "job", "jobs", "entry", "level", "mid", "full", "time",
            "the", "and", "of", "in", "for", "a", "an", "with", "dev", "role", "position",
            "programmer", "fresh", "graduate", "intern", "internship", "work", "from", "home"}
_ROLE_WORDS = ("developer", "engineer", "programmer", "software", "dev ")


def query_tokens(query: str) -> Tuple[List[str], List[str]]:
    tokens = re.findall(r"[a-z0-9+#.]+", (query or "").lower())
    tokens = [t.strip(".") for t in tokens if t.strip(".")]
    key = [t for t in tokens if t not in _GENERIC and len(t) > 1]
    return tokens, key


def matches_query(job: Dict[str, Any], query: str) -> bool:
    """Loose relevance check: does this posting look like what was searched?"""
    tokens, key = query_tokens(query)
    if not tokens:
        return True
    title = str(job.get("title", "")).lower()
    tags = str(job.get("requirements", "")).lower()
    desc = str(job.get("description", "")).lower()
    if key:
        for t in key:
            pat = r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])"
            if re.search(pat, title) or re.search(pat, tags):
                return True
            if len(t) >= 4 and re.search(pat, desc):
                return True
        return False
    # Only generic words (e.g. "Software Developer"): any developer-type role
    return any(w.strip() in title for w in _ROLE_WORDS)


def stable_hash(source: str, source_job_id: str) -> str:
    return hashlib.md5(f"{source}:{source_job_id}".encode()).hexdigest()


# --------------------------------------------------------------------------
# Cache + base class
# --------------------------------------------------------------------------
_CACHE: Dict[Tuple[str, str], Tuple[float, Any]] = {}
_LAST_CALL: Dict[str, float] = {}


def clear_cache() -> None:
    _CACHE.clear()
    _LAST_CALL.clear()


class SourceError(Exception):
    """A source could not be queried and no cached copy was available."""


@dataclass
class SourceResult:
    source: str
    jobs: List[Dict[str, Any]] = field(default_factory=list)
    fetched: int = 0          # postings returned by the API (before relevance filter)
    cached: bool = False      # served from cache, no network call
    stale: bool = False       # network failed; served an older cached copy
    error: Optional[str] = None


class JobSource:
    """Base class: subclasses define the endpoint and the parser."""

    id: str = ""
    name: str = ""
    homepage: str = ""
    terms_url: str = ""
    description: str = ""
    default_enabled: bool = True
    cache_ttl: int = 3600          # seconds a response is reused
    min_interval: float = 1.0      # seconds between network calls to this provider
    server_side_query: bool = False

    # ---- to implement ----
    def cache_key(self, query: str) -> str:
        return "all"

    def request(self, query: str) -> Tuple[str, Dict[str, Any]]:
        raise NotImplementedError

    def parse(self, payload: Any, query: str = "") -> List[Dict[str, Any]]:
        raise NotImplementedError

    # ---- shared ----
    def info(self) -> Dict[str, Any]:
        return {"id": self.id, "name": self.name, "homepage": self.homepage,
                "terms_url": self.terms_url, "description": self.description,
                "default_enabled": self.default_enabled}

    async def fetch_raw(self, query: str, client: httpx.AsyncClient) -> Any:
        url, params = self.request(query)
        wait = self.min_interval - (time.monotonic() - _LAST_CALL.get(self.id, 0.0))
        if wait > 0:
            await asyncio.sleep(wait)
        _LAST_CALL[self.id] = time.monotonic()
        resp = await client.get(url, params=params, headers={"User-Agent": USER_AGENT,
                                                             "Accept": "application/json"})
        if resp.status_code == 429:
            raise SourceError(f"{self.name} is rate-limiting requests right now (HTTP 429)")
        resp.raise_for_status()
        return resp.json()

    async def search(self, query: str, client: httpx.AsyncClient) -> SourceResult:
        key = (self.id, self.cache_key(query))
        now = time.time()
        hit = _CACHE.get(key)
        result = SourceResult(source=self.id)
        if hit and now - hit[0] < self.cache_ttl:
            payload, result.cached = hit[1], True
        else:
            try:
                payload = await self.fetch_raw(query, client)
                _CACHE[key] = (now, payload)
            except Exception as exc:  # network, HTTP, JSON errors
                msg = str(exc) or exc.__class__.__name__
                if hit:
                    payload, result.stale = hit[1], True
                    result.error = f"{self.name}: {msg}. Showing results cached {int((now - hit[0]) / 60)} min ago."
                else:
                    raise SourceError(f"{self.name}: {msg}") from exc
        jobs = self.parse(payload, query)
        result.fetched = len(jobs)
        if not self.server_side_query:
            jobs = [j for j in jobs if matches_query(j, query)]
        result.jobs = jobs
        return result

    # ---- helper for subclasses ----
    def make_job(self, *, source_job_id: Any, title: str, company: str, description: str,
                 url: str, location_label: str, eligibility: str, requirements: str = "",
                 is_remote: bool = True, salary_min: Optional[float] = None,
                 salary_max: Optional[float] = None, salary_currency: Optional[str] = None,
                 employment_type: Optional[str] = None, experience_level: Optional[str] = None,
                 posted_at: Optional[datetime] = None) -> Dict[str, Any]:
        sid = str(source_job_id)
        return {
            "title": (title or "").strip()[:300] or "Untitled role",
            "company": (company or "").strip()[:200] or "Unknown company",
            "description": description or "",
            "requirements": requirements or "",
            "location": (f"Remote · {location_label}" if is_remote else location_label)[:200],
            "is_remote": bool(is_remote),
            "salary_min": salary_min,
            "salary_max": salary_max,
            "salary_currency": salary_currency or ("USD" if salary_min or salary_max else "PHP"),
            "employment_type": employment_type,
            "experience_level": experience_level,
            "source": self.id,
            "source_job_id": sid,
            "source_url": url,
            "source_hash": stable_hash(self.id, sid),
            "discovered_at": datetime.utcnow(),
            # Not stored as columns; used by the filter during search
            "_eligibility": eligibility,
            "_posted_at": posted_at,
        }


def utc_from_timestamp(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OSError):
        return None
