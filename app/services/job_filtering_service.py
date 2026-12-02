"""Deterministic job filtering service."""

from typing import Dict, Any, Tuple, Optional, List
import logging
import re

from app.job_sources.base import ELIGIBLE

logger = logging.getLogger(__name__)

# Philippine cities/areas accepted in the location field
PH_CITIES = [
    "manila", "makati", "quezon city", "taguig", "pasig", "pasay", "mandaluyong",
    "baguio", "cebu", "davao", "iloilo", "bacolod", "cagayan de oro", "zamboanga",
    "laguna", "cavite", "bulacan", "pampanga", "rizal", "batangas",
    "negros", "bicol", "palawan", "carmona", "dasmarinas", "antipolo",
]

# Title words that mark a role as too senior for a fresh graduate
SENIOR_TITLE_WORDS = ["senior", "sr", "lead", "principal", "staff", "manager", "director",
                      "head of", "vp", "vice president", "chief", "architect"]
SENIOR_LEVEL_WORDS = ("senior", "lead", "manager", "director", "principal", "staff", "executive")
JUNIOR_LEVEL_WORDS = ("entry", "junior", "intern", "graduate", "mid", "associate", "any")

# "3+ years", "at least 3 years", "minimum of 4 years", "3-5 years of experience",
# "5 years of professional experience" -> the first number is the minimum
_YEARS_RE = re.compile(
    r"(\d{1,2})\s*\+\s*(?:years|yrs)"
    r"|at least\s*(\d{1,2})\s*(?:years|yrs)"
    r"|minimum(?:\s+of)?\s*(\d{1,2})\s*(?:years|yrs)"
    r"|(\d{1,2})\s*(?:-|–|to)\s*\d{1,2}\s*(?:years|yrs)"
    r"|(\d{1,2})\s*(?:years|yrs)['’]?\s*(?:of\s*)?(?:professional\s*|relevant\s*|industry\s*|work\s*|hands-on\s*|commercial\s*)?experience",
    re.IGNORECASE,
)


def _word(term: str) -> re.Pattern:
    return re.compile(r"(?<![a-z0-9])" + re.escape(term.lower()) + r"(?![a-z0-9])")


def min_years_required(text: str) -> Optional[int]:
    """Smallest 'N years' requirement found in the text (None if none)."""
    found = []
    for m in _YEARS_RE.finditer(text or ""):
        n = next((g for g in m.groups() if g), None)
        if n is not None and int(n) <= 20:
            found.append(int(n))
    return min(found) if found else None


class JobFilteringService:
    """Applies deterministic filters and returns (is_filtered_out, reason)."""

    def filter_job(
        self,
        job: Dict[str, Any],
        excluded_categories: Optional[List[str]] = None,
        allow_remote: bool = True,
        country: str = "Philippines",
    ) -> Tuple[bool, str]:
        title = str(job.get("title", "") or "").lower()
        # Tags / category / requirements line, NOT the full description: a developer
        # posting that mentions "our sales team" is not a sales job.
        tags = str(job.get("requirements", "") or "").lower()
        description = str(job.get("description", "") or "")
        location = str(job.get("location", "") or "").lower()
        is_remote = bool(job.get("is_remote", False))
        exp_level = str(job.get("experience_level", "") or "").lower()

        # 1. Excluded categories (BPO, Call Center, Sales, Marketing, ...)
        for cat in excluded_categories or []:
            cat = cat.strip()
            if cat and (_word(cat).search(title) or _word(cat).search(tags)):
                return True, f"Excluded category: {cat}"

        # 2. Experience: senior titles/levels and 3+ year requirements
        for kw in SENIOR_TITLE_WORDS:
            if _word(kw).search(title):
                return True, f"Senior/lead role: {job.get('title', '')}"
        if exp_level:
            levels = [lv.strip() for lv in re.split(r"[,/;]", exp_level) if lv.strip()]
            if levels and all(any(w in lv for w in SENIOR_LEVEL_WORDS) for lv in levels) \
                    and not any(any(w in lv for w in JUNIOR_LEVEL_WORDS) for lv in levels):
                return True, f"Experience level too high: {job.get('experience_level')}"
        years = min_years_required(f"{title}\n{tags}\n{description}")
        if years is not None and years >= 3:
            return True, f"Requires {years}+ years of experience"

        # 3. Remote preference
        if is_remote and allow_remote is False:
            return True, "Remote jobs are turned off in your search preferences"

        # 4. Location eligibility. API sources attach an explicit verdict.
        eligibility = job.get("_eligibility")
        if eligibility is not None:
            if eligibility in ELIGIBLE:
                return False, ""
            label = location.split("·", 1)[-1].strip() or "another region"
            if eligibility == "restricted":
                return True, f"Location not eligible for {country or 'Philippines'} applicants: {label}"
            return True, "Remote, but the posting doesn't say it's open to applicants in the Philippines"

        # Manually added / legacy jobs
        if is_remote:
            return False, ""
        if not location:
            return False, ""
        if any(city in location for city in PH_CITIES) or "philippines" in location:
            return False, ""
        last_part = location.split(",")[-1].strip()
        if last_part.lower() in ("ph", "phl", "philippines"):
            return False, ""
        return True, f"Location not eligible for {country or 'Philippines'} applicants: {location}"

    def filter_jobs_batch(
        self,
        jobs: List[Dict[str, Any]],
        excluded_categories: List[str],
        allow_remote: bool = True,
        country: str = "Philippines",
    ) -> Tuple[List[Dict[str, Any]], List[Tuple[Dict[str, Any], str]]]:
        kept: List[Dict[str, Any]] = []
        removed: List[Tuple[Dict[str, Any], str]] = []
        for job in jobs:
            out, reason = self.filter_job(job, excluded_categories=excluded_categories,
                                          allow_remote=allow_remote, country=country)
            if out:
                removed.append((job, reason))
            else:
                kept.append(job)
        return kept, removed


job_filtering_service = JobFilteringService()
