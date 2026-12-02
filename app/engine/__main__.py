"""Command-line entry point (run as `python -m app.engine`).

  python -m app.engine check                              show missing profile fields
  python -m app.engine apply                              search the saved keywords on all sites and apply
  python -m app.engine apply --dry-run                    fill forms but stop before Submit
  python -m app.engine apply --url URL --max 1            apply to specific job URLs (repeatable)
  python -m app.engine apply --recommend                  list fitting jobs, apply to nothing
  python -m app.engine apply --background                 keep the browser window off-screen
  python -m app.engine log                                show recent results
"""

import argparse
import asyncio
import csv
import hashlib
import atexit
import json
import os
import logging
import random
import re
import shutil
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse

from app.engine import config, filters, netguard
from app.engine.answers import SENSITIVE_RE, SKIP, AnswerMemory, Field, rule_answer
from app.engine.form_engine import SUBMIT_UNCONFIRMED, run_application
from app.engine.sites import BY_NAME, MAX_SEARCH_PAGES, SiteBlocked, check_blocked, site_for

log = logging.getLogger("agent")
LOG_FIELDS = ["time", "site", "status", "title", "company", "url", "reason", "unanswered", "setup", "location"]
COOLDOWN_HOURS = 6     # leave a site alone this long after a bot check
REPEAT_COOLDOWN_HOURS = 24      # a second check within a day: leave it for a full day
# Boards that use your account are where too much activity can get noticed. On those, the engine works more gently.
ACCOUNT_SEARCH_PAGES = 3        # result pages per search
SEARCH_CACHE_HOURS = 12         # reuse a search's results instead of searching again
BOARD_GAP_SECONDS = 8           # at least this long between opening job pages on one board
BOARD_LOCK_STALE_MINUTES = 10   # a lock not refreshed this long belongs to a run that was stopped
_held_boards: List[str] = []
MAX_COLLECT = 400      # jobs to line up per board in one run
SEARCH_FAILURES_BEFORE_SKIP = 2  # a board whose searches keep failing (pages that never load) is left for the rest of the run
MAX_PER_COMPANY = 2    # applications to one company per run, so one advertiser's many ads can't use up a whole run
MAX_RETRIES = 3        # attempts for a job that keeps failing or waiting for an answer
SAME_FAILURE_LIMIT = 2  # a job that failed this many times the same way isn't opened again
MAX_ANSWER_TRIES = MAX_RETRIES + 2   # a job waiting for your answers gets a couple more tries once you've answered
WAITING = "still waiting for your answer, so I didn't open it again"   # logged for a held-back job; not an attempt
# A promise that no AI helped: the engine can't honestly make it, so those jobs are left to the person.
PLEDGE_RE = re.compile(r"own words|plagiari|use of ai|\bai\b.{0,40}(generated|disqualif)|generated content|without (the use of )?ai|chatgpt", re.I)
# When answers started drawing on the person's earlier answers: jobs waiting since before then get one more try.
ANSWERS_IMPROVED = "2026-11-07T16:30:00"


def round_robin(lists: List[List[str]]) -> List[str]:
    """One from each board in turn, so a total is spread across boards instead of used up by the first."""
    out: List[str] = []
    for i in range(max((len(x) for x in lists), default=0)):
        out += [x[i] for x in lists if i < len(x)]
    return list(dict.fromkeys(out))


def block_key(site, url: str) -> str:
    """Remote boards are separate websites, so a bot check on one mustn't rest the others."""
    return urlparse(url).netloc.removeprefix("www.") if site.name == "remote_board" else site.name


def job_summary(job: Dict[str, str]) -> Dict[str, str]:
    return {k: job.get(k, "") for k in ("title", "company", "location", "url")}


def company_key(company: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (company or "").lower()).strip()


ANONYMOUS_COMPANIES = {"private advertiser", "confidential", "confidential company", "anonymous"}


def title_key(title: str) -> str:
    """Titles match even if a site puts an invisible space in one: the same ad got applied to twice because of a non-breaking space."""
    return " ".join(unicodedata.normalize("NFKC", title or "").lower().split())


def too_many(job: Dict[str, str], applied: Dict[str, int], seen: set, cap: int = MAX_PER_COMPANY) -> str:
    """Same ad seen again, or this person's limit for one company reached (cap 0 = no limit)."""
    company = company_key(job.get("company", ""))
    if not company:
        return ""
    title = title_key(job.get("title", ""))
    # "Private Advertiser" is many employers, so a short common title from one could be a different job. A long, specific one is the same ad.
    if (company, title) in seen and (company not in ANONYMOUS_COMPANIES or len(title) >= 25):
        return "same job already seen"
    if cap and applied.get(company, 0) >= cap:
        return f"already sent {cap} applications to {job.get('company')} in this run"
    return ""


def save_leads(job: Dict[str, str]) -> None:
    """Hiring emails published in a posting, for optional outreach later."""
    found = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}", job.get("description", ""))
    if not found:
        return
    path = config.DATA_DIR / "leads.csv"
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["email", "company", "title", "url"])
        if new:
            w.writeheader()
        for email in dict.fromkeys(e.strip(".").lower() for e in found):
            w.writerow({"email": email, "company": job.get("company", ""), "title": job.get("title", ""), "url": job.get("url", "")})


