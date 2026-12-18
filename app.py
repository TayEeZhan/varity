"""Vercel entry point. Vercel loads the FastAPI object `app` from this file.

The web app lives in backend/signals (packages trendsignal, advisor, intake, proof) and the
data engine in engine/ at the repo root. Both folders go on sys.path here, as
`cd backend/signals && python -m trendsignal serve` does it locally.

On Vercel only /tmp can be written, so the SQLite file of the Signals pipeline goes there.
The accounts use Supabase Postgres (DATABASE_URL) and the shared snapshots use Supabase
Storage (VERITY_STORE=supabase). See tasks/plan-vercel-supabase.md.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for folder in (ROOT / "backend" / "signals", ROOT):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

if os.environ.get("VERCEL"):
    os.environ.setdefault("TRENDSIGNAL_DB", "/tmp/trendsignal.db")
    os.environ.setdefault("TRENDSIGNAL_FRONTEND_DIR", str(ROOT / "frontend"))
    os.environ.setdefault("VERITY_RUNTIME_DIR", "/tmp/verity_data")
    os.environ.setdefault("VERITY_LIVE_DIR", "/tmp/verity_live")

from trendsignal.web.app import create_app  # noqa: E402

app = create_app()
