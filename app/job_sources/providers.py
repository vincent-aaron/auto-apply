"""Concrete job sources. Each one uses a free, documented public API.

Terms summary (checked 2026-11-18, see README "Job sources"):
  * Remotive   - free API; credit Remotive and link to the Remotive URL; listings are
                 delayed 24h; call it at most ~4 times a day.
  * Himalayas  - free API; credit Himalayas with a visible link; every Apply action must
                 use the supplied applicationLink.
  * Jobicy     - free API; credit Jobicy with a direct link; apply buttons must go to the
                 original job URL.
  * Arbeitnow  - free API ("please do not abuse"); link back appreciated. Mostly
                 Europe-based roles, so it is off by default.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Tuple

from app.job_sources.base import (
    JobSource, classify_eligibility, html_to_text, parse_salary_text, to_monthly,
    utc_from_timestamp,
)

_EMPLOYMENT = {"full_time": "Full-time", "part_time": "Part-time", "contract": "Contract",
               "freelance": "Freelance", "internship": "Internship", "other": None}


def _iso(value: Any):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


class RemotiveSource(JobSource):
    id = "remotive"
    name = "Remotive"
    homepage = "https://remotive.com"
    terms_url = "https://remotive.com/api-documentation"
    description = "Remote jobs worldwide. Free feed is small and delayed 24h."
    cache_ttl = 6 * 3600   # Remotive asks for max ~4 calls a day
    min_interval = 5.0

    def request(self, query: str) -> Tuple[str, Dict[str, Any]]:
        # One broad call, filtered locally, keeps us within the 4-calls-a-day guidance.
        return "https://remotive.com/api/remote-jobs", {}

    def parse(self, payload: Any, query: str = "") -> List[Dict[str, Any]]:
        out = []
        for j in (payload or {}).get("jobs", []) or []:
            elig, label = classify_eligibility(j.get("candidate_required_location"))
            smin, smax, cur = parse_salary_text(j.get("salary"))
            tags = [j.get("category") or ""] + list(j.get("tags") or [])
            out.append(self.make_job(
                source_job_id=j.get("id"), title=j.get("title"), company=j.get("company_name"),
                description=html_to_text(j.get("description")), url=j.get("url"),
                location_label=label, eligibility=elig,
                requirements=", ".join(t for t in tags if t),
                salary_min=smin, salary_max=smax, salary_currency=cur,
                employment_type=_EMPLOYMENT.get(str(j.get("job_type") or "").lower()),
                posted_at=_iso(j.get("publication_date")),
            ))
        return out


class HimalayasSource(JobSource):
    id = "himalayas"
    name = "Himalayas"
    homepage = "https://himalayas.app"
    terms_url = "https://himalayas.app/api"
    description = "Large remote-jobs board; searched server-side for roles open to the Philippines."
    cache_ttl = 3600
    min_interval = 2.0
    server_side_query = False  # Himalayas search is fuzzy; apply the local relevance check too

    def cache_key(self, query: str) -> str:
        return (query or "").strip().lower()

    def request(self, query: str) -> Tuple[str, Dict[str, Any]]:
        if (query or "").strip():
            return "https://himalayas.app/jobs/api/search", {"q": query.strip(), "country": "Philippines"}
        return "https://himalayas.app/jobs/api", {"limit": 20}

    def parse(self, payload: Any, query: str = "") -> List[Dict[str, Any]]:
        out = []
        for j in (payload or {}).get("jobs", []) or []:
            countries = [c for c in (j.get("locationRestrictions") or []) if c]
            if not countries:
                elig, label = "worldwide", "Worldwide"
            elif any(c.lower() == "philippines" for c in countries):
                elig = "philippines"
                label = "Philippines" if len(countries) == 1 else f"{len(countries)} countries incl. Philippines"
            else:
                elig, label = classify_eligibility(", ".join(countries[:6]))
                if elig in ("philippines", "worldwide"):  # never upgrade an explicit list
                    elig = "restricted"
            period = j.get("salaryPeriod") or "year"
            smin = to_monthly(j.get("minSalary"), period)
            smax = to_monthly(j.get("maxSalary"), period)
            cats = [str(c).replace("-", " ") for c in (j.get("categories") or [])]
            out.append(self.make_job(
                source_job_id=j.get("guid") or j.get("applicationLink"), title=j.get("title"),
                company=j.get("companyName"), description=html_to_text(j.get("description")),
                # Himalayas terms: every Apply action must use applicationLink
                url=j.get("applicationLink") or j.get("guid"),
                location_label=label, eligibility=elig, requirements=", ".join(cats[:12]),
                salary_min=smin, salary_max=smax,
                salary_currency=(j.get("currency") or None) if (smin or smax) else None,
                employment_type=j.get("employmentType"),
                experience_level=", ".join(j.get("seniority") or []) or None,
                posted_at=utc_from_timestamp(j.get("pubDate")),
            ))
        return out


class JobicySource(JobSource):
    id = "jobicy"
    name = "Jobicy"
    homepage = "https://jobicy.com"
    terms_url = "https://jobi.cy/apidocs"
    description = "Remote jobs filtered to the Philippines, APAC and anywhere."
    cache_ttl = 3600
    min_interval = 5.0

    def cache_key(self, query: str) -> str:
        return "philippines"

    def request(self, query: str) -> Tuple[str, Dict[str, Any]]:
        # geo=philippines returns PH, APAC and "Anywhere" roles; filtered locally by query.
        return "https://jobicy.com/api/v2/remote-jobs", {"count": 100, "geo": "philippines"}

    def parse(self, payload: Any, query: str = "") -> List[Dict[str, Any]]:
        out = []
        for j in (payload or {}).get("jobs", []) or []:
            elig, label = classify_eligibility(j.get("jobGeo"))
            cur = j.get("salaryCurrency") or None
            smin = to_monthly(j.get("annualSalaryMin"), "year")
            smax = to_monthly(j.get("annualSalaryMax"), "year")
            level = j.get("jobLevel")
            out.append(self.make_job(
                source_job_id=j.get("id"), title=html_to_text(j.get("jobTitle")),
                company=j.get("companyName"),
                description=html_to_text(j.get("jobDescription") or j.get("jobExcerpt")),
                url=j.get("url"), location_label=label, eligibility=elig,
                requirements=", ".join(j.get("jobIndustry") or []),
                salary_min=smin, salary_max=smax, salary_currency=cur if (smin or smax) else None,
                employment_type=", ".join(j.get("jobType") or []) or None,
                experience_level=None if (level or "").lower() == "any" else level,
                posted_at=_iso(j.get("pubDate")),
            ))
        return out


class ArbeitnowSource(JobSource):
    id = "arbeitnow"
    name = "Arbeitnow"
    homepage = "https://www.arbeitnow.com"
    terms_url = "https://www.arbeitnow.com/blog/job-board-api"
    description = "Mostly Europe-based roles; few are open to the Philippines. Off by default."
    default_enabled = False
    cache_ttl = 3600
    min_interval = 5.0

    def request(self, query: str) -> Tuple[str, Dict[str, Any]]:
        return "https://www.arbeitnow.com/api/job-board-api", {}

    def parse(self, payload: Any, query: str = "") -> List[Dict[str, Any]]:
        out = []
        for j in (payload or {}).get("data", []) or []:
            loc = (j.get("location") or "").strip()
            remote = bool(j.get("remote"))
            if remote:
                rest = re.sub(r"(?i)\b(remote|home ?office|work from home)\b", "", loc).strip(" -,/|()")
                if not rest:
                    elig, label = "unspecified", "Remote (country not stated)"
                else:
                    elig, label = classify_eligibility(rest)
            else:
                elig, label = classify_eligibility(loc)
                if elig in ("worldwide", "apac", "unspecified"):
                    elig = "restricted"  # an on-site role somewhere other than PH
                label = loc or "On-site (location not stated)"
            out.append(self.make_job(
                source_job_id=j.get("slug"), title=j.get("title"), company=j.get("company_name"),
                description=html_to_text(j.get("description")), url=j.get("url"),
                location_label=label, eligibility=elig, is_remote=remote,
                requirements=", ".join((j.get("tags") or []) + (j.get("job_types") or [])),
                posted_at=utc_from_timestamp(j.get("created_at")),
            ))
        return out
