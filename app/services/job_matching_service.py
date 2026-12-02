"""Deterministic job matching (no AI): explains every point it awards.

Weights (unchanged, total 100): title 20, skills 30, experience 15,
location 15, salary 10, fresh-graduate fit 10.

What changed vs. the first version and why:
  * Skills were worth 1.5 points per matching skill (cap 30), so a posting that
    lists 5 skills could never give more than 7.5/30 even with a perfect match.
    Points are now based on coverage: matched / required (counting at most
    6 required skills, and at least 3 so a single-skill posting isn't an auto-win).
  * Skill detection used plain substrings, so "Java" matched inside "JavaScript"
    and "Go"/"REST" matched ordinary words. It now uses word-boundary patterns
    and aliases (ReactJS -> React, Postgres -> PostgreSQL, ...).
  * Experience fell back to 5/15 whenever the source had no level field; it is
    now inferred from the title and "N years" requirements.
  * Location gave 10-15 points to any job. API postings now carry an explicit
    "Remote · Worldwide / Philippines / APAC / <region>" label that is scored.
  * Salary compared foreign currencies against PHP directly; amounts are now
    converted with approximate rates before comparing.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# canonical skill -> regex alternatives (matched case-insensitively, word-bounded)
SKILL_PATTERNS: Dict[str, List[str]] = {
    "Python": [r"python"],
    "JavaScript": [r"javascript", r"js", r"es6"],
    "TypeScript": [r"typescript", r"ts"],
    "Java": [r"java(?!\s*script)"],
    "Kotlin": [r"kotlin"],
    "Swift": [r"swift"],
    "C#": [r"c#", r"c\s*sharp"],
    ".NET": [r"\.net", r"dotnet", r"asp\.net"],
    "C++": [r"c\+\+", r"cpp"],
    "Go": [r"golang", r"go(?=\s*(?:developer|engineer|lang|programming|services?))"],
    "Rust": [r"rust"],
    "Ruby": [r"ruby"],
    "Rails": [r"rails", r"ruby on rails", r"ror"],
    "PHP": [r"php"],
    "Laravel": [r"laravel"],
    "React": [r"react(?:\.?js)?(?!\s*native)"],
    "React Native": [r"react\s*native"],
    "Next.js": [r"next\.?js"],
    "Vue": [r"vue(?:\.?js)?"],
    "Angular": [r"angular(?:js)?"],
    "Node.js": [r"node(?:\.?js)?"],
    "Express": [r"express\.?js"],
    "Django": [r"django"],
    "Flask": [r"flask"],
    "FastAPI": [r"fastapi"],
    "Spring": [r"spring\s*boot", r"spring\s*framework", r"spring\s*mvc"],
    "HTML": [r"html5?"],
    "CSS": [r"css3?", r"tailwind(?:\s*css)?", r"sass", r"scss"],
    "SQL": [r"sql"],
    "PostgreSQL": [r"postgres(?:ql)?"],
    "MySQL": [r"mysql"],
    "MongoDB": [r"mongo(?:db)?"],
    "Redis": [r"redis"],
    "GraphQL": [r"graphql"],
    "REST API": [r"rest(?:ful)?\s*apis?", r"restful"],
    "Git": [r"git", r"github", r"gitlab"],
    "Docker": [r"docker", r"containers?"],
    "Kubernetes": [r"kubernetes", r"k8s"],
    "AWS": [r"aws", r"amazon web services"],
    "Azure": [r"azure"],
    "GCP": [r"gcp", r"google cloud"],
    "Linux": [r"linux", r"unix"],
    "CI/CD": [r"ci\s*/\s*cd", r"github actions", r"jenkins"],
    "Testing": [r"unit tests?", r"pytest", r"jest", r"cypress", r"playwright", r"selenium", r"tdd"],
    "Pandas": [r"pandas"],
    "Machine Learning": [r"machine learning", r"ml", r"pytorch", r"tensorflow", r"scikit-learn"],
    "Data Analysis": [r"data analysis", r"data analytics"],
    "Excel": [r"(?:ms|microsoft|advanced)\s+excel", r"excel(?=\s*(?:skills|spreadsheets?|formulas?|,|/))", r"spreadsheets?"],
    "Tableau": [r"tableau"],
    "Power BI": [r"power\s*bi"],
    "Figma": [r"figma"],
    "Android": [r"android"],
    "iOS": [r"ios"],
    "Flutter": [r"flutter", r"dart"],
    "WordPress": [r"wordpress"],
    "Agile": [r"agile", r"scrum"],
}
_COMPILED = {
    skill: re.compile(r"(?<![a-z0-9+#])(?:" + "|".join(alts) + r")(?![a-z0-9+#])", re.IGNORECASE)
    for skill, alts in SKILL_PATTERNS.items()
}

# Approximate PHP value of 1 unit of each currency (for comparison only)
PHP_PER_UNIT = {"PHP": 1.0, "USD": 58.0, "EUR": 63.0, "GBP": 73.0, "CAD": 42.0,
                "AUD": 38.0, "SGD": 44.0, "NZD": 35.0, "INR": 0.68, "JPY": 0.38}

_STRONG_TITLES = ("software developer", "software engineer", "web developer", "backend",
                  "back-end", "frontend", "front-end", "full stack", "full-stack", "fullstack",
                  "python developer", "javascript developer", "react developer", "node developer",
                  "java developer", "php developer", "mobile developer", "application developer",
                  "junior developer", "graduate developer", "developer intern", "software intern")
_TECH_TITLES = ("developer", "engineer", "programmer", "devops", "sre", "qa", "tester",
                "test automation")
_ADJACENT_TITLES = ("data analyst", "it support", "technical support", "analyst", "it specialist")
_JUNIOR_WORDS = ("intern", "internship", "junior", "jr", "entry", "graduate", "trainee", "associate")
_SENIOR_WORDS = ("senior", "sr", "lead", "principal", "staff", "manager", "director", "head", "architect")
_YEARS = re.compile(r"(\d{1,2})\s*(?:\+|-|–|to)?\s*\d{0,2}\s*(?:years|yrs)", re.IGNORECASE)


def _has_word(text: str, words) -> bool:
    return any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", text) for w in words)


def canonical_skills(text: str) -> List[str]:
    """All known skills mentioned in a piece of text, in vocabulary order."""
    return [skill for skill, pat in _COMPILED.items() if pat.search(text or "")]


def normalize_candidate_skills(skills: List[str]) -> Tuple[set, set]:
    """Returns (canonical skill names, lower-cased raw items) for a candidate.

    Defensive splitting handles older resumes stored as one "Python, SQL" string.
    """
    raw = set()
    for s in skills or []:
        for part in re.split(r"[,;|•]", str(s)):
            part = part.strip()
            if part:
                raw.add(part.lower())
    canon = set(canonical_skills(" , ".join(raw)))
    return canon, raw


class JobMatchingService:
    """Service for matching jobs to a candidate profile"""

    def calculate_compatibility_score(
        self,
        job: Dict[str, Any],
        candidate_profile: Dict[str, Any],
        candidate_skills: List[str],
    ) -> Dict[str, Any]:
        factors: Dict[str, float] = {}

        factors["title_relevance"] = self._score_title_relevance(job.get("title", ""), candidate_profile)
        skills_score, matching_skills, missing_skills = self._score_skills_match(job, candidate_skills)
        factors["skills_match"] = skills_score
        factors["experience_match"] = self._score_experience_level(job, candidate_profile)
        factors["location_match"] = self._score_location(job, candidate_profile)
        factors["salary_match"] = self._score_salary(job, candidate_profile)
        factors["fresh_grad_match"] = self._score_fresh_graduate(job, candidate_profile)

        score = round(min(100.0, sum(factors.values())), 1)
        if score >= 75:
            decision = "strong_match"
        elif score >= 60:
            decision = "match"
        elif score >= 40:
            decision = "partial_match"
        else:
            decision = "poor_match"

        return {
            "score": score,
            "decision": decision,
            "matching_skills": matching_skills,
            "missing_skills": missing_skills,
            "factors": factors,
            "explanation": self._generate_explanation(factors, matching_skills, missing_skills),
        }

    # ---- factors ----
    def _score_title_relevance(self, job_title: str, candidate_profile: Dict) -> float:
        t = (job_title or "").lower()
        if any(k in t for k in _STRONG_TITLES):
            return 20
        if _has_word(t, _TECH_TITLES):
            return 15
        if any(k in t for k in _ADJACENT_TITLES):
            return 8
        return 0

    def _score_skills_match(self, job: Dict, candidate_skills: List[str]) -> Tuple[float, List[str], List[str]]:
        required = self._extract_job_skills(job)
        canon, raw = normalize_candidate_skills(candidate_skills)
        matching = [s for s in required if s in canon or s.lower() in raw]
        missing = [s for s in required if s not in matching]
        if not required:
            return 0.0, [], []
        denom = max(3, min(len(required), 6))
        return round(30.0 * min(len(matching), denom) / denom, 1), matching, missing

    def _extract_job_skills(self, job: Dict) -> List[str]:
        text = f"{job.get('title', '')}\n{job.get('requirements', '')}\n{job.get('description', '')}"
        return canonical_skills(text)

    def _score_experience_level(self, job: Dict, candidate_profile: Dict) -> float:
        level = str(job.get("experience_level") or "").lower()
        title = str(job.get("title") or "").lower()
        if _has_word(level, ("entry", "junior", "graduate", "intern", "internship", "any")) \
                or _has_word(title, _JUNIOR_WORDS):
            return 15
        if _has_word(level, _SENIOR_WORDS) and not _has_word(level, ("mid",)):
            return 0
        if _has_word(title, _SENIOR_WORDS):
            return 0
        years = [int(m.group(1)) for m in _YEARS.finditer(str(job.get("description") or "")) if int(m.group(1)) <= 20]
        if years:
            y = min(years)
            return 15 if y <= 1 else 10 if y == 2 else 5 if y <= 4 else 0
        if "mid" in level:
            return 10
        return 8  # not stated

    def _score_location(self, job: Dict, candidate_profile: Dict) -> float:
        loc = str(job.get("location") or "").lower()
        remote = bool(job.get("is_remote"))
        if "philippines" in loc or any(c in loc for c in ("manila", "makati", "cebu", "davao", "taguig", "pasig", "quezon")):
            return 15
        if remote and any(k in loc for k in ("worldwide", "anywhere", "apac", "asia", "global")):
            return 15
        if remote:
            # bare "Remote" (manual entries) or a region that may exclude the Philippines
            return 10 if loc.strip() in ("", "remote") else 3
        return 0

    def _score_salary(self, job: Dict, candidate_profile: Dict) -> float:
        min_salary_php = float(candidate_profile.get("minimum_salary") or 25000)
        job_min = job.get("salary_min") or job.get("salary_max")
        if not job_min:
            return 5  # not stated
        rate = PHP_PER_UNIT.get(str(job.get("salary_currency") or "PHP").upper())
        if rate is None:
            return 5
        return 10 if float(job_min) * rate >= min_salary_php else 3

    def _score_fresh_graduate(self, job: Dict, candidate_profile: Dict) -> float:
        if not candidate_profile.get("is_fresh_graduate", True):
            return 5
        text = f"{job.get('title', '')} {job.get('experience_level', '')} {job.get('description', '')} {job.get('requirements', '')}".lower()
        if any(p in text for p in ("fresh graduate", "new grad", "recent graduate", "no experience",
                                   "entry level", "entry-level", "internship", "graduate program")):
            return 10
        if _has_word(text, ("graduate", "junior", "beginner", "intern", "trainee")):
            return 7
        return 3

    def _generate_explanation(self, factors: Dict, matching: List[str], missing: List[str]) -> str:
        parts = []
        if factors.get("title_relevance", 0) >= 15:
            parts.append("Relevant role")
        if matching:
            parts.append(f"{len(matching)}/{len(matching) + len(missing)} skills match")
        elif missing:
            parts.append("No matching skills found")
        else:
            parts.append("No recognised skills in the posting")
        if factors.get("experience_match", 0) >= 15:
            parts.append("Junior/entry level")
        elif factors.get("experience_match", 0) == 0:
            parts.append("Too senior")
        if factors.get("location_match", 0) >= 15:
            parts.append("Open to the Philippines")
        elif factors.get("location_match", 0) <= 3:
            parts.append("Location may exclude the Philippines")
        if factors.get("fresh_grad_match", 0) >= 10:
            parts.append("Good for fresh graduates")
        return " • ".join(parts)


job_matching_service = JobMatchingService()