def error_kind(reason: str) -> str:
    """'stuck on a step: Missing entry...' and 'gave up after 15 steps (screenshot: x.png)' -> what kind of failure it was."""
    text = re.sub(r"\(screenshot:[^)]*\)", "", (reason or "").strip()).splitlines()[0] if (reason or "").strip() else ""
    return re.sub(r"\d+", "#", text.split(":")[0]).strip().lower()[:60]


def plain_error(e: Exception) -> str:
    """An error in words a person can read, instead of the browser's call log."""
    text = str(e)
    if type(e).__name__ == "TimeoutError" and "click" in text:
        return "TimeoutError: the form's Next/Submit button never became clickable (something covered it, or it stayed greyed out)"
    if type(e).__name__ == "TimeoutError" and "goto" in text:
        return "TimeoutError: the page took too long to load"
    if "Target page, context or browser has been closed" in text:
        return "the page closed before the form was finished"
    return f"{type(e).__name__}: {text.splitlines()[0][:200] if text else ''}"


def _board_refusal(row: dict) -> bool:
    """A failure that wasn't the job's fault: the board refusing the account's submits for now ("Something has gone
    wrong"; JobStreet does this after about 75 applications in 24 hours). It never counts against trying the job again."""
    return row.get("status") == "failed" and "Something has gone wrong" in (row.get("reason") or "")


def _gave_up_over_bug(row: dict, bug_failed: set) -> bool:
    """A "stopped retrying" for a job whose failures were only the board's refusals: it may be tried again."""
    return (row.get("status") == "skipped" and (row.get("reason") or "").startswith("failed the same way") and row.get("url") in bug_failed)


def held_back(rows: List[dict], answerable) -> Optional[tuple]:
    """Why a job isn't worth opening again, from its earlier attempts: (status, reason, questions), or None to try it.
    answerable(question) says whether there's an answer now, saved by you or from your profile."""
    tries = [r for r in rows if r.get("status") in ("failed", "needs_answer") and not (r.get("reason") or "").startswith(WAITING)
             and not _board_refusal(r)]
    if not tries:
        return None
    if any(SUBMIT_UNCONFIRMED in (r.get("reason") or "") for r in tries):
        return ("skipped", "Submit was already clicked on an earlier try and I couldn't confirm it went through, "
                           "so I won't send it again. Check your email or the company's site", [])
    last = tries[-1]
    if last["status"] == "needs_answer":
        questions = [q.strip() for q in (last.get("unanswered") or "").split(" | ") if q.strip()]
        missing = [q for q in questions if not answerable(q)]
        if any(PLEDGE_RE.search(q) for q in missing):
            # "I promise I wrote this myself, without AI": the answers are AI-assisted, so the engine can't honestly agree.
            return ("skipped", "the form asks you to promise you wrote every answer yourself, without AI. My answers are "
                               "AI-assisted, so I can't honestly agree. Apply to this one yourself if you want it", [])
        if missing and last.get("time", "") < ANSWERS_IMPROVED and len(tries) < MAX_ANSWER_TRIES and \
                not any(SENSITIVE_RE.search(q.lower()) for q in missing):
            return None        # one more try: answers can now build on what you've said before
        if missing:
            return ("needs_answer", WAITING, missing)
        if len(tries) >= MAX_ANSWER_TRIES:
            return ("skipped", f"tried {len(tries)} times and the form still wasn't accepted, so I stopped retrying it", [])
        return None
    kinds: Dict[str, int] = {}
    for r in tries:
        if r["status"] == "failed":
            kinds[error_kind(r.get("reason", ""))] = kinds.get(error_kind(r.get("reason", "")), 0) + 1
    kind, times = max(kinds.items(), key=lambda kv: kv[1])
    if times >= SAME_FAILURE_LIMIT:
        return ("skipped", f"failed the same way {times} times ({kind}), so I stopped retrying it", [])
    if len(tries) >= MAX_RETRIES:
        return ("skipped", f"failed {len(tries)} times, so I stopped retrying it", [])
    return None


def sort_out(urls: List[str], held: Dict[str, tuple], state: Dict[str, str], blocked: List[str], job_sites_allowed: bool):
    """Split lined-up jobs into the ones it will really open and the ones left out before opening anything, by reason.
    So "found 30 jobs" means 30 it will check, not 30 of which most are dropped unseen."""
    queue: List[str] = []
    left_out: Dict[str, List[str]] = {}
    resting: List[str] = []
    for url in urls:
        why = "held" if url in held else None
        site = site_for(url) if not why else None
        if not why and not site:
            why = "unsupported"
        elif not why and site.name in BY_NAME and not job_sites_allowed:
            why = "account"
        elif not why:
            key = block_key(site, url)
            if key in blocked or cooling(state, key):
                why = "resting"
                resting.append(key)
        if why:
            left_out.setdefault(why, []).append(url)
        else:
            queue.append(url)
    return queue, left_out, list(dict.fromkeys(resting))


