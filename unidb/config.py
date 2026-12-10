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
