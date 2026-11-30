"""
The panel's own log, a file a day (logs/webapp-2026-11-21.log), kept DAYS days: it was one file that only ever grew
(over 10 MB). The launcher (start_webapp.pyw) and a restart (server.RESPAWN_CODE) start the server writing to today's,
and the server moves on to the next day's at midnight (server.follow_day_log).
"""
import os
import time
from datetime import datetime

DAYS = 7
PREFIX = "webapp-"
# Set for a server started writing here, so it knows to move on each day; a server in a console keeps its console.
ENV = "GEN_CENTER_DAY_LOG"


def today(logs_dir, now=None):
    """Today's file."""
    return os.path.join(logs_dir, f"{PREFIX}{datetime.fromtimestamp(now or time.time()):%Y-%m-%d}.log")


def prune(logs_dir, now=None):
    """Removes the days older than DAYS (by when each was last written). The single log from before is dated first."""
    old = os.path.join(logs_dir, "webapp.log")
    for path in (old, old + ".1"):
        try:
            if os.path.exists(path):
                day = datetime.fromtimestamp(os.path.getmtime(path))
                os.replace(path, os.path.join(logs_dir, f"{PREFIX}{day:%Y-%m-%d}-before{'-1' if path.endswith('.1') else ''}.log"))
        except OSError:
            pass  # Still written to (an older server): next time
    cutoff = (now or time.time()) - DAYS * 24 * 3600
    try:
        names = os.listdir(logs_dir)
    except OSError:
        return
    for name in names:
        if name.startswith(PREFIX) and name.endswith(".log"):
            path = os.path.join(logs_dir, name)
            try:
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
            except OSError:
                pass  # In use (a ComfyUI started days ago still writes to it): next time
