"""
Tailscale lets a phone reach the panel from any network. The phone talks straight
to the panel's own port over the tailnet, where it still has to sign in and still
counts as another device. (Not `tailscale serve`: it proxies from localhost, which
the panel would take for this PC.)
"""
import json
import os
import shutil
import subprocess
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Seconds connect() gives Tailscale to come up, and to be signed in to on a first run.
CONNECT_WAIT = 30
SIGN_IN = "Sign in to Tailscale from its tray icon."
NOT_CONNECTED = "Tailscale isn't connected."


def program(name):
    """A Tailscale program, from the PATH or where the Windows installer puts it."""
    found = shutil.which(name)
    if found:
        return found
    path = os.path.join(os.getenv("ProgramFiles", ""), "Tailscale", f"{name}.exe")
    return path if os.path.exists(path) else None


def status():
    """`tailscale status --json`, or None if it's not installed or its service isn't running."""
    cli = program("tailscale")
    if not cli:
        return None
    try:
        out = subprocess.run([cli, "status", "--json"], capture_output=True, text=True, encoding="utf-8",
                             timeout=5, creationflags=NO_WINDOW).stdout
        return json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def reach(port):
    """(the panel's address on the tailnet, what's in the way), both None if Tailscale isn't installed."""
    if not program("tailscale"):
        return None, None
    state = status() or {}
    backend = state.get("BackendState")
    ipv4 = next((ip for ip in state.get("TailscaleIPs") or [] if "." in ip), None)
    if backend == "Running" and ipv4:
        return f"http://{ipv4}:{port}", None
    return None, SIGN_IN if backend in ("NeedsLogin", "NeedsMachineAuth") else NOT_CONNECTED


# The page's address on the tailnet, as last asked: (when, by which reach, answer). Every page load ran `tailscale status`,
# a program of its own, about 50 ms.
PAGE_FRESH = 30
_page = {"at": 0.0, "key": None, "found": None}


def reach_soon(port):
    """reach(port), asked again at most every PAGE_FRESH seconds: for drawing the page, not for waiting on Tailscale."""
    key = (port, reach)  # reach too: one put in its place (a test's) is asked afresh, not answered with the last one's
    if _page["key"] == key and time.monotonic() - _page["at"] < PAGE_FRESH:
        return _page["found"]
    found = reach(port)
    _page.update(at=time.monotonic(), key=key, found=found)
    return found


def start_tray():
    """On Windows the connection only lasts while the tray app is open, and a user can quit it."""
    app = program("tailscale-ipn")
    if os.name != "nt" or not app:
        return
    running = subprocess.run(["tasklist", "/FI", "IMAGENAME eq tailscale-ipn.exe", "/NH"],
                             capture_output=True, text=True, creationflags=NO_WINDOW).stdout
    if "tailscale-ipn.exe" not in running.lower():
        # Detached: it stays up, and closable from its icon, after Shut down stops the server.
        subprocess.Popen([app], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def connect(port):
    """Starts Tailscale if it's installed and waits for it to come up. Returns the same as reach()."""
    cli = program("tailscale")
    if not cli:
        return None, None
    start_tray()
    asked = False
    deadline = time.time() + CONNECT_WAIT
    while True:
        url, problem = reach(port)
        if url or time.time() > deadline:
            return url, problem
        if not asked and (status() or {}).get("BackendState") == "Stopped":
            asked = True
            # No flags on purpose: a bare `up` just reconnects, while any flag makes it
            # compare every setting against the current ones and refuse if they differ.
            try:
                subprocess.run([cli, "up"], capture_output=True, timeout=CONNECT_WAIT, creationflags=NO_WINDOW)
            except (OSError, subprocess.SubprocessError):
                pass
        time.sleep(1)


# What `tailscale cert` says when the tailnet hasn't turned HTTPS on, and what to do about it.
HTTPS_OFF = ("Turn on MagicDNS and HTTPS Certificates in Tailscale's admin console (DNS page), "
             "then restart the panel.")
CERT_WAIT = 120


def dns_name():
    """This PC's name on the tailnet (pc.tailnet-name.ts.net), or None without MagicDNS or a connection."""
    name = ((status() or {}).get("Self") or {}).get("DNSName") or ""
    return name.rstrip(".") or None


def cert(name, cert_file, key_file):
    """
    Gets (or renews, when it's near its end) the tailnet's own HTTPS certificate for this PC, from Let's Encrypt
    through Tailscale. None when it's done, else what went wrong. A certificate names the PC publicly (Certificate
    Transparency logs); turning HTTPS on in the admin console is where the tailnet agreed to that.
    """
    cli = program("tailscale")
    if not cli:
        return NOT_CONNECTED
    try:
        done = subprocess.run([cli, "cert", "--cert-file", cert_file, "--key-file", key_file, name],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=CERT_WAIT, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as error:
        return f"Tailscale couldn't make an HTTPS certificate: {error}"
    if done.returncode == 0 and os.path.exists(cert_file) and os.path.exists(key_file):
        return None
    said = " ".join((done.stderr or done.stdout or "").split())[:300]
    if "not enabled" in said.lower() or "does not support" in said.lower() or "https" in said.lower() and "disabled" in said.lower():
        return HTTPS_OFF
    return f"Tailscale couldn't make an HTTPS certificate: {said or 'it gave no reason'}"
