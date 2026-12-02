# AutoApply: AI Job Application Assistant

A local web app (Python, FastAPI, SQLite, Playwright) that finds jobs that fit your profile, scores them
against your résumé, drafts honest answers, and applies through a headless-browser engine. You choose how
much it does on its own:

| Mode | What happens |
|---|---|
| **Approve** (default) | The scheduler (or the **Find jobs** button) puts fitting jobs in an **approval queue** with a score, the reasons, and a draft cover letter and answers. You can **Preview** a form (a dry run that fills it and saves a screenshot but never submits), then **Approve** or **Skip**. Only jobs you approve are applied to. |
| **Auto** | The scheduler finds jobs and applies by itself, inside your per-run and per-day limits. Results are written to the Pipeline and an audit log. |

Both modes share the same safeguards (below), and a **Pause** switch stops everything at once, including a run
in progress.

> The apply engine is adapted from my personal job agent, Vera Frei.

## Two modes

```mermaid
flowchart TD
    S[Scheduler ticks every 60 s] --> D{Paused?}
    D -- yes --> X[Do nothing]
    D -- no --> T{Due? every N hours}
    T -- no --> X
    T -- yes --> M{Mode}
    M -- approve --> F[Find jobs: fetch, score, filter]
    F --> R["Engine --recommend (lists jobs, applies to nothing)"]
    R --> Q[(Approval queue)]
    Q --> U{You decide}
    U -- Preview --> P["Engine --dry-run: fill form, screenshot, never submit"]
    P --> U
    U -- Skip --> K[Skipped, never suggested again]
    U -- Approve --> A["Engine --url ... --max 1"]
    M -- auto --> C["Fetch, score, filter, line up candidates"]
    C --> L{"Under max_per_run and max_per_day?"}
    L -- no --> X
    L -- yes --> A2["Engine applies, up to the limit"]
    A --> G{Site confirms on screen?}
    A2 --> G
    G -- yes --> OK[Submitted + audit event]
    G -- no --> NO[Failed / needs your answer, recorded, never counted as submitted]
```

In **approve** mode the code path that starts the engine refuses any command that could submit
(`app/pipeline/runner.py`) unless it was given the go-ahead for a specific approved job. This is
covered by tests (`tests/test_modes.py`).

### Settings (Search & apply settings page)

- **Apply mode**: Approve each job / Fully automatic (asks you to confirm before turning auto on).
- **Limits**: applications per run (default 5) and per day (default 15). Both modes stop there.
- **Run every N hours** (default 6). The scheduler runs only while the app runs.
- **Job titles to look for**, **notice period** (forms ask when you can start; applications cannot go out
  without it), **minimum salary**, excluded categories, job sources.
- **Signed-in sites** (JobStreet, Indeed, Glassdoor): off unless you opt in; they use your own browser
  profile in `data/browser`.
- **Pause** (on the Approval queue page, and `POST /api/autopilot/pause`): the kill switch.

## Safeguards

- **Public internet only.** The engine's browser connects through a filtering proxy (`app/engine/netguard.py`)
  that resolves each name itself and refuses localhost, private networks and `file://`, so a redirect or a
  malicious link cannot reach your machine or home network (SSRF guard).
- **Bot checks are never bypassed.** If a site shows a "verify you are human" wall, that site rests
  (6 hours, then 24 if it happens again) and the run moves on. Nothing tries to solve or evade it.
- **Per-site cooldowns, per-run and per-day caps**, a limit per company per run, and a gap between page
  loads on boards that use your account.
- **Pause** kills the running engine and its browser immediately and blocks new runs.
- **Submitted means confirmed.** An application counts as submitted only when the site shows its
  confirmation on screen. If Submit was clicked but nothing confirmed it, it is recorded as failed and is
  not retried automatically.
- **Uploads restricted.** A form can only ever receive your résumé (or its PDF copy) and cover letters the
  engine wrote into `data/cover_letters`. `.env` files, the browser profile and everything else are refused,
  and saved answers that look like file paths are dropped.
- **No invented facts.** Answers and cover letters use only what your profile and résumé say; sentences that
  claim skills or years you do not have are removed. Questions only you can answer (pay history, work
  rights, "I wrote this without AI" pledges) are left for you instead of guessed.
- **Headless by default.** The browser runs headless; no windows pop up. Signed-in sites are opt-in.
- **Audit log.** Every step (queued, previewed, approved, submitted, failed) is an `application_events` row.

## What it does

- **Job discovery** from free public sources, with no scraping of sites that forbid it: Remotive, Himalayas,
  Jobicy, Arbeitnow, The Muse, Remote OK, We Work Remotely, Working Nomads, Jobspresso, Real Work From
  Anywhere, LaraJobs, Hacker News "Who is hiring?", and company job lists on Greenhouse, Lever, Ashby and
  Workable (`app/sourcing`). The manual **Search** page uses the four API sources in `app/job_sources`
  (Remotive, Himalayas, Jobicy, Arbeitnow), with the Philippines/APAC/worldwide eligibility filter.
