"""Vercel entry point: serves Varity's FastAPI app (backend/signals) and its frontend."""
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "backend" / "signals"), str(ROOT)]

# Vercel can write only to the temp folder, so the SQLite file lives there.
# shortcut: /tmp is per instance, so saved profiles can vanish between cold starts; use DATABASE_URL (Postgres) for real accounts.
_db = Path(tempfile.gettempdir()) / "trendsignal.db"
_seed = ROOT / "backend" / "signals" / "data" / "trendsignal.db"
if not _db.exists() and _seed.exists():
    shutil.copy(_seed, _db)
os.environ.setdefault("TRENDSIGNAL_DB", str(_db))
os.environ.setdefault("TRENDSIGNAL_SCHEDULER", "0")
os.environ.setdefault("TRENDSIGNAL_DOTENV", "0")
os.environ.setdefault("VERITY_STORE", "local")

from trendsignal.web.app import create_app  # noqa: E402

app = create_app()
