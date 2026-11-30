"""
Settings, General's Development, from any device signed in (the phone app too): gen-center opened in VS Code
on this PC. Its Claude Code sessions have Remote Control on, so they're picked up in the Claude app's Code tab (or at
claude.ai/code) with nothing more started here.

Opening it again is harmless: VS Code brings the project's window to the front where it's open already, and opens it
in a window of its own where VS Code is open on something else.
"""
import json
import os
import shutil
import subprocess

import psutil

from core.paths import PROJECT_ROOT

# Claude Code writes a small record for each session it has open, named by its process id; one with Remote Control on
# carries a bridgeSessionId. Its own format, not a promise: anything unreadable there counts as no session.
CLAUDE_SESSIONS = os.path.join(os.path.expanduser("~"), ".claude", "sessions")

DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def vscode_program():
    """VS Code's own program (Code.exe), from the `code` command on the PATH or where its installers put it; else None.
    The program, not code.cmd: that would flash a console window first."""
    command = shutil.which("code")
    candidates = [os.path.join(os.path.dirname(os.path.dirname(command)), "Code.exe")] if command else []
    candidates += [os.path.join(os.getenv("LOCALAPPDATA", ""), "Programs", "Microsoft VS Code", "Code.exe"),
                   os.path.join(os.getenv("ProgramFiles", ""), "Microsoft VS Code", "Code.exe")]
    return next((path for path in candidates if os.path.isfile(path)), None)


def available():
    """Whether the panel can start development here: Windows, with VS Code installed."""
    return os.name == "nt" and vscode_program() is not None


def vscode_running():
    """Whether VS Code is open at all (on this project or another: its windows don't say which from outside)."""
    for process in psutil.process_iter(["name"]):
        try:
            if (process.info["name"] or "").lower() == "code.exe":
                return True
        except (psutil.Error, TypeError):
            continue
    return False


def _same_folder(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def claude_sessions():
    """The Claude Code sessions open on gen-center now, and how many of those have Remote Control on."""
    open_here = remote = 0
    try:
        names = [name for name in os.listdir(CLAUDE_SESSIONS) if name.endswith(".json")]
    except OSError:
        return {"claude": 0, "remote": 0}
    for name in names:
        try:
            with open(os.path.join(CLAUDE_SESSIONS, name), encoding="utf-8") as f:
                record = json.load(f)
            alive = isinstance(record.get("pid"), int) and psutil.pid_exists(record["pid"])
        except (OSError, ValueError, AttributeError, psutil.Error):
            continue
        if alive and _same_folder(str(record.get("cwd") or ""), PROJECT_ROOT):
            open_here += 1
            remote += bool(record.get("bridgeSessionId"))
    return {"claude": open_here, "remote": remote}


def status():
    return {"vscode": vscode_running(), **claude_sessions()}


def start():
    """gen-center opened in VS Code (or its window brought forward). Returns status(), with "error" if it couldn't be."""
    program = vscode_program()
    if not program:
        return {**status(), "error": "VS Code isn't installed on this PC."}
    try:
        subprocess.Popen([program, PROJECT_ROOT], cwd=PROJECT_ROOT, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=DETACHED)
    except OSError as e:
        return {**status(), "error": f"VS Code didn't open: {e}"}
    return {**status(), "vscode": True}  # Just started: its process may not show yet
