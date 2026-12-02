"""Runs the apply engine (`python -m app.engine`) as a subprocess and reads back what it did.

This is the ONLY place that starts the engine. Two rules are enforced here, in one spot:

  * A command that can submit (no --dry-run and no --recommend) is refused unless the caller
    says submitting is allowed (`allow_submit=True`). The approval queue only passes that for
    jobs the user approved; auto mode only passes it while the mode is "auto" and not paused.
  * One engine process at a time, and `stop()` ends it (and its browser) immediately: the Pause switch.

Tests replace `_spawn` so no process, browser or network is ever started.
"""

import asyncio
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from app.engine import config as engine_config

REPO_ROOT = engine_config.ROOT
RUN_TIMEOUT_MINUTES = 120


class SubmitNotAllowed(RuntimeError):
    """The command could submit an application and the caller did not allow that."""


@dataclass
class EngineRun:
    output: str = ""
    returncode: Optional[int] = None
    timed_out: bool = False
    stopped: bool = False
    command: List[str] = field(default_factory=list)


@dataclass
class EngineReport:
    """What one engine run produced."""
    recommended: List[Dict[str, str]] = field(default_factory=list)   # RECOMMEND lines (--recommend)
    rows: List[Dict[str, str]] = field(default_factory=list)          # applications.csv rows written during the run
    blocked: List[str] = field(default_factory=list)                  # sites resting after a bot check
    login_needed: List[str] = field(default_factory=list)
    ok: bool = True
    tail: str = ""


_current: Dict[str, Any] = {"proc": None, "stopped": False}
_lock: Optional[asyncio.Lock] = None


def _run_lock() -> asyncio.Lock:
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


def is_running() -> bool:
    proc = _current["proc"]
    return proc is not None and proc.returncode is None


# --------------------------------------------------------------------------- command
def engine_python() -> str:
    """The Python that runs the engine: this one (it has Playwright installed alongside the app)."""
    return sys.executable


def engine_command(*, urls: Sequence[str] = (), queue_file: Optional[str] = None, max_apply: Optional[int] = None,
                   dry_run: bool = False, recommend: bool = False, debug: bool = False,
                   headless: bool = True, background: bool = False, python: Optional[str] = None) -> List[str]:
    """Build `python -m app.engine apply ...`. Headless by default."""
    cmd = [python or engine_python(), "-m", "app.engine", "apply"]
    for url in urls:
        cmd += ["--url", url]
    if queue_file:
        cmd += ["--queue-file", queue_file]
    if max_apply is not None:
        cmd += ["--max", str(int(max_apply))]
    if dry_run:
        cmd.append("--dry-run")
    if recommend:
        cmd.append("--recommend")
    if debug:
        cmd.append("--debug")
    if headless:
        cmd.append("--headless")
    elif background:
        cmd.append("--background")
    return cmd


def can_submit(command: Sequence[str]) -> bool:
    """True if running this command could send a real application."""
    return "apply" in command and "--dry-run" not in command and "--recommend" not in command


def engine_env(data_dir: Path, profile_path: Path, browser_dir: Optional[Path] = None) -> Dict[str, str]:
    env = dict(os.environ)
    env["AUTOAPPLY_DATA"] = str(data_dir)
    env["AUTOAPPLY_PROFILE_PATH"] = str(profile_path)
    env["AUTOAPPLY_BROWSER_DIR"] = str(browser_dir or (Path(data_dir) / "browser"))
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def data_dir() -> Path:
    return engine_config.DATA_DIR


def write_profile(profile: Dict[str, Any], folder: Optional[Path] = None) -> Path:
    folder = Path(folder or data_dir())
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "profile.json"
    path.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def write_queue_file(urls: Sequence[str]) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(list(urls), f)
    return f.name


