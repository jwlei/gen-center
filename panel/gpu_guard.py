"""Recover Afterburner's fan control once per GPU heat event, as Settings' GPU heat guard says."""
import os
import subprocess
import threading
import time

import psutil


# The defaults, as it ran before it was a setting (panel/settings.py keeps the chosen ones).
RESTART_ABOVE = 78
REARM_AT = 75
PROFILE = 3
# The profile while a run generates; PROFILE again once it has been done for IDLE_AFTER seconds, so the queue's next
# job, which starts within a second or two, doesn't switch it back and forth.
PROFILE_GENERATING = 4
IDLE_AFTER = 20
# Afterburner needs administrator rights and the panel has none: scripts/afterburner_profiles.ps1 makes one task per
# profile that runs it with them, without asking. Started while it runs, it hands the profile to the running one.
PROFILE_TASK = r"gen-center\Afterburner Profile{}"
SETUP_SCRIPT = r"scripts\afterburner_profiles.ps1"
ELEVATION_REQUIRED = 740
# One restart at a time: Settings' Restart Afterburner and a heat event could otherwise start two.
_restarting = threading.Lock()
# Found not running with the guard on, it's started, but tried at most once a minute: one that won't start isn't
# tried every few seconds.
START_EVERY = 60
# Whether it was running at the guard's last check, for Settings (None: not looked yet, or not on Windows), and the
# profile the panel last gave it: Afterburner doesn't say which it has, so None when it was started another way.
state = {"running": None, "profile": None}


class Busy(RuntimeError):
    """MSI Afterburner is already being restarted."""


def profile_argument(profile):
    """Afterburner's command line switch that applies one of its five saved profiles."""
    return f"-Profile{int(profile)}"


def restart_afterburner(profile=PROFILE):
    """Closes this user's MSI Afterburner and starts it again with that profile (1-5). Raises Busy, RuntimeError, OSError."""
    if not _restarting.acquire(blocking=False):
        raise Busy("MSI Afterburner is already restarting.")
    try:
        state["profile"] = profile if _restart(profile_argument(profile)) else None
    finally:
        _restarting.release()


def _gone(process):
    """Whether this Afterburner has exited, asked in ways it allows."""
    try:
        return not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True
    except psutil.AccessDenied:
        return not psutil.pid_exists(process.pid)


def _afterburners():
    """This user's running MSI Afterburners."""
    owner = psutil.Process().username()
    return [process for process in psutil.process_iter(["name", "username", "exe"])
            if (process.info["name"] or "").lower() == "msiafterburner.exe" and process.info["username"] == owner]


def afterburner_running():
    return any(not _gone(process) for process in _afterburners())


def start_afterburner(profile=PROFILE):
    """Starts MSI Afterburner with that profile if it isn't running, never asking for administrator rights. Returns
    whether it started it. Raises Busy (a restart going), RuntimeError, OSError."""
    if not _restarting.acquire(blocking=False):
        raise Busy("MSI Afterburner is already restarting.")
    try:
        if afterburner_running():
            return False
        state["profile"] = profile if _restart(profile_argument(profile), ask=False) else None
        return True
    finally:
        _restarting.release()


