"""Resume skills parsing, scoring sanity checks and filter rules."""

import json

import pytest

JUNIOR_RESUME = """Maria Santos
maria.santos@example.com | +63 917 555 0123 | Makati, Philippines

EDUCATION
BS Computer Science, University of the Philippines Diliman, 2026

Work Experience
Software Engineering Intern, Acme Labs (Jun-Aug 2025)
- Gained experience building REST APIs with FastAPI and PostgreSQL
- Wrote unit tests with pytest

Technical Skills
Languages: Python, JavaScript, TypeScript; SQL
• React • Node.js • HTML • CSS
Tools | Git | Docker | Linux

Projects
AutoApply: job-search assistant (FastAPI, React)

Languages
English, Filipino
"""


def parse(text):
    from app.services.resume_service import resume_service

    return {k: json.loads(v) for k, v in resume_service.extract_sections(text).items()}


# ------------------------------------------------------------- parser ----
def test_skills_are_split_on_commas_semicolons_pipes_and_bullets():
    sections = parse(JUNIOR_RESUME)
    assert sections["skills"] == ["Python", "JavaScript", "TypeScript", "SQL", "React", "Node.js",
                                  "HTML", "CSS", "Git", "Docker", "Linux"]
    assert sections["languages"] == ["English", "Filipino"]
    assert sections["education"] == ["BS Computer Science, University of the Philippines Diliman, 2026"]
    # A sentence containing "experience" is content, not a new heading
    assert "Gained experience building REST APIs with FastAPI and PostgreSQL" in sections["experience"]


@pytest.mark.parametrize("text,expected", [
    ("Skills: Python, Django; SQL", ["Python", "Django", "SQL"]),
    ("SKILLS\nPython, JavaScript, SQL", ["Python", "JavaScript", "SQL"]),
    ("Key Skills\n- Python\n- REST APIs\n- Git", ["Python", "REST APIs", "Git"]),
    ("Skills\nPython · Flask · SQL\npython", ["Python", "Flask", "SQL"]),  # dedupe, middle dots
    ("Tech Stack\nReact | Vue | Tailwind CSS", ["React", "Vue", "Tailwind CSS"]),
    ("Skills\nPython and Java, and C#", ["Python and Java", "C#"]),
])
def test_skill_list_formats(text, expected):
    assert parse(text)["skills"] == expected


def test_no_skills_section_gives_empty_list():
    assert parse("Juan Dela Cruz\nI like building websites with React.")["skills"] == []


# ------------------------------------------------------------- scoring ----
def score(job, skills, fresh=True):
    from app.services.job_matching_service import job_matching_service

    profile = {"is_fresh_graduate": fresh, "years_experience": 0, "minimum_salary": 25000}
    return job_matching_service.calculate_compatibility_score(job, profile, skills)


MATCHING_JOB = {
    "title": "Junior Python Developer",
    "description": "Join our team as a junior developer. You'll build REST APIs with Python and FastAPI, "
                   "write SQL against PostgreSQL and use Git every day. Fresh graduates welcome.",
    "requirements": "Python, FastAPI, SQL, Git",
    "location": "Remote · Worldwide",
    "is_remote": True,
    "experience_level": "Entry-level",
}
FRONTEND_JOB = {
    "title": "Frontend Developer (React)",
    "description": "Build UI in React and TypeScript with HTML/CSS. Jest for tests. Experience with Figma is a plus.",
    "requirements": "React, TypeScript, CSS",
    "location": "Remote · APAC",
    "is_remote": True,
}
UNRELATED_JOB = {
    "title": "Senior Account Executive",
    "description": "Own a quota of $1M ARR. 5+ years of B2B SaaS sales experience required.",
    "requirements": "Sales, Salesforce",
    "location": "Remote · USA",
    "is_remote": True,
    "salary_min": 9000, "salary_currency": "USD",
}