def left_out_lines(lined_up: List[str], left_out: Dict[str, List[str]], held: Dict[str, tuple], resting: List[str]) -> List[str]:
    """Say what was left out and why, instead of dropping jobs silently."""
    if not left_out:
        return []
    waiting = [u for u in left_out.get("held", []) if held[u][0][0] == "needs_answer"]
    stopped = [u for u in left_out.get("held", []) if held[u][0][0] != "needs_answer"]
    parts = [f"{len(left_out[k])} on boards resting after a bot check ({', '.join(resting)})" if k == "resting" else
             f"{len(left_out[k])} on sites I can't fill" if k == "unsupported" else
             f"{len(left_out[k])} on job sites that need your own account" for k in ("resting", "unsupported", "account") if left_out.get(k)]
    if waiting:
        parts.append(f"{len(waiting)} still waiting for your answers")
    if stopped:
        parts.append(f"{len(stopped)} that kept failing")
    lines = ["LEFT-OUT " + json.dumps({"lined_up": len(lined_up), **{k: len(v) for k, v in left_out.items()}}),
             f"Of {len(lined_up)} job(s) lined up, I left out " + "; ".join(parts) + "."]
    for url in left_out.get("held", []):
        (status, reason, questions), last = held[url]
        lines.append(f"  - {last.get('title') or url} ({last.get('company') or '?'}): {reason}"
                     + (f". Waiting on: {' | '.join(q[:100] for q in questions[:3])}" if questions else ""))
    return lines


def search_modes(setups: List[str]) -> List[bool]:
    """Search passes, in order: True = remote-only search, False = everything."""
    if "Remote" not in setups:
        return [False]
    return [True] if set(setups) == {"Remote"} else [True, False]


def load_state() -> Dict[str, str]:
    try:
        return json.loads(config.STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: Dict[str, str]) -> None:
    config.STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")


def cool_down(state: Dict[str, str], site: str, hours: float = COOLDOWN_HOURS) -> None:
    state[site] = (datetime.now() + timedelta(hours=hours)).isoformat(timespec="seconds")
    save_state(state)


def rest(state: Dict[str, str], site: str, why: str = "check") -> None:
    """A bot check (why="check") or the board refusing more applications for now (why="limit"): leave this site alone for
    a while, and say so, so nobody thinks it is just slow. A second rest within a day means a full day."""
    state.update(load_state())     # another run may have added to it
    last = state.get(f"_rested:{site}")
    again = bool(last) and datetime.now() - datetime.fromisoformat(last) < timedelta(hours=24)
    state[f"_rested:{site}"] = datetime.now().isoformat(timespec="seconds")
    hours = LIMIT_REST_HOURS if why == "limit" else REPEAT_COOLDOWN_HOURS if again else COOLDOWN_HOURS
    cool_down(state, site, hours)
    print(f"RESTING {site} {state[site]}" + (" limit" if why == "limit" else ""), flush=True)


# The board's own refusal at the final submit (JobStreet: "Something has gone wrong. Please try again or contact
# Customer Service"). Not the job's fault: it doesn't count against retrying the job.
BOARD_REFUSED = "Something has gone wrong"
REFUSALS_BEFORE_REST = 3
LIMIT_REST_HOURS = 8       # a rolling 24-hour limit frees up gradually; a later run tries again


def _lock_path(board: str) -> Path:
    folder = config.DATA_DIR / "board-locks"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / board


def hold_board(board: str) -> bool:
    """Only one run uses a board with your account at a time. Two browsers on one account at once looks like more than one person."""
    if board in _held_boards:
        return True
    path = _lock_path(board)
    if path.exists() and datetime.now().timestamp() - path.stat().st_mtime < BOARD_LOCK_STALE_MINUTES * 60:
        return False
    path.write_text(str(os.getpid()), encoding="utf-8")
    _held_boards.append(board)
    return True


def keep_boards() -> None:
    for board in _held_boards:
        try:
            os.utime(_lock_path(board))
        except OSError:
            pass


def release_boards() -> None:
    for board in list(_held_boards):
        _lock_path(board).unlink(missing_ok=True)
        _held_boards.remove(board)


atexit.register(release_boards)


def _cache_entry(key: str) -> Optional[Dict[str, Any]]:
    try:
        entry = json.loads((config.DATA_DIR / "search_cache.json").read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError):
        return None
    if entry and datetime.now() - datetime.fromisoformat(entry["time"]) < timedelta(hours=SEARCH_CACHE_HOURS):
        return entry
    return None


def cached_search(key: str) -> Optional[List[str]]:
    entry = _cache_entry(key)
    return entry["urls"] if entry else None


def cached_pages(key: str) -> int:
    """How many result pages that cached search has read so far (older entries read the first ACCOUNT_SEARCH_PAGES)."""
    entry = _cache_entry(key)
    return int(entry.get("pages") or ACCOUNT_SEARCH_PAGES) if entry else 0


