# Job Application Automation Assistant

A Python-based local web application that helps fresh graduates discover relevant jobs in the Philippines and remote positions, evaluate job compatibility, prepare applications, and track applications from a single dashboard.

The application is designed around **human-in-the-loop job applications**.

The system can automatically discover jobs, filter them, score them against the user's resume, generate application answers, and use browser automation to fill application forms. The user reviews the completed application and manually submits it.

## Current Build Status

What works today (verified 2026-11-18):

- **Real job discovery** from free public job-board APIs: **Remotive, Himalayas and Jobicy**
  (on by default) and **Arbeitnow** (off by default: mostly Europe-based roles). Every listing
  is credited ("via Himalayas") and links to the original post, where you apply. No scraping.
  See [Supported Job Sources](#supported-job-sources).
- **Filters for applicants in the Philippines**: remote roles are kept only when the posting says
  they're open to the Philippines, APAC or worldwide; senior roles and "3+ years" requirements are
  filtered; excluded categories (Sales, BPO, ...) match the title/category, not the description.
  Every filtered job keeps its reason, and each search shows a breakdown.
- **Track a job by link**: paste any job link. Greenhouse, Lever and Ashby links are filled in from
  their official public posting APIs; for anything else (company sites, JobStreet, Indeed, Kalibrr)
  you type the title and company. Those pages are never scraped.
- **Resume parsing** (PDF/DOCX): real section headings; skills split on commas, semicolons, pipes,
  bullets and tabs ("Python, JavaScript, SQL" becomes three skills).
- **Match score** (0-100, deterministic, explained). See [Job Matching](#job-matching).
- **Application answers** via OpenRouter free models, or truthful offline templates without a key.
- **Prepare form (human-in-the-loop)**: opens a *visible* browser window on your computer. On
  Greenhouse, Lever, Ashby and Workable forms it fills your name, email, phone, resume and any answer
  box that matches a generated answer, then leaves the window open. **It never clicks Submit** (or
  anything else); you review and submit yourself, then mark it submitted in AutoApply. Other links
  open the listing; if the listing links to one of those forms, that form is filled, otherwise
  nothing is filled and the app says so. On a headless server or in Docker the button is disabled
  with an explanation.
- **Pipeline** board: scored -> answers -> ready for review -> submitted -> interviewing -> closed.
- **Tests**: `pytest` runs 78 tests fully offline, using saved responses from each job API and ATS.

**Run:** `python -m app` -> http://localhost:8000. For Prepare form, install the browser once:
`python -m playwright install chromium`.

**API keys:** only a free OpenRouter key is needed for AI answers (optional).
Full free-key instructions live in `API_KEYS.md` (git-ignored). Copy `.env.example` to `.env`.

### Known limits

- Remotive's free feed is small (about 16 jobs at any time) and delayed 24 hours. AutoApply calls
  it at most every 6 hours (Remotive asks for max ~4 calls a day).
- Himalayas listing pages sit behind a Cloudflare bot check. Automated browsers (including the
  Prepare window) may get a "verify you are human" page; complete it yourself or open the link in
  your normal browser. AutoApply never tries to bypass it.
- Prepare fills standard fields only. Custom questions, dropdowns, country pickers, location
  autocompletes and demographic questions are left for you. Answer boxes are filled only when their
  label matches one of the four generated questions.
- Workable forms are detected and filled, but Workable has no public posting API, so jobs added by
  a Workable link need a typed title and company. Workable filling hasn't been tested on a live form.
- Foreign salaries are converted with fixed approximate rates (USD 58, EUR 63, GBP 73 PHP), and only
  for scoring.
- API responses are cached in memory, so a restart clears the cache.
- The Muse's public jobs API now returns 404, so it isn't included.
- Providers can change their terms; re-check them before running this as a public service.

## Project Goal

Build a portfolio-quality job search assistant capable of:

- Searching multiple job boards
- Discovering openings from company career pages
- Supporting Philippine-based jobs
- Supporting legitimate remote/work-from-home jobs open to applicants in the Philippines
- Parsing a user's resume
- Creating a structured candidate profile
- Matching jobs against the candidate's qualifications
- Filtering out unsuitable jobs
- Generating personalized application answers
- Preparing applications through browser automation
- Tracking applications
- Preventing accidental duplicate applications
- Supporting manual re-application when explicitly requested
- Providing a dashboard showing the entire job-search pipeline

## Core Principles

### 1. Human-in-the-loop

The application must NOT automatically submit job applications.

The automation should stop before the final submission step.

Example:

```text
Open application
      ↓
Fill personal information
      ↓
Fill education
      ↓
Fill experience
      ↓
Upload resume
      ↓
Answer application questions
      ↓
Pause
      ↓
User reviews application
      ↓
User clicks Submit manually
```

### 2. Accuracy over quantity

The system should prioritize relevant jobs instead of blindly applying to everything.

A job should receive a compatibility score based on:

- Required skills
- Preferred skills
- Education
- Experience requirements
- Job title
- Location
- Remote eligibility
- Salary
- Employment type
- Fresh-graduate eligibility
- Technology stack

### 3. Never invent candidate information

The AI must never fabricate:

- Work experience
- Job experience
- Certifications
- Education
- Skills
- Employers
- Projects
- Salary history
- Professional achievements

If information is missing, the system should flag the question for manual input.

## Default Candidate Filters

The application should support configurable filters.

Default filters:

```text
Country: Philippines
Remote: Allowed
Fresh graduate: Allowed
Experience: 0–1 years preferred
Minimum salary: PHP 25,000/month
Daily application target: 50
```

The user must be able to change these settings from the dashboard.

## Excluded Job Categories

The default configuration should exclude:

- BPO
- Call Center
- Customer Service
- Sales
- Marketing
- Network Technician

Network-related jobs may be allowed if the actual position is primarily software development.

The excluded categories must be configurable rather than hard-coded.

## Supported Job Sources

AutoApply only uses documented, free, public job-board APIs whose terms allow this use.
It never scrapes HTML job boards (Indeed, JobStreet, Kalibrr, LinkedIn, Glassdoor and others forbid
it); jobs from those sites can still be tracked with **Track a job by link**.

| Source | API | Terms we follow | Rate handling |
|---|---|---|---|
| [Remotive](https://remotive.com) | `remotive.com/api/remote-jobs` | Credit Remotive and link to the Remotive URL; jobs are delayed 24h | 1 call, cached 6h (max ~4/day) |
| [Himalayas](https://himalayas.app) | `himalayas.app/jobs/api/search?country=Philippines` | Visible credit link; every Apply uses the supplied `applicationLink` | Cached 1h per query, 2s between calls |
| [Jobicy](https://jobicy.com) | `jobicy.com/api/v2/remote-jobs?geo=philippines` | Credit Jobicy with a direct link; apply buttons go to the original job URL | 1 call, cached 1h |
| [Arbeitnow](https://www.arbeitnow.com) (off by default) | `arbeitnow.com/api/job-board-api` | Free, "please do not abuse", link back | 1 call, cached 1h |

Job details for links you paste come from each ATS's own public posting API:
Greenhouse (`boards-api.greenhouse.io`), Lever (`api.lever.co/v0/postings`) and
Ashby (`api.ashbyhq.com/posting-api`).

Code layout:

```text
app/job_sources/
├── base.py        # caching, rate limiting, eligibility, salary + text helpers
└── providers.py   # Remotive, Himalayas, Jobicy, Arbeitnow (parse() is pure, tested with fixtures)
app/services/ats.py            # Greenhouse/Lever/Ashby/Workable detection + posting APIs
app/browser/apply_session.py   # visible-browser Prepare (fills fields, never clicks)
```

Turn sources on or off in `.env` (`ENABLE_REMOTIVE`, `ENABLE_HIMALAYAS`, `ENABLE_JOBICY`,
`ENABLE_ARBEITNOW`) and per profile in Search preferences.

CAPTCHAs and similar challenges are never bypassed.

## Resume Processing

The user should be able to upload:

- PDF
- DOCX

The application extracts:

- Name
- Contact information
- Education
- Skills
- Projects
- Internship
- Certifications
- Languages
- Other relevant information

The extracted information should be displayed for user confirmation before being used for applications.

Store a normalized candidate profile in the database.

## AI Integration

The application should support OpenRouter-compatible models.

The user should be able to configure:

```env
OPENROUTER_API_KEY=
OPENROUTER_MODEL=
```

The model should be configurable rather than hard-coded.

The application should also be architected so another provider can be added later.

Potential providers:

- OpenRouter
- Ollama
- Other OpenAI-compatible APIs

## AI Responsibilities

The AI may:

- Analyze resumes
- Analyze job descriptions
- Calculate compatibility
- Explain matching reasons
- Identify missing requirements
- Generate application answers
- Generate personalized cover letters
- Personalize company outreach emails
- Extract structured information from job descriptions

The AI must not:

- Invent qualifications
- Invent experience
- Automatically submit applications
- Make decisions that contradict explicit user filters

## Job Matching

Each discovered job should receive a score.

Example:

```text
Job Match: 87%

Skills:             92%
Experience:         100%
Education:          100%
Location:           100%
Salary:              80%
Job title:            90%
Overall:             87%
```

The dashboard should explain why a job received its score.

### How the score is calculated

Deterministic, no AI, explained in the UI. Weights: title 20, skills 30, experience 15,
location 15, salary 10, fresh-graduate fit 10.

- **Skills**: known skills are detected with word boundaries and aliases (ReactJS -> React,
  Postgres -> PostgreSQL; "Java" is not found inside "JavaScript"). Points = 30 x matched /
  required, counting at most 6 required skills and at least 3. Candidate skills come from the
  resume's Skills section plus skills mentioned elsewhere in the resume; with no resume there are none.
- **Experience**: entry/junior/intern titles or levels score full; senior titles score 0; otherwise
  "N years" requirements decide.
- **Location**: Philippines / APAC / worldwide remote scores full; regions that may exclude the
  Philippines score low.
- **Salary**: compared with your minimum after converting currency.

A realistic junior developer resume scores 80 on a clearly matching junior Python role and 16 on
an unrelated senior sales role (see `tests/test_resume_and_matching.py`).

## Application Queue

Jobs can have statuses:

```text
DISCOVERED
REVIEWING
MATCHED
REJECTED
QUEUED
PREPARING
READY_FOR_REVIEW
SUBMITTED
INTERVIEW
REJECTED_AFTER_APPLICATION
OFFER
WITHDRAWN
```

## Daily Application Target

Default:

```text
50 applications/day
```

This is a target rather than an automatic submission limit.

The user can configure:

```text
Daily target
Minimum match score
Maximum applications
Preferred locations
Minimum salary
Allowed experience
Remote preference
```

## Duplicate Prevention

The system should detect duplicates using:

- Job URL
- Job-board job ID
- Company + title + location
- Normalized job URL

A previously applied job should normally be marked:

```text
ALREADY_APPLIED
```

However, the user must have a manual:

```text
RE-APPLY
```

action.

Re-apply must require explicit user interaction.

## Application Automation

"Prepare form" uses Playwright to open a **visible** Chromium window on the user's computer:

1. Detect the form type from the job link: Greenhouse, Lever, Ashby or Workable. A job-board
   listing is opened first; if it links to one of those forms (its Apply button), that form is used.
2. Fill empty standard fields from the profile: first/last or full name, email, phone, location
   (Lever) and the latest resume file.
3. Fill answer boxes whose label matches a generated answer ("Why are you interested...").
4. Re-check after the page settles, re-fill anything the page reset, and report only fields that
   actually kept their values.
5. Show a banner in the page saying what was filled and that the user must review and submit.
6. Leave the window open. **The code never clicks, presses keys or submits**; a test
   (`tests/test_ats.py`) fails if click/press/submit calls appear in the automation code.
7. The user reviews, submits on the company's site, then marks the application submitted.

If no display is available (Linux without `DISPLAY`, Docker) or `INTERACTIVE_BROWSER=off`,
Prepare is disabled in the UI with an explanation.

The application must never attempt to bypass:

- CAPTCHA
- MFA
- anti-bot challenges
- authentication protections
- security mechanisms

## Company Career Pages

The system should support company career-page discovery.

The user can maintain a company list:

```text
Company
Website
Career URL
Location
Industry
Priority
```

The system can periodically inspect supported career pages and identify new openings.

## Company Outreach

The application may collect publicly available company recruiting/contact information where appropriate.

It can generate personalized outreach emails.

Example workflow:

```text
Company discovered
       ↓
Career page checked
       ↓
No suitable opening found
       ↓
Public recruiting contact found
       ↓
AI generates personalized email
       ↓
User reviews
       ↓
User sends manually
```

Email sending should initially be manual.

## Dashboard

The dashboard should contain:

### Overview

```text
Jobs Found
Strong Matches
Applications Prepared
Applications Submitted
Interviews
Offers
Rejected
```

### Job Feed

Each job should display:

```text
Company
Position
Location
Salary
Remote status
Experience requirement
Match score
Job URL
Source
Date discovered
Application status
```

### Application Queue

Show jobs ready for browser automation.

### Application Tracker

Track the entire application lifecycle.

### Resume

Allow the user to upload and update their resume.

### Settings

Configure:

- Salary
- Locations
- Remote preference
- Job titles
- Excluded categories
- Skills
- Daily target
- AI provider
- AI model
- Browser settings

## Security

Never hard-code:

- API keys
- Passwords
- Session tokens
- Credentials

Use `.env`.

Provide:

```text
.env.example
```

The real `.env` must be included in `.gitignore`.

Sensitive browser sessions should not be committed to GitHub.

## Database

Use SQLite initially.

Recommended entities:

```text
UserProfile
Resume
Skill
Job
Company
JobSource
Application
ApplicationAnswer
ApplicationEvent
SearchRun
CompanyContact
AIRequest
Settings
```

## Future Features

Potential future additions:

- PostgreSQL
- React frontend
- ✅ Docker (Dockerfile + docker-compose)
- ✅ Cloud deployment (Oracle Cloud Always-Free VM / GitHub Actions)
- Email integration
- Gmail integration
- Interview tracking
- Calendar integration
- Analytics
- Resume versions
- Multiple candidate profiles
- Cover-letter templates
- Job recommendation engine
- Local AI through Ollama

## Portfolio Positioning

This project should be presented as:

> An AI-assisted job discovery and application management platform built with Python, FastAPI, Playwright, SQLite, and LLM APIs.

Important portfolio features to demonstrate:

- Web scraping/data extraction
- Browser automation
- AI integration
- Natural-language processing
- Database design
- REST APIs
- Authentication/session handling
- Job matching algorithms
- Background tasks
- Human-in-the-loop automation
- Dashboard development
- Testing

## Development Philosophy

Build the application incrementally.

Do NOT attempt to implement every job board immediately.

Recommended order:

1. Project foundation
2. Database
3. Resume parser
4. Job model
5. Job ingestion
6. Filtering
7. Matching
8. Dashboard
9. AI integration
10. Application preparation
11. Playwright automation
12. Application tracking
13. Additional job connectors
14. Company career-page discovery

Every feature should be tested before moving to the next major feature.