- **Scoring** (0-100, deterministic, explained) against your résumé skills, level, experience, location,
  salary and employment type (`app/pipeline/evaluator.py`). Every score comes with reasons.
- **Résumé parsing** (PDF/DOCX) into skills, education and experience; the parsed skills feed scoring.
- **Track a job by link**: Greenhouse, Lever and Ashby links are filled in from their official posting APIs.
- **Forms the engine can fill**: Greenhouse, Lever, Ashby, Workable, remote job boards that link onward, and
  (opt-in) JobStreet, Indeed, Glassdoor, OnlineJobs.ph and Wellfound.
- **AI**: free models only. `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `NVIDIA_API_KEY`,
  `MISTRAL_API_KEY` and others (see `app/engine/free_models.py`) are tried in turn, skipping a provider that
  is rate-limited. With no key at all, honest offline templates are used. `AUTOAPPLY_KEYLESS_AI=true` also
  allows one provider that needs no account (your prompts go to it, so it is off by default).
- **Pipeline** board and an **Approval queue** page (Approve / Skip / Preview).

## Setup

Requires Python 3.11+.

```bash
python -m venv .venv
.venv/Scripts/activate          # Windows;  source .venv/bin/activate on macOS/Linux
pip install -r requirements.txt
python -m playwright install chromium    # once, free (~150 MB)
copy .env.example .env                    # cp on macOS/Linux; add free AI keys if you have them
python -m app                             # http://localhost:8000
```

1. Create a profile and upload your résumé (Profile page).
2. Open **Search & apply settings**: set your minimum salary, **notice period**, job titles and limits.
3. Open **Approval queue** and press **Find jobs**. Preview a form, then Approve or Skip.
4. Switch to **Fully automatic** only after you are happy with the queue's matches, and start with a small
   per-run limit (for example 1). Test it by hand before leaving it running.

Everything the engine writes (profile, saved answers, application log, screenshots, cover letters, browser
sign-ins) lives in `data/`, which is git-ignored. Set `AUTOAPPLY_DATA` to move it. Put secrets only in `.env`
(also git-ignored); `.env.example` lists the options.

To run the engine by itself: `python -m app.engine check`, `python -m app.engine apply --dry-run --url URL`,
`python -m app.engine apply --recommend`, `python -m app.engine log`.

## API

| Route | Purpose |
|---|---|
| `GET /api/queue` | Jobs waiting for approval (score, reasons, drafts) |
| `POST /api/queue/scan` | **Find jobs**: queue fitting jobs; applies to nothing |
| `POST /api/queue/{id}/preview` | Dry run; saves a screenshot, never submits |
| `POST /api/queue/{id}/approve` | Your go-ahead for that one job; the engine applies |
| `POST /api/queue/{id}/skip` | Drop it |
| `GET /api/autopilot/status` | Mode, pause state, last/next run, today's count |
| `POST /api/autopilot/pause` | Kill switch `{"paused": true|false}` |
| `POST /api/autopilot/run` | Run one cycle now |
| `GET/PUT /api/settings/{user_id}` | Search settings and mode settings |

An older database is upgraded in place on start-up (missing columns are added with `ALTER TABLE`).

## Tests

`python -m pytest -q` runs 290 tests (plus 6 opt-in), all offline: job APIs are served from saved responses, the
engine is replaced by a fake that records every command (no process, browser or network), and no AI key is
ever used. Six tests that start a real headless browser on local files are opt-in
(`AUTOAPPLY_BROWSER_TESTS=1`). They cover the engine's form logic, job filters and sources, the mode
routing (approve never submits without approval; auto honours the caps and Pause), the approval queue
routes, and the database migration.

## Project layout

```
app/engine/     form-filling engine (sites, answers, cover letters, netguard proxy, filters, free-model chain)
app/sourcing/   free job feeds used by the scheduler
app/pipeline/   scout, evaluator, writer, runner (starts the engine), autopilot (modes, caps, scheduler)
app/routes/     FastAPI routes (queue.py is new)
app/job_sources/ + app/services/   the manual Search page (four APIs, eligibility filter) and ATS link import
app/static, app/templates   the single-page UI
tests/          offline tests
```

## Limits and notes

- Custom questions, dropdowns and demographic questions that cannot be answered from your profile are left
  for you; a form with one it cannot answer is skipped and recorded as "needs your answer".
- Provider terms change; check them before running this as a public service. Remotive asks for about four
  calls a day, so each source has a minimum refresh time.
- The scheduler runs inside the app, so nothing runs while it is closed.
- Salary figures in other currencies are converted with fixed approximate rates, for scoring only.
- Use it on your own accounts and your own details. You are responsible for what it submits in auto mode.