def remember_search(key: str, urls: List[str], pages: int = ACCOUNT_SEARCH_PAGES, keep_time: bool = False) -> None:
    path = config.DATA_DIR / "search_cache.json"
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    when = (cache.get(key) or {}).get("time") if keep_time else None      # reading on doesn't restart the 12 hours
    cache[key] = {"time": when or datetime.now().isoformat(timespec="seconds"), "urls": urls, "pages": pages}
    path.write_text(json.dumps(cache), encoding="utf-8")


DEEPER_PAGES = 2          # pages read on at a time once a cached search has nothing new left
FEW_NEW = 5               # "nothing new left": fewer jobs than this not yet checked


def cooling(state: Dict[str, str], site: str) -> bool:
    return bool(state.get(site)) and datetime.fromisoformat(state[site]) > datetime.now()


# --------------------------------------------------------------------------- #
# Log (CSV) helpers
# --------------------------------------------------------------------------- #
def read_log() -> List[dict]:
    if not config.LOG_PATH.exists():
        return []
    with open(config.LOG_PATH, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def upgrade_log() -> None:
    """Older logs don't have the newest columns. Adding to one without fixing its header would put values under the wrong names."""
    if not config.LOG_PATH.exists():
        return
    with open(config.LOG_PATH, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames == LOG_FIELDS or not reader.fieldnames:
            return
        rows = list(reader)
    backup = config.LOG_PATH.with_suffix(".before-upgrade.csv")
    if not backup.exists():
        shutil.copy2(config.LOG_PATH, backup)
    temp = config.LOG_PATH.with_suffix(".upgrading")
    with open(temp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in LOG_FIELDS})
    temp.replace(config.LOG_PATH)


def write_log(row: dict) -> None:
    upgrade_log()
    new = not config.LOG_PATH.exists()
    with open(config.LOG_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in LOG_FIELDS})


# --------------------------------------------------------------------------- #
# Browser
# --------------------------------------------------------------------------- #
async def open_browser(pw, headless: bool, background: bool = False):
    """Persistent profile so logins survive between runs. Uses the Microsoft
    Edge installed on Windows (free); falls back to Playwright's Chromium.
    background=True places the window off-screen so it doesn't get in your way."""
    config.ensure_dirs()
    # Every connection goes through the filtering proxy (public internet only, checked per connection), so a
    # redirect, pop-up, websocket or restored tab can't reach this machine or the local network.
    proxy = netguard.FilterProxy()
    server = await proxy.start()
    kwargs = dict(user_data_dir=str(config.BROWSER_PROFILE_DIR), headless=headless,
                  viewport={"width": 1280, "height": 900}, locale="en-US",
                  chromium_sandbox=True,    # Playwright turns the browser's sandbox off unless told otherwise
                  proxy={"server": server},
                  args=(["--window-position=-32000,-32000"] if background else []) + netguard.BROWSER_ARGS)
    # No per-request interception (context.route) and no service-worker block: stepping into every request broke
    # JobStreet's final "Submit application" ("Something has gone wrong", 7 Nov 2026). The proxy alone filters every
    # connection, including service workers and redirects, and job links are checked before they're opened.
    try:
        context = await pw.chromium.launch_persistent_context(channel="msedge", **kwargs)
    except Exception as e:
        log.info(f"Edge not available ({e.__class__.__name__}); using Playwright Chromium")
        context = await pw.chromium.launch_persistent_context(**kwargs)
    context._filter_proxy = proxy             # lives as long as the browser
    return context


CLAIM_HOURS = 3


class _Done(Exception):
    """This job is finished before its page was opened (e.g. another run has it)."""


def _claim_names(url: str, job: Dict[str, str]) -> List[str]:
    keys = [url]
    company, title = company_key(job.get("company", "")), title_key(job.get("title", ""))
    if company and (company not in ANONYMOUS_COMPANIES or len(title) >= 25):
        keys.append(f"{company}|{title}")
    return [hashlib.sha256(k.encode("utf-8")).hexdigest()[:32] for k in keys]


def claim_job(url: str, job: Dict[str, str], have_link: bool = False) -> bool:
    """Runs side by side share these, so two runs can't both apply to the same job, or to the same ad on two links.
    have_link: this run already claimed the link itself (before opening it), so only the ad is claimed now."""
    folder = config.DATA_DIR / "claims"
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now().timestamp()
    made = []
    for name in _claim_names(url, job)[1 if have_link else 0:]:
        path = folder / name
        try:
            if path.exists() and now - path.stat().st_mtime > CLAIM_HOURS * 3600:
                path.unlink(missing_ok=True)      # left by a run that was stopped. A sent job is in the log by then anyway
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            made.append(path)
        except FileExistsError:
            for other in made:
                other.unlink(missing_ok=True)
            return False
    return True


def release_job(url: str, job: Dict[str, str]) -> None:
    """Not sent, so another run may try it. Sent jobs stay claimed."""
    for name in _claim_names(url, job):
        (config.DATA_DIR / "claims" / name).unlink(missing_ok=True)


def watch_tabs(page, tabs: list) -> None:
    """Keep track of this job's tab and any pop-ups it opens, so finishing one job can't close another job's tabs."""
    tabs.append(page)
    page.on("popup", lambda opened: watch_tabs(opened, tabs))


