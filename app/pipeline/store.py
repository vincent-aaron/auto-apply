"""Bridge between the database (user profile, settings, résumé) and the dictionaries the
pipeline and the apply engine work with. Nothing here talks to the network.
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.resume import Resume
from app.models.settings import Settings
from app.models.user import UserProfile
from app.pipeline import preferences

DEFAULT_INTERVAL_HOURS = 6
# Details no application can go out without (shown to the user when missing)
REQUIRED = {"first_name": "your name", "email": "email", "phone": "phone number", "resume_path": "an uploaded résumé",
            "expected_salary_monthly": "a minimum monthly salary (Settings)", "notice_period": "when you can start (Settings, notice period)"}


def primary_user(db: Session, user_id: Optional[str] = None) -> Optional[UserProfile]:
    """The person this installation applies for: the one asked for, else the oldest profile."""
    q = db.query(UserProfile)
    if user_id:
        return q.filter(UserProfile.id == user_id).first()
    return q.order_by(UserProfile.created_at.asc()).first()


def get_settings(db: Session, user: UserProfile) -> Settings:
    """The user's settings row, created with defaults if it does not exist yet."""
    row = db.query(Settings).filter(Settings.user_id == user.id).first()
    if row is None:
        row = Settings(user_id=user.id)
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def latest_resume(db: Session, user_id: str) -> Optional[Resume]:
    return (db.query(Resume).filter(Resume.user_id == user_id)
            .order_by(Resume.updated_at.desc()).first())


def _loads(value: Optional[str], default: Any) -> Any:
    try:
        out = json.loads(value) if value else default
    except (TypeError, ValueError):
        return default
    return out if out is not None else default


def _lines(value: Optional[str]) -> List[str]:
    out = _loads(value, [])
    if isinstance(out, dict):
        out = list(out.values())
    return [str(x).strip() for x in out if str(x).strip()] if isinstance(out, list) else []


def csv_list(text: Optional[str]) -> List[str]:
    return [p.strip() for p in (text or "").split(",") if p.strip()]


def effective_mode(settings: Settings) -> str:
    return "auto" if (settings.apply_mode or "approve") == "auto" else "approve"


def sources_for(settings: Settings) -> List[str]:
    """Enabled job sources plus company job lists (Greenhouse/Lever/Ashby/Workable), whose forms the engine can fill."""
    chosen = csv_list(settings.enabled_sources) or ["remotive", "himalayas", "jobicy"]
    return list(dict.fromkeys(chosen + ["companyforms"]))


def build_prefs(settings: Settings) -> Dict[str, Any]:
    """The pipeline's preference dictionary, from the saved settings (defaults fill the rest)."""
    countries = csv_list(settings.target_countries) or ["Philippines"]
    patch: Dict[str, Any] = {
        "positions": csv_list(settings.search_keywords) or preferences.DEFAULT_PREFERENCES["positions"],
        "locations": [{"country": c, "region": "", "province": "", "city": ""} for c in countries],
        "work_setup": ["Remote", "Hybrid", "On-site"] if settings.allow_remote else ["Hybrid", "On-site"],
        "sources": sources_for(settings),
        "include_cover_letter": True,
        "exclude": {"positions": csv_list(settings.excluded_job_categories)},
    }
    if settings.minimum_salary:
        patch["salary"] = {"min": settings.minimum_salary, "currency": settings.salary_currency or "PHP", "period": "monthly"}
    return preferences.merge(preferences.defaults(), patch)


def build_candidate(user: UserProfile, resume: Optional[Resume]) -> Dict[str, Any]:
    """Facts about the candidate for scoring and drafting: only what the profile and résumé say."""
    skills = _lines(resume.skills) if resume else []
    experience = _lines(resume.experience) if resume else []
    education = _lines(resume.education) if resume else []
    return {
        "name": user.name, "email": user.email, "phone": user.phone or "", "location": user.location or "",
        "skills": skills, "summary": " ".join(experience)[:800],
        "education": [{"degree": line, "school": "", "year": "", "honors": ""} for line in education[:3]],
        "experience": [], "certifications": _lines(resume.certifications) if resume else [],
        "languages": _lines(resume.languages) if resume else [],
        "resume_text": (resume.raw_text or "")[:20000] if resume else "",
    }


