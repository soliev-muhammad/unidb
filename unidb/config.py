"""Settings, read from the .env file in the project folder (see .env.example)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_DIR / ".env")


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


# Where the database lives. SQLite file by default; any SQLAlchemy URL works (e.g. PostgreSQL later).
DATABASE_URL = _get("DATABASE_URL") or f"sqlite:///{(PROJECT_DIR / 'data' / 'unidb.sqlite').as_posix()}"

# Admin page
ADMIN_PASSWORD = _get("ADMIN_PASSWORD")
SECRET_KEY = _get("SECRET_KEY")  # signs the login cookie

# Read API: leave empty for an open read API, or set a token the apps must send.
API_TOKEN = _get("API_TOKEN")

# Importers
SCORECARD_API_KEY = _get("SCORECARD_API_KEY")  # free key from https://api.data.gov/signup/
# Wikimedia asks automated tools to say who runs them (an email or a project web page) and blocks
# requests without it: https://meta.wikimedia.org/wiki/User-Agent_policy
CONTACT = _get("UNIDB_CONTACT")
USER_AGENT = f"unidb/0.1 ({CONTACT or 'contact not set'}) python-httpx"
HTTP_TIMEOUT = 120.0

# The Kahrabo website folder. The Kahrabo workspace edits its data files (src/data, src/guides)
# through the website's own helper, scripts/editor/cli.mjs (needs Node.js).
WEBSITE_DIR = Path(_get("KAHRABO_WEBSITE_DIR") or (PROJECT_DIR.parent / "website"))

# "Sync with Aplist" and "To Aplist" (unidb/aplist_sync.py) call Aplist's /api/kred/*.
# APLIST_TOKEN must equal KRED_TOKEN in Aplist's environment.
APLIST_URL = (_get("APLIST_URL") or "http://127.0.0.1:3000").rstrip("/")
APLIST_TOKEN = _get("APLIST_TOKEN")