async def close_own(tabs: list) -> None:
    for tab in list(tabs):
        try:
            await tab.close()
        except Exception:
            pass       # it may have closed itself already
    tabs.clear()


async def close_tabs(ctx, keep) -> None:
    """Close every tab except `keep`, a blank one, because the browser quits when its last tab closes."""
    for tab in list(ctx.pages):
        if tab is not keep:
            try:
                await tab.close()
            except Exception:
                pass       # it may have closed itself already


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def cmd_check(_args):
    profile = config.load_profile()
    missing = config.missing_fields(profile)
    from app.engine import llm
    print("Profile:", config.PROFILE_PATH)
    print("AI providers:", ", ".join(llm.configured()) or "NONE - cover letters use a template; unknown questions wait for you")
    print("Search:", json.dumps(profile.get("search", {})))
    print("Limits:", json.dumps(profile["limits"]))
    if missing:
        print("\nMissing or invalid fields (forms that require them will be skipped):")
        for m in missing:
            print("  -", m)
    else:
        print("\nAll important fields are filled in.")


async def cmd_apply(args):
    from playwright.async_api import async_playwright

    profile = config.load_profile()
    missing = config.missing_fields(profile)
    if any(m.startswith("resume_path") for m in missing):
        sys.exit("No résumé file found. Add one with /resume add.")
    limits = profile["limits"]
    history = read_log()
    state = load_state()
    # Changing your filters gives previously filtered jobs another look.
    spec = hashlib.sha256(json.dumps({k: v for k, v in profile.get("search", {}).items() if k != "sites"}, sort_keys=True).encode()).hexdigest()[:12]
    if state.get("_spec") != spec:
        state.update(_spec=spec, _spec_time=datetime.now().isoformat(timespec="seconds"))
        save_state(state)
    refused = {r["url"] for r in history if _board_refusal(r)}
    bug_failed = {u for u in refused if not any(r["url"] == u and r["status"] == "failed" and not _board_refusal(r) for r in history)}
    done_urls = {r["url"] for r in history
                 if (r["status"] in ("submitted", "skipped") and not _gave_up_over_bug(r, bug_failed))
                 or (r["status"] == "filtered" and r["time"] >= state["_spec_time"] and not re.search("no location listed|another run", r.get("reason") or ""))}
    memory = AnswerMemory()

    def answerable(question: str) -> bool:
        """A saved answer, or one the profile gives (the rules can change, e.g. a new question they now cover)."""
        if memory is not None and memory.has(question):
            return True
        return any(rule_answer(Field(kind, question[:300], [], True), profile) not in (None, SKIP, "") for kind in ("text", "checkbox"))
    # Jobs that keep failing the same way, or wait for answers only you can give, aren't opened again until something changes.
    attempts: Dict[str, List[dict]] = {}
    for r in history:
        if r.get("url") and r["url"] not in done_urls:
            attempts.setdefault(r["url"], []).append(r)
    held: Dict[str, tuple] = {}
    for url, rows in attempts.items():
        verdict = held_back(rows, answerable)
        if verdict:
            held[url] = (verdict, rows[-1])
    today = date.today().isoformat()
    sent_today = sum(1 for r in history if r["status"] == "submitted" and r["time"].startswith(today))
    budget = min(args.max or limits["max_per_run"], max(0, limits["max_per_day"] - sent_today))
    if budget <= 0 and not args.dry_run:
        print(f"Daily limit reached ({limits['max_per_day']}). Change limits.max_per_day to send more.")
        return

    search = profile.get("search", {})
    job_sites_allowed = bool(profile.get("allow_job_sites"))
    sites = [BY_NAME[s] for s in (args.site or search.get("sites") or [])] if job_sites_allowed else []
    keywords_list = search.get("keywords") or []
    location = search.get("location", "")
    modes = search_modes(search.get("work_setup") or [])
    explicit = list(args.url or [])    # jobs you picked yourself skip the filters and cooldowns
    blocked_now: List[str] = []

    async with async_playwright() as pw:
        ctx = await open_browser(pw, headless=args.headless, background=args.background)
        # Each search and each job gets its own tab, closed when it's done. This blank one just keeps the browser open.
        base = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await close_tabs(ctx, base)      # anything restored from last time
        await base.goto("about:blank")

        # 1) Collect job URLs: extra jobs from the free job APIs first (no login, least likely to block)
        boards: List[List[str]] = []
        if args.queue_file:
            boards.append(json.loads(Path(args.queue_file).read_text(encoding="utf-8")))
        failures: Dict[str, int] = {}
        if not explicit:
            for site in sites:
                if cooling(state, site.name):
                    print(f"[{site.name}] resting after a bot check until {state[site.name]}")
                    continue
                if not hold_board(site.name):
                    print(f"[{site.name}] another run is using this board, so I'm leaving it to that one")
                    continue
                # Remote searches come first, so remote jobs use up the run's limit first.
                # Stop once there's plenty: every extra search risks a bot check.
                enough = min(budget * 4, MAX_COLLECT)
                collected = 0
                found_here: List[str] = []
                boards.append(found_here)
                for remote_only, kw in [(m, k) for m in modes for k in keywords_list]:
                    if collected >= enough or site.name in blocked_now:
                        break
                    search_key = f"{site.name}|{kw}|{location}|{remote_only}"
                    found = cached_search(search_key)
                    read = cached_pages(search_key)
                    fresh = [u for u in found or [] if u not in done_urls]
                    if found is not None and (len(fresh) >= FEW_NEW or read >= MAX_SEARCH_PAGES):
                        # searched recently, with jobs still to check: the same results, without asking the site again
                        print(f"[{site.name}] '{kw}'{' (remote)' if remote_only else ''}: {len(found)} job(s) from the last search")
                        found_here += found
                        collected += len(fresh)
                        continue
                    if found is not None:
                        # Everything from the last search was already checked: read on to the next result pages
                        # instead of handing back the same list (gentle: only the pages not read yet).
                        try:
                            page = await ctx.new_page()
                            more = await site.collect(page, kw, location, limit=min(budget * 3, MAX_COLLECT), remote_only=remote_only,
                                                      max_pages=min(read + DEEPER_PAGES, MAX_SEARCH_PAGES), start_page=read + 1)
                            remember_search(search_key, list(dict.fromkeys(found + more)), min(read + DEEPER_PAGES, MAX_SEARCH_PAGES), keep_time=True)
                            print(f"[{site.name}] '{kw}'{' (remote)' if remote_only else ''}: read on to page {min(read + DEEPER_PAGES, MAX_SEARCH_PAGES)}, "
                                  f"{len([u for u in more if u not in found])} more job(s)")
                            found_here += found + more
                            collected += len([u for u in found + more if u not in done_urls])
                        except SiteBlocked as e:
                            print(f"[{site.name}] {e}")
                            rest(state, site.name)
                            blocked_now.append(site.name)
                        except Exception as e:
                            print(f"[{site.name}] search failed: {e}")
                            found_here += found
                        finally:
                            await close_tabs(ctx, base)
                        continue
                    try:
                        page = await ctx.new_page()
                        found = await site.collect(page, kw, location, limit=min(budget * 3, MAX_COLLECT), remote_only=remote_only, max_pages=ACCOUNT_SEARCH_PAGES)
                        remember_search(search_key, found, ACCOUNT_SEARCH_PAGES)
                        print(f"[{site.name}] '{kw}'{' (remote)' if remote_only else ''}: {len(found)} job(s) found")
                        found_here += found
                        collected += len([u for u in found if u not in done_urls])
                    except SiteBlocked as e:
                        print(f"[{site.name}] {e}")
                        rest(state, site.name)
                        blocked_now.append(site.name)  # don't keep hitting a site that's blocking us
                    except Exception as e:
                        print(f"[{site.name}] search failed: {e}")
                        failures[site.name] = failures.get(site.name, 0) + 1
                        if failures[site.name] >= SEARCH_FAILURES_BEFORE_SKIP:
                            print(f"BOARD-SKIPPED {site.name} its searches keep failing ({str(e).splitlines()[0][:120]})", flush=True)
                            blocked_now.append(site.name)
                    finally:
                        await close_tabs(ctx, base)
        lined_up = [u for u in round_robin([[u for u in b if u not in done_urls] for b in boards]) if u not in explicit]
        queue, left_out, resting = sort_out(lined_up, held, state, blocked_now, job_sites_allowed)
        queue = explicit + queue
        if not args.recommend:
            for url in left_out.get("held", []):
                (status, reason, questions), last = held[url]
                write_log({"time": datetime.now().isoformat(timespec="seconds"), "site": last.get("site", ""), "status": status, "reason": reason,
                           "title": last.get("title", ""), "company": last.get("company", ""), "url": url, "unanswered": " | ".join(questions),
                           "setup": last.get("setup", ""), "location": last.get("location", "")})
        for line in left_out_lines(lined_up, left_out, held, resting):
            print(line, flush=True)
        if not queue:
            print("No new jobs to apply to.")
            print("SITE-STATUS " + json.dumps({"blocked": list(dict.fromkeys(blocked_now + resting))}))
            await ctx.close()
            return

        # Printed so a long search doesn't look stuck. Only jobs it will really open count.
        print(f"QUEUE {len(queue)}", flush=True)
        # 2) Apply: a few jobs at once, each in its own tab. Boards get only a few at a time, because a burst is what sets off bot checks.
        sent = 0
        applied_to: Dict[str, int] = {}
        refused_in_a_row: Dict[str, int] = {}
        no_login: List[str] = []

        def signed_out(board: str) -> None:
            """Tell the user how to sign in again. The board is skipped for the rest of this run."""
            if board not in no_login:
                no_login.append(board)
                print(f"LOGIN-NEEDED {board}", flush=True)
        # Jobs sent in earlier runs count too, so an ad posted again doesn't get a second application.
        seen_jobs: set = {(company_key(r.get("company", "")), title_key(r.get("title", ""))) for r in history if r.get("status") == "submitted"}
        try:
            known_locations = json.loads((config.DATA_DIR / "known_locations.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            known_locations = {}
        max_tabs = max(1, int(limits.get("tabs") or 1))
        tabs_per_site = max(1, int(limits.get("tabs_per_site") or max_tabs))
        tabs_per_account_board = max(1, min(tabs_per_site, int(limits.get("tabs_per_account_board") or tabs_per_site)))
        gates: Dict[str, asyncio.Lock] = {}
        last_opened: Dict[str, float] = {}

        async def wait_turn(key: str) -> None:
            """A short gap between job pages on boards that use your account, so it reads like one person, not a burst."""
            if key not in BY_NAME:
                return
            async with gates.setdefault(key, asyncio.Lock()):
                wait = last_opened.get(key, 0.0) + BOARD_GAP_SECONDS - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                last_opened[key] = time.monotonic()

        async def apply_to(i: int, url: str, site, key: str) -> None:
            nonlocal sent
            row = {"time": datetime.now().isoformat(timespec="seconds"), "site": site.name, "url": url}
            own_tabs: list = []
            claimed = None
            page = work = None
            tried_form = False
            heading: List[str] = []
            url_claimed = False
            try:
                # Another run side by side may have this link open already: check before opening it, not after.
                if not netguard.url_is_safe(url):
                    row.update(status="filtered", reason="the link isn't a public website (it points at this computer or a home network)")
                    raise _Done
                if not args.recommend:
                    if not claim_job(url, {}):
                        row.update(status="filtered", reason="another run is already handling this job")
                        raise _Done
                    url_claimed = True
                await wait_turn(key)
                page = work = await ctx.new_page()
                watch_tabs(page, own_tabs)
                await page.goto(url, wait_until="domcontentloaded")
                await asyncio.sleep(2.5)
                await check_blocked(page, site.name)
                job = await site.job_info(page)
                job["location"] = job.get("location") or known_locations.get(url, "")     # some forms don't show one, but the job list had it
                row.update(title=job["title"], company=job["company"], location=job.get("location", ""), setup=filters.detect_setup(job) or "On-site")
                heading = [f"\n[{i + 1}/{len(queue)}] {site.name}: {job['title']} - {job['company']}",
                           f"  where: {' · '.join(x for x in (row['setup'], ' '.join(row['location'].split())) if x)}"]
                why_not = None if url in explicit else (filters.rejects(job, search) or too_many(job, applied_to, seen_jobs, limits.get("max_per_company", MAX_PER_COMPANY)))
                seen_jobs.add((company_key(job.get("company", "")), title_key(job.get("title", ""))))
                if why_not:
                    row.update(status="filtered", reason=why_not)
                elif args.recommend:
                    print("\n".join(heading))
                    print("RECOMMEND " + json.dumps(job_summary(job), ensure_ascii=False), flush=True)
                    save_leads(job)
                    applied_to[company_key(job.get("company", ""))] = applied_to.get(company_key(job.get("company", "")), 0) + 1
                    sent += 1
                    await close_own(own_tabs)
                    await asyncio.sleep(random.uniform(3, 8))
                    return
                elif not claim_job(url, job, url_claimed):
                    row.update(status="filtered", reason="another run is already handling this job")
                else:
                    claimed = job
                    save_leads(job)
                    opened = await site.open_apply(page)
                    if isinstance(opened, str):
                        # "Not found" may just mean the site changed its layout, so it stays
                        # retryable. A job that truly goes elsewhere is never revisited.
                        if "login" in opened:     # not this job's fault: stop trying this site until you sign in
                            row.update(status="needs_login", reason=opened)
                            signed_out(key)
                        else:
                            row.update(status="failed" if "found" in opened else "skipped", reason=opened)
                            if "ID Proof" in opened:
                                no_login.append(key)     # every job there will say the same until the account changes
                    else:
                        tried_form = True
                        work = opened or page
                        result = await run_application(work, profile, memory, job, dry_run=args.dry_run)
                        row.update(status=result.status, reason=result.reason, unanswered=" | ".join(result.unanswered))
                        # A test counts forms it finished, so it stops at the same limit as a real run.
                        if result.status == "submitted" or (args.dry_run and result.status == "ready"):
                            sent += 1
                            refused_in_a_row[key] = 0
                            applied_to[company_key(job.get("company", ""))] = applied_to.get(company_key(job.get("company", "")), 0) + 1
                        elif result.status == "failed" and BOARD_REFUSED in (result.reason or ""):
                            # The board itself turned the submit down. A few in a row means it's refusing this account
                            # for now (JobStreet: about 75 applications in 24 hours), so stop instead of burning the queue.
                            refused_in_a_row[key] = refused_in_a_row.get(key, 0) + 1
                            if refused_in_a_row[key] >= REFUSALS_BEFORE_REST and key not in blocked_now:
                                rest(state, key, why="limit")
                                blocked_now.append(key)
                        elif result.status == "blocked":
                            rest(state, key)
                            blocked_now.append(key)
                        elif result.status == "needs_login":
                            signed_out(key)
            except _Done:
                pass
            except SiteBlocked as e:
                row.update(status="blocked", reason=str(e))
                rest(state, key)
                blocked_now.append(key)
            except Exception as e:
                row.update(status="failed", reason=plain_error(e))
            if work is not None and (args.debug or row.get("status") in ("failed",)):
                shot = config.SCREENSHOT_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{site.name}.png"
                try:
                    await work.screenshot(path=str(shot), full_page=True)
                    row["reason"] = f"{row.get('reason', '')} (screenshot: {shot.name})"
                except Exception:
                    pass
            await close_own(own_tabs)
            if (claimed is not None or url_claimed) and row.get("status") != "submitted":
                release_job(url, claimed or {})
            if args.dry_run and row.get("status") == "ready":
                row["status"] = "dry-run"
            write_log(row)
            # Printed together with no pause, so lines from jobs running side by side can't mix.
            # The info line carries the pieces for a per-job summary (title, company, setup, location; never the link).
            info = {k: " ".join(str(row.get(k) or "").split()) for k in ("title", "company", "setup", "location")}
            lines = heading + ["  info: " + json.dumps(info, ensure_ascii=False), f"  -> {row['status'].upper()}: {row.get('reason', '')}"]
            if row.get("unanswered"):
                lines.append(f"     unanswered: {row['unanswered']}")
            print("\n".join(lines), flush=True)
            if sent < budget:
                lo, hi = limits["delay_seconds"] if tried_form else (3, 8)
                await asyncio.sleep(random.uniform(lo, hi))

        waiting = list(enumerate(queue))
        running: Dict[asyncio.Task, str] = {}
        while True:
            state.update(load_state())     # another run may have hit a bot check
            keep_boards()
            for item in list(waiting):
                if len(running) >= max_tabs or sent + len(running) >= budget:
                    break
                i, url = item
                site = site_for(url)
                if not site:
                    print(f"Skipping unsupported site: {url}")
                    waiting.remove(item)
                    continue
                if site.name in BY_NAME and not job_sites_allowed:
                    print(f"Skipping {site.name}: signed-in sites are opt-in and are not enabled for this run")
                    waiting.remove(item)
                    continue
                key = block_key(site, url)
                if url not in explicit and (key in blocked_now or key in no_login or cooling(state, key)):
                    waiting.remove(item)
                    continue       # retried on a later run, once the site has rested
                if site.name in BY_NAME and not hold_board(site.name):
                    print(f"Skipping {site.name}: another run is using it")
                    waiting.remove(item)
                    continue
                if sum(1 for k in running.values() if k == key) >= (tabs_per_account_board if key in BY_NAME else tabs_per_site):
                    continue       # this board is busy, so give another board a turn
                waiting.remove(item)
                running[asyncio.create_task(apply_to(i, url, site, key))] = key
            if not running:
                break
            finished, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in finished:
                running.pop(task)
                if task.exception():
                    print(f"A job stopped unexpectedly: {task.exception()}")

        await ctx.close()
    release_boards()
    print("SITE-STATUS " + json.dumps({"blocked": list(dict.fromkeys(blocked_now + resting))}))
    print(f"\nDone. Submitted {sent} application(s). Full log: {config.LOG_PATH}")


def cmd_log(args):
    rows = read_log()[-args.n:]
    if not rows:
        print("No applications logged yet.")
    for r in rows:
        print(f"{r['time']}  {r['status']:<9} {r['site']:<9} {r['title'][:45]:<45}  {r['company'][:25]:<25} {r['reason'][:60]}")


def main():
    p = argparse.ArgumentParser(prog="python -m app.engine", description="Job-application engine: fills and submits forms on supported career sites")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="check your profile for missing fields")
    a = sub.add_parser("apply", help="search and apply")
    a.add_argument("--url", action="append", help="apply to this job URL (repeatable); skips searching")
    a.add_argument("--site", action="append", choices=list(BY_NAME), help="limit to these sites")
    a.add_argument("--max", type=int, help="max applications this run")
    a.add_argument("--dry-run", action="store_true", help="fill forms but do NOT submit")
    a.add_argument("--headless", action="store_true", help="hide the browser window")
    a.add_argument("--background", action="store_true", help="keep the browser window off-screen")
    a.add_argument("--recommend", action="store_true", help="list jobs that fit, applying to nothing")
    a.add_argument("--queue-file", help="JSON list of extra job URLs to try")
    a.add_argument("--debug", action="store_true", help="save a screenshot for every job")
    lg = sub.add_parser("log", help="show recent results")
    lg.add_argument("-n", type=int, default=25)
    args = p.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    for stream in (sys.stdout, sys.stderr):      # job titles can contain any character
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        if args.cmd == "check":
            cmd_check(args)
        elif args.cmd == "apply":
            from app.engine import hidden_desktop
            if hidden_desktop.wanted(args.background, args.headless):
                code = hidden_desktop.relaunch(sys.argv[1:])
                if code is not None:
                    sys.exit(code)
            asyncio.run(cmd_apply(args))
        elif args.cmd == "log":
            cmd_log(args)
    except config.ProfileError as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
