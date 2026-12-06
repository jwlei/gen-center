import os

from core.paths import DATA_ROOT, PROJECT_ROOT  # noqa: F401

# One folder per run: its songs and run.json (pipelines/music/songs.py).
OUTPUT_DIR = os.path.join(DATA_ROOT, "output", "music")
