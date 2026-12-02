"""Applicant-tracking-system (ATS) detection and official posting APIs.

Supported for auto-fill: Greenhouse, Lever, Ashby, Workable.
`detect_ats()` only looks at the URL, so it is cheap and testable offline.
`fetch_posting()` reads job details from the ATS's own public job-board API
(the same APIs companies use to list jobs on their careers pages); it never
scrapes HTML and only calls URLs it builds itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

import httpx

from app.job_sources.base import HTTP_TIMEOUT, USER_AGENT, html_to_text

ATS_NAMES = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "workable": "Workable"}

_GH_HOSTS = {"boards.greenhouse.io", "job-boards.greenhouse.io",
             "boards.eu.greenhouse.io", "job-boards.eu.greenhouse.io"}
_LEVER_HOSTS = {"jobs.lever.co", "jobs.eu.lever.co"}
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


@dataclass
class AtsInfo:
    ats: str                    # greenhouse | lever | ashby | workable
    org: Optional[str]          # board token / company slug (None if embedded on a company site)
    job_id: Optional[str]
    form_url: str               # where the application form lives
    embedded: bool = False      # form is embedded on the company's own careers page

    @property
    def name(self) -> str:
        return ATS_NAMES[self.ats]

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["name"] = self.name
        return d


def detect_ats(url: Optional[str]) -> Optional[AtsInfo]:
    """Recognise Greenhouse, Lever, Ashby and Workable application URLs."""
    if not url or not isinstance(url, str):
        return None
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    host = parsed.netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in parsed.path.split("/") if p]
    query = parse_qs(parsed.query)
    base = f"{parsed.scheme}://{parsed.netloc}"

    # --- Greenhouse ---
    if host in _GH_HOSTS:
        if parts[:2] == ["embed", "job_app"] and query.get("for") and query.get("token"):
            org, jid = query["for"][0], query["token"][0]
            return AtsInfo("greenhouse", org, jid, url.strip())
        if len(parts) >= 3 and parts[1] == "jobs" and parts[2].isdigit():
            return AtsInfo("greenhouse", parts[0], parts[2], f"{base}/{parts[0]}/jobs/{parts[2]}")
        return None
    if query.get("gh_jid") and query["gh_jid"][0].isdigit():
        # Greenhouse form embedded in a company careers page (iframe)
        return AtsInfo("greenhouse", None, query["gh_jid"][0], url.strip(), embedded=True)

    # --- Lever ---
    if host in _LEVER_HOSTS and len(parts) >= 2 and re.fullmatch(_UUID, parts[1]):
        return AtsInfo("lever", parts[0], parts[1], f"{base}/{parts[0]}/{parts[1]}/apply")

    # --- Ashby ---
    if host == "jobs.ashbyhq.com" and len(parts) >= 2 and re.fullmatch(_UUID, parts[1]):
        return AtsInfo("ashby", parts[0], parts[1], f"{base}/{parts[0]}/{parts[1]}/application")
    if query.get("ashby_jid") and re.fullmatch(_UUID, query["ashby_jid"][0]):
        return AtsInfo("ashby", None, query["ashby_jid"][0], url.strip(), embedded=True)

    # --- Workable ---
    if host == "apply.workable.com" and len(parts) >= 3 and parts[1] == "j":
        return AtsInfo("workable", parts[0], parts[2], f"{base}/{parts[0]}/j/{parts[2]}/apply/")

    return None


def _title_case_slug(slug: Optional[str]) -> str:
    return re.sub(r"[-_]+", " ", slug or "").strip().title()


async def fetch_posting(info: AtsInfo, client: Optional[httpx.AsyncClient] = None) -> Optional[Dict[str, Any]]:
    """Job details from the ATS's public posting API, or None if unavailable."""
    if not info or not info.org or not info.job_id:
        return None
    own = client is None
    client = client or httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=True)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    try:
        if info.ats == "greenhouse":
            r = await client.get(f"https://boards-api.greenhouse.io/v1/boards/{info.org}/jobs/{info.job_id}",
                                 headers=headers)
            r.raise_for_status()
            j = r.json()
            company = _title_case_slug(info.org)
            try:
                b = await client.get(f"https://boards-api.greenhouse.io/v1/boards/{info.org}", headers=headers)
                if b.status_code == 200:
                    company = b.json().get("name") or company
            except httpx.HTTPError:
                pass
            loc = (j.get("location") or {}).get("name") or ""
            return {"title": j.get("title"), "company": company, "location": loc,
                    "is_remote": "remote" in loc.lower(),
                    "description": html_to_text(j.get("content"))}
        if info.ats == "lever":
            r = await client.get(f"https://api.lever.co/v0/postings/{info.org}/{info.job_id}", headers=headers)
            r.raise_for_status()
            j = r.json()
            cats = j.get("categories") or {}
            lists = "\n".join(f"{x.get('text', '')}\n{html_to_text(x.get('content'))}" for x in j.get("lists") or [])
            loc = cats.get("location") or ""
            return {"title": j.get("text"), "company": _title_case_slug(info.org), "location": loc,
                    "is_remote": "remote" in f"{loc} {j.get('workplaceType', '')}".lower(),
                    "employment_type": cats.get("commitment"),
                    "description": f"{j.get('descriptionPlain') or ''}\n{lists}".strip()}
        if info.ats == "ashby":
            r = await client.get(f"https://api.ashbyhq.com/posting-api/job-board/{info.org}", headers=headers)
            r.raise_for_status()
            for j in r.json().get("jobs", []):
                if str(j.get("id")) == info.job_id or info.job_id in str(j.get("jobUrl", "")):
                    loc = j.get("location") or ""
                    return {"title": j.get("title"), "company": _title_case_slug(info.org), "location": loc,
                            "is_remote": bool(j.get("isRemote")) or "remote" in loc.lower(),
                            "employment_type": j.get("employmentType"),
                            "description": j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml"))}
            return None
    except (httpx.HTTPError, ValueError):
        return None
    finally:
        if own:
            await client.aclose()
    return None  # Workable: no documented public posting API