def test_realistic_junior_resume_scores_strong_on_matching_job():
    skills = parse(JUNIOR_RESUME)["skills"]
    result = score(MATCHING_JOB, skills)
    assert result["score"] >= 75, result
    assert result["decision"] == "strong_match"
    assert set(["Python", "SQL", "Git"]) <= set(result["matching_skills"])


def test_partial_overlap_is_a_match_not_strong():
    skills = parse(JUNIOR_RESUME)["skills"]
    result = score(FRONTEND_JOB, skills)
    assert 55 <= result["score"] < 90, result


def test_unrelated_job_scores_low():
    skills = parse(JUNIOR_RESUME)["skills"]
    result = score(UNRELATED_JOB, skills)
    assert result["score"] < 30, result
    assert result["decision"] == "poor_match"


def test_java_is_not_detected_inside_javascript():
    from app.services.job_matching_service import canonical_skills

    assert "Java" not in canonical_skills("Strong JavaScript skills")
    assert "Java" in canonical_skills("Java 17 and Spring Boot")
    assert canonical_skills("Express interest; excel at teamwork; spring hiring") == []


def test_old_single_string_skills_are_split_when_scoring():
    # Resumes parsed by the old parser stored ["Python, JavaScript, SQL"] as one item
    joined = score(MATCHING_JOB, ["Python, JavaScript, SQL, Git, FastAPI"])
    split = score(MATCHING_JOB, ["Python", "JavaScript", "SQL", "Git", "FastAPI"])
    assert joined["score"] == split["score"]


def test_foreign_salary_is_converted_before_comparing():
    from app.services.job_matching_service import job_matching_service as m

    profile = {"minimum_salary": 25000}
    assert m._score_salary({"salary_min": 1000, "salary_currency": "USD"}, profile) == 10   # ~58k PHP
    assert m._score_salary({"salary_min": 300, "salary_currency": "USD"}, profile) == 3     # ~17k PHP
    assert m._score_salary({"salary_min": 30000, "salary_currency": "PHP"}, profile) == 10


# ------------------------------------------------------------- filters ----
def flt(job, **kw):
    from app.services.job_filtering_service import job_filtering_service

    return job_filtering_service.filter_job(job, excluded_categories=kw.pop("excluded", ["Sales", "Marketing", "BPO"]), **kw)


def test_description_mentioning_sales_team_is_not_excluded():
    job = {"title": "Junior Backend Developer", "requirements": "Python",
           "description": "You'll work closely with our sales and marketing teams.", "is_remote": True,
           "_eligibility": "worldwide"}
    assert flt(job) == (False, "")


def test_sales_role_is_excluded_by_title_or_tags():
    out, reason = flt({"title": "Sales Development Representative", "description": "", "is_remote": True})
    assert out and reason == "Excluded category: Sales"
    out, reason = flt({"title": "Growth Associate", "requirements": "Marketing, SEO", "description": ""})
    assert out and "Marketing" in reason


def test_remote_toggle_and_eligibility():
    base = {"title": "Junior Developer", "description": "", "is_remote": True}
    assert flt(dict(base, _eligibility="philippines"))[0] is False
    out, reason = flt(dict(base, _eligibility="philippines"), allow_remote=False)
    assert out and "turned off" in reason
    out, reason = flt(dict(base, _eligibility="restricted", location="Remote · USA"))
    assert out and "not eligible" in reason.lower() and "usa" in reason.lower()
    out, reason = flt(dict(base, _eligibility="unspecified"))
    assert out and "doesn't say" in reason


def test_experience_requirements():
    base = {"title": "Software Engineer", "is_remote": True, "_eligibility": "worldwide"}
    assert flt(dict(base, description="Requires 5+ years of experience"))[0] is True
    assert flt(dict(base, description="3-5 years of professional experience"))[0] is True
    assert flt(dict(base, description="0-2 years of experience; we were founded 10 years ago"))[0] is False
    # Himalayas lists several levels; mid-level roles stay in
    assert flt(dict(base, description="", experience_level="Mid-level, Senior"))[0] is False
    assert flt(dict(base, description="", experience_level="Senior"))[0] is True