def _start_task(name="MSIAfterburner"):
    """Runs a scheduled task: by default Afterburner's own start-at-logon one, which runs it with administrator rights
    without asking. Whether it ran (False when there is no such task)."""
    try:
        done = subprocess.run(["schtasks", "/run", "/tn", name], capture_output=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def apply_profile(profile):
    """
    Applies one of Afterburner's saved profiles (1-5) to the running Afterburner, without restarting it and without
    asking for administrator rights: through its task (SETUP_SCRIPT), else directly, which works only in a panel that
    has them. Raises RuntimeError, OSError.
    """
    if _start_task(PROFILE_TASK.format(int(profile))):
        state["profile"] = profile
        return
    executable = _executable(_afterburners())
    try:
        subprocess.Popen([executable, profile_argument(profile)], cwd=os.path.dirname(executable),
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as error:
        if getattr(error, "winerror", None) != ELEVATION_REQUIRED:
            raise
        raise RuntimeError(f"switching Afterburner's profile needs administrator rights. Run {SETUP_SCRIPT} once, "
                           "as administrator, and it switches without asking from then on.") from error
    state["profile"] = profile


def _executable(processes):
    """MSIAfterburner.exe: the running one's, else Program Files'. Raises RuntimeError."""
    executable = next((process.info["exe"] for process in processes if process.info["exe"]), None)
    if not executable:
        executable = next((os.path.join(root, "MSI Afterburner", "MSIAfterburner.exe")
                           for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"))
                           if root and os.path.isfile(os.path.join(root, "MSI Afterburner", "MSIAfterburner.exe"))), None)
    if not executable:
        raise RuntimeError("MSI Afterburner was not found. Start it once or install it in Program Files.")
    return executable


def _restart(argument, ask=True):
    """
    Closes this user's Afterburner, if running, and starts it with argument. Needing administrator rights, ask: Windows
    asks for them; else its start-at-logon task starts it (with its start-up profile rather than this one). Returns
    whether it started with argument (False: by that task).
    """
    processes = _afterburners()
    executable = _executable(processes)
    for process in processes:
        try:
            process.terminate()
        except psutil.NoSuchProcess:
            pass
    # Not psutil.wait_procs: Afterburner lets this process close it but not wait on it (AccessDenied), which left it
    # closed and never started again. Whether it's still there can be asked, so that is asked until it's gone.
    deadline = time.monotonic() + 5
    while not all(_gone(process) for process in processes) and time.monotonic() < deadline:
        time.sleep(0.1)
    if not all(_gone(process) for process in processes):
        raise RuntimeError("MSI Afterburner did not exit; another instance was not started.")
    try:
        process = subprocess.Popen([executable, argument], cwd=os.path.dirname(executable),
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as error:
        if getattr(error, "winerror", None) != ELEVATION_REQUIRED:
            raise
        if not ask:
            if _start_task():
                return False
            raise RuntimeError("MSI Afterburner needs administrator rights: start it, or tap Restart Afterburner to be asked for them.") from error
        # Afterburner asks for administrator rights and this process has none: ShellExecute can ask for them.
        import ctypes
        result = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, argument,
                                                     os.path.dirname(executable), 1)
        if result <= 32:
            raise RuntimeError(f"MSI Afterburner needs administrator rights and they were not given (code {result}).") from error
        return True
    try:
        code = process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return True
    raise RuntimeError(f"MSI Afterburner exited immediately (exit {code}). Check its permissions.")


def default_config():
    return {"gpu_guard": True, "gpu_restart_above": RESTART_ABOVE, "gpu_rearm_at": REARM_AT, "gpu_profile": PROFILE,
            "gpu_profile_generating": PROFILE_GENERATING}


class GPUHeatGuard:
    """
    Restarts Afterburner once the GPU is above the restart temperature, then not again until it has cooled down to the
    cool-down temperature. config: the settings, read at every check, so a change in Settings counts at once.
    generating: whether a run is generating, when given: Afterburner then has gpu_profile_generating while it does, and
    gpu_profile otherwise (follow_generation).
    """
    def __init__(self, note, config=default_config, keep=False, generating=None):
        self.armed = True
        self.note = note
        self.config = config
        # keep: also see that Afterburner is running (keep_running), as the panel's monitor does.
        self.keep = keep
        self.tried_start = None
        self.generating = generating
        # The profile this guard last gave Afterburner (None: not known, so the wanted one is applied), and until when
        # a run that has ended still counts as generating (IDLE_AFTER).
        self.applied = None
        self.generating_until = None
        # A profile picked by hand in Settings: kept while the profile wanted is the one wanted then (held), so the
        # guard doesn't switch it straight back; followed again once a run starting or ending changes it.
        self.held = None

    def choose(self, profile):
        """Settings started or restarted Afterburner with this profile, picked by hand: kept until a run starts or ends."""
        self.applied = profile
        self.held = self.wanted_profile(self.config())

    def wanted_profile(self, config):
        """The profile Afterburner should have now: the generating one while a run generates, and for IDLE_AFTER after."""
        if self.generating is None or not config["gpu_guard"]:
            return config["gpu_profile"]
        now = time.monotonic()
        if self.generating():
            self.generating_until = now + IDLE_AFTER
        if self.generating_until is not None and now < self.generating_until:
            return config["gpu_profile_generating"]
        return config["gpu_profile"]

    def follow_generation(self, config):
        """Gives the running Afterburner the wanted profile when it differs from the one last given. A failure is said
        once, not every check: it is counted as given until the wanted profile changes again."""
        if self.generating is None or not config["gpu_guard"]:
            return
        profile = self.wanted_profile(config)
        if self.held is not None:
            if profile == self.held:
                return
            self.held = None
        if profile == self.applied or not state["running"] or _restarting.locked():
            return
        self.applied = profile
        doing = "generating" if profile == config["gpu_profile_generating"] != config["gpu_profile"] else "idle"
        try:
            apply_profile(profile)
        except (OSError, RuntimeError, psutil.Error) as error:
            self.note(f"Could not switch MSI Afterburner to profile {profile}: {error}")
        else:
            self.note(f"MSI Afterburner switched to profile {profile} ({doing}).")

    def back_to_idle(self):
        """As the panel exits: Afterburner given the idle profile, if this guard had given it another."""
        config = self.config()
        if self.generating is None or not config["gpu_guard"] or self.applied in (None, config["gpu_profile"]):
            return
        try:
            apply_profile(config["gpu_profile"])
            self.applied = config["gpu_profile"]
        except (OSError, RuntimeError, psutil.Error) as error:
            self.note(f"Could not switch MSI Afterburner back to profile {config['gpu_profile']}: {error}")

    def keep_running(self, config):
        """Afterburner looked for, for Settings, and with the guard on, started if it isn't running."""
        try:
            running = afterburner_running()
        except psutil.Error:
            return
        state["running"] = running
        if not running:
            state["profile"] = None
        if running or not config["gpu_guard"] or _restarting.locked():
            return
        now = time.monotonic()
        if self.tried_start is not None and now - self.tried_start < START_EVERY:
            return
        self.tried_start = now
        profile = config["gpu_profile"]
        try:
            if start_afterburner(profile):
                self.note(f"MSI Afterburner wasn't running: started it with profile {profile}.")
                state["running"] = True
                # Started by its logon task it has its start-up profile, not necessarily this one: given the wanted
                # one at the next check.
                self.applied = None
        except Busy:
            pass
        except (OSError, RuntimeError, psutil.Error) as error:
            self.note(f"MSI Afterburner isn't running, and could not be started: {error}")

    def check(self, temperature):
        config = self.config()
        if self.keep:
            self.keep_running(config)
        self.follow_generation(config)
        if temperature is None:
            return
        if temperature <= config["gpu_rearm_at"]:
            self.armed = True
        elif temperature > config["gpu_restart_above"] and self.armed and config["gpu_guard"]:
            self.armed = False
            # Mid-run, it comes back with the generating profile, not the idle one; with one picked by hand, that.
            wanted = self.wanted_profile(config)
            profile = self.applied if self.held == wanted and self.applied else wanted
            self.note(f"GPU is {temperature} C: restarting MSI Afterburner with profile {profile}.")
            try:
                restart_afterburner(profile)
            except (OSError, RuntimeError, psutil.Error) as error:
                self.note(f"Could not restart MSI Afterburner: {error}")
            else:
                self.applied = profile
                self.note("MSI Afterburner restarted.")
