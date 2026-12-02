"""Run the application browser on a hidden Windows desktop (optional, Windows only).

Why: a headed browser (needed by a few sign-in sites) would otherwise pop windows over whatever the user is doing.

How: a separate Win32 desktop (CreateDesktop, the same mechanism as the lock screen). Its windows are never drawn on
the visible screen and can never take focus. `python -m app.engine --background` starts itself again there.
Playwright's node and the browser inherit that desktop. Pages render as usual (headed, not headless).

Off by default on other systems. AUTOAPPLY_HIDDEN_DESKTOP=off turns it off on Windows too. If anything fails, the
run continues normally.
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
from ctypes import byref, wintypes
from typing import List, Optional

log = logging.getLogger("agent")
DESKTOP = "AutoApplyHidden"
CHILD_ENV = "AUTOAPPLY_ON_HIDDEN_DESKTOP"     # set in the restarted process, so it doesn't restart again


class _SI(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class _PI(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


class _JOBINFO(ctypes.Structure):      # JOBOBJECT_EXTENDED_LIMIT_INFORMATION (64-bit layout via ctypes)
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
                ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def wanted(background: bool, headless: bool) -> bool:
    """Restart on the hidden desktop? Only for headed background runs on Windows."""
    if os.name != "nt" or not background or headless:
        return False
    if os.environ.get(CHILD_ENV) or os.getenv("AUTOAPPLY_HIDDEN_DESKTOP", "on").lower() == "off":
        return False
    return True


def relaunch(argv: List[str]) -> Optional[int]:
    """Start `python -m app.engine <argv>` on the hidden desktop, wait for it, return its exit code.
    None = couldn't (the caller then runs here, the old way). Output goes straight to this process's stdout, so
    The progress lines are unchanged. If this process is killed, the job object ends the restarted one too."""
    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    u.CreateDesktopW.restype = wintypes.HANDLE
    u.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD,
                                 wintypes.DWORD, ctypes.c_void_p]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.GetStdHandle.restype = wintypes.HANDLE
    desk = u.CreateDesktopW(DESKTOP, None, None, 0, 0x10000000, None)      # GENERIC_ALL; opens it if it exists
    if not desk:
        log.info(f"hidden desktop not available (error {ctypes.get_last_error()}); using the Agents desktop")
        return None
    job = None
    pi = _PI()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        si = _SI()
        si.cb = ctypes.sizeof(si)
        si.lpDesktop = "WinSta0\\" + DESKTOP
        si.dwFlags = 0x100                                                   # STARTF_USESTDHANDLES
        handles = [k.GetStdHandle(n) for n in (-10, -11, -12)]
        for h in handles:
            if h and h != wintypes.HANDLE(-1).value:
                k.SetHandleInformation(wintypes.HANDLE(h), 1, 1)            # HANDLE_FLAG_INHERIT
        si.hStdInput, si.hStdOutput, si.hStdError = handles
        cmd = subprocess.list2cmdline([sys.executable, "-m", "app.engine", *argv])
        os.environ[CHILD_ENV] = "1"
        try:
            ok = k.CreateProcessW(None, ctypes.create_unicode_buffer(cmd), None, None, True,
                                  0x08000000 | 0x4, None, None, byref(si), byref(pi))  # NO_WINDOW | SUSPENDED
        finally:
            os.environ.pop(CHILD_ENV, None)
        if not ok:
            log.info(f"couldn't start on the hidden desktop (error {ctypes.get_last_error()}); using the Agents desktop")
            return None
        job = k.CreateJobObjectW(None, None)
        if job:
            info = _JOBINFO()
            info.LimitFlags = 0x2000                                          # KILL_ON_JOB_CLOSE
            k.SetInformationJobObject(wintypes.HANDLE(job), 9, byref(info), ctypes.sizeof(info))
            k.AssignProcessToJobObject(wintypes.HANDLE(job), pi.hProcess)    # if this fails, taskkill /T still works
        k.ResumeThread(pi.hThread)
        k.WaitForSingleObject(pi.hProcess, 0xFFFFFFFF)
        code = wintypes.DWORD()
        k.GetExitCodeProcess(pi.hProcess, byref(code))
        return code.value
    finally:
        for h in (pi.hThread, pi.hProcess, job):
            if h:
                k.CloseHandle(wintypes.HANDLE(h))
        u.CloseDesktop(wintypes.HANDLE(desk))