def build_engine_profile(user: UserProfile, settings: Settings, resume: Optional[Resume],
                         *, max_per_run: Optional[int] = None) -> Dict[str, Any]:
    """profile.json for one engine run: contact details, search spec, limits and opt-in switches."""
    names = (user.name or "").split()
    places = preferences.address_parts(user.location or "")
    prefs = build_prefs(settings)
    cand = build_candidate(user, resume)
    resume_file = resume.file_path if resume and resume.file_path and Path(resume.file_path).is_file() else None
    per_run = min(int(max_per_run or settings.max_per_run or 5), int(settings.max_per_day or 15))
    return {
        "first_name": " ".join(names[:-1]) or "".join(names), "last_name": names[-1] if len(names) > 1 else "",
        "email": user.email, "phone": user.phone or "",
        "city": places[0] if places else "", "province": places[1] if len(places) > 2 else "",
        "country": places[-1] if len(places) > 1 else (csv_list(settings.target_countries) or ["Philippines"])[0],
        "resume_path": resume_file,
        "education": "; ".join(e["degree"] for e in cand["education"]),
        "years_experience": 0 if user.is_fresh_graduate else None,
        "expected_salary_monthly": settings.minimum_salary or None,
        "notice_period": (settings.notice_period or "").strip() or None,
        "summary": cand["summary"], "skills": cand["skills"], "experience": [],
        "certifications": cand["certifications"],
        "search": spec_from_prefs(prefs, bool(settings.allow_job_sites)),
        "cover_letter": {"enabled": True},
        "limits": {"max_per_run": per_run, "max_per_day": int(settings.max_per_day or 15), "delay_seconds": [25, 60],
                   "tabs": 2, "tabs_per_site": 2, "tabs_per_account_board": 1, "max_per_company": 2},
        "allow_job_sites": bool(settings.allow_job_sites),
    }


def spec_from_prefs(prefs: Dict[str, Any], allow_job_sites: bool) -> Dict[str, Any]:
    """Preferences -> the job spec the engine filters by (see app/engine/filters.py)."""
    ex = prefs.get("exclude") or {}
    setups = prefs.get("work_setup") or []
    salary = prefs.get("salary") or {}
    locs = prefs.get("locations") or []
    place = next((l.get("city") or l.get("province") for l in locs if l.get("city") or l.get("province")), "")
    return {
        "keywords": prefs.get("positions") or [],
        "similar_titles": not prefs.get("only_listed_positions"),
        "home_country": next((l.get("country") for l in locs if l.get("country")), "Philippines"),
        "location": "" if "Remote" in setups else place,
        "sites": ["jobstreet", "indeed", "glassdoor"] if allow_job_sites else [],
        "levels": list(prefs.get("job_levels") or []) + list(prefs.get("custom_levels") or []),
        "work_setup": setups,
        "places": [p for l in locs for p in (l.get("city"), l.get("province")) if p],
        "job_types": prefs.get("employment_types") or [],
        "max_years_required": prefs.get("reject_mandatory_experience_over"),
        "min_salary_monthly": salary.get("min") if salary.get("currency") == "PHP" and salary.get("period") == "monthly" else None,
        "exclude_titles": ex.get("positions") or [],
        "exclude_companies": ex.get("companies") or [],
        "exclude_keywords": ex.get("keywords") or [],
        "exclude_locations": ex.get("locations") or [],
        "avoid_onsite": ex.get("onsite_locations") or [],
    }


def blockers(profile: Dict[str, Any]) -> List[str]:
    """Details an application cannot go out without."""
    return [label for key, label in REQUIRED.items() if profile.get(key) in (None, "")]