# --------------------------------------------------------------------------- running
async def _spawn(command: List[str], env: Dict[str, str], timeout_minutes: int) -> EngineRun:
    """Start the process and read its output. The single place a subprocess is created (tests replace this)."""
    proc = await asyncio.create_subprocess_exec(
        *command, cwd=str(REPO_ROOT), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _current["proc"], _current["stopped"] = proc, False
    lines: List[str] = []

    async def read():
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            lines.append(raw.decode("utf-8", errors="replace").rstrip())
        await proc.wait()

    timed_out = False
    try:
        await asyncio.wait_for(read(), timeout=timeout_minutes * 60)
    except asyncio.TimeoutError:
        timed_out = True
        _kill_tree(proc.pid)
    finally:
        stopped = _current["stopped"]
        _current["proc"] = None
    return EngineRun(output="\n".join(lines), returncode=proc.returncode, timed_out=timed_out, stopped=stopped,
                     command=command)


def _kill_tree(pid: int) -> None:
    """End the engine and the browser it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def stop() -> bool:
    """Kill switch: end the running engine (and its browser) right now. Applications already sent stay sent."""
    proc = _current["proc"]
    if proc is None or proc.returncode is not None:
        return False
    _current["stopped"] = True
    _kill_tree(proc.pid)
    return True


async def run_engine(command: List[str], env: Dict[str, str], *, allow_submit: bool = False,
                     timeout_minutes: int = RUN_TIMEOUT_MINUTES) -> EngineRun:
    """Run one engine command. Refuses a command that could submit unless allow_submit is True."""
    if can_submit(command) and not allow_submit:
        raise SubmitNotAllowed("refusing to run a command that can submit without explicit approval: " + " ".join(command[3:]))
    async with _run_lock():
        return await _spawn(command, env, timeout_minutes)


# --------------------------------------------------------------------------- results
def read_log(since: str, folder: Optional[Path] = None) -> List[Dict[str, str]]:
    """Rows the engine wrote to applications.csv at or after `since` (ISO time)."""
    path = Path(folder or data_dir()) / "applications.csv"
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r.get("time", "") >= since]


def parse_output(text: str) -> EngineReport:
    """RECOMMEND lines, resting sites and sign-in prompts from the engine's stdout."""
    rep = EngineReport(tail=(text.strip().splitlines() or [""])[-1][:300])
    for m in re.findall(r"^RECOMMEND (\{.*\})$", text, re.M):
        try:
            rep.recommended.append(json.loads(m))
        except ValueError:
            continue
    status = re.search(r"SITE-STATUS (\{.*\})", text)
    if status:
        try:
            rep.blocked = list(json.loads(status.group(1)).get("blocked", []))
        except ValueError:
            pass
    rep.login_needed = re.findall(r"^LOGIN-NEEDED (\S+)", text, re.M)
    return rep


def now_stamp() -> str:
    return datetime.now().isoformat(timespec="seconds")


async def run_and_report(command: List[str], env: Dict[str, str], *, allow_submit: bool = False,
                         folder: Optional[Path] = None) -> EngineReport:
    """Run, then combine stdout and the CSV rows written during the run into one report."""
    start = now_stamp()
    run = await run_engine(command, env, allow_submit=allow_submit)
    rep = parse_output(run.output)
    rep.rows = read_log(start, folder)
    rep.ok = not run.timed_out and not run.stopped and (run.returncode in (0, None))
    if run.timed_out:
        rep.tail = "the run was stopped after too long"
    elif run.stopped:
        rep.tail = "stopped"
    return rep


# --------------------------------------------------------------------------- saved answers
_PATH_LIKE = re.compile(r"(^|\s)[a-z]:[\\/]|\\\\|(^|\s)~[\\/]|\.\.[\\/]|(^|[\\/\s])\.env\b|%[a-z_]+%|[\\/](users|windows|appdata|etc|home)[\\/]|file:", re.I)
MAX_ANSWER = 1500


def safe_answer(answer: Any) -> bool:
    """Answers are words, never paths: a path-like "answer" could make the engine upload a local file."""
    return isinstance(answer, (str, int, float, bool)) and not _PATH_LIKE.search(str(answer)) and len(str(answer)) <= MAX_ANSWER


def _norm(text: str) -> str:   # same normalisation as app/engine/answers.py
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+ ]", " ", (text or "").lower())).strip()


def share_answers(answers: Dict[str, Any], folder: Optional[Path] = None) -> int:
    """Add answers to the engine's answer memory. Returns how many were saved (path-like ones are dropped)."""
    path = Path(folder or data_dir()) / "answers.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    saved = 0
    for q, a in (answers or {}).items():
        if not safe_answer(a) or not str(q).strip():
            continue
        data[_norm(q)] = a
        data.setdefault("_sources", {})[_norm(q)] = "user"      # the user's own answer, not an AI guess
        saved += 1
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return saved


def engine_status() -> Dict[str, Any]:
    """Whether the engine can run here (Playwright installed). The browser always runs headless unless sign-in sites are used."""
    import importlib.util
    if importlib.util.find_spec("playwright") is None:
        return {"available": False, "headless": True,
                "reason": "Playwright isn't installed. Run `pip install -r requirements.txt` then `python -m playwright install chromium` (free)."}
    return {"available": True, "headless": True, "reason": ""}
