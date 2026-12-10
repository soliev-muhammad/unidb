"""Move the database between your PC and GitHub (where the weekly import keeps it).

  python -m unidb.sync download   get the latest database from GitHub
  python -m unidb.sync upload     send your reviewed database back
  python -m unidb.sync status     what's local and what's on GitHub

Uses the GitHub CLI (`gh`, https://cli.github.com) — run `gh auth login` once, inside the repository folder.
The file is attached to a GitHub release called "unidb-data".

Safety: `download` refuses to replace a local database that has changes you haven't uploaded
(use --force to throw them away). If the weekly import ran while you were reviewing, your upload
wins — nothing is lost, because the next import notices the same source changes again.
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from . import config

RELEASE = "unidb-data"
ASSET = "unidb.sqlite"


def db_path() -> Path:
    if not config.DATABASE_URL.startswith("sqlite:///"):
        sys.exit("sync works only with the SQLite database file.")
    return Path(config.DATABASE_URL.removeprefix("sqlite:///"))


def marker(db: Path) -> Path:
    return db.with_suffix(".synced")  # fingerprint of the file as last downloaded / uploaded


def fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def checkpoint(db: Path) -> None:
    """Fold SQLite's write-ahead log into the main file so one file holds everything."""
    if db.exists():
        con = sqlite3.connect(db)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()


def gh(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    if shutil.which("gh") is None:
        sys.exit("The GitHub CLI is not installed: https://cli.github.com (then run `gh auth login`).")
    return subprocess.run(["gh", *args], check=check, capture_output=True, text=True)


def has_local_changes(db: Path) -> bool:
    checkpoint(db)
    m = marker(db)
    return db.exists() and (not m.exists() or m.read_text().strip() != fingerprint(db))


def download(force: bool) -> None:
    db = db_path()
    if has_local_changes(db) and not force:
        sys.exit("Your local database has changes you haven't uploaded. Run `python -m unidb.sync upload` first, "
                 "or `download --force` to throw them away.")
    tmp = db.with_suffix(".download")
    tmp.unlink(missing_ok=True)
    result = gh("release", "download", RELEASE, "--pattern", ASSET, "--output", str(tmp), check=False)
    if result.returncode != 0:
        sys.exit(f"Download failed: {result.stderr.strip() or result.stdout.strip()}")
    for extra in (db.with_suffix(".sqlite-wal"), db.with_suffix(".sqlite-shm")):
        extra.unlink(missing_ok=True)
    db.parent.mkdir(parents=True, exist_ok=True)
    tmp.replace(db)
    marker(db).write_text(fingerprint(db))
    print(f"Downloaded the latest database to {db}")


def upload() -> None:
    db = db_path()
    if not db.exists():
        sys.exit(f"No database at {db}.")
    checkpoint(db)
    if gh("release", "view", RELEASE, check=False).returncode != 0:
        gh("release", "create", RELEASE, "--title", "unidb data", "--notes",
           "The unidb database, updated by the weekly import and by reviews. Not a software release.")
    gh("release", "upload", RELEASE, f"{db}#{ASSET}", "--clobber")
    marker(db).write_text(fingerprint(db))
    print("Uploaded. The next weekly import will start from your reviewed database.")


def status() -> None:
    db = db_path()
    print(f"Local database: {db} ({'exists' if db.exists() else 'missing'})"
          f"{' - has changes not uploaded' if has_local_changes(db) else ''}")
    result = gh("release", "view", RELEASE, "--json", "assets", "--jq",
                ".assets[] | select(.name==\"unidb.sqlite\") | .updatedAt", check=False)
    print(f"On GitHub: {'updated ' + result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else 'nothing yet'}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["download", "upload", "status", "checkpoint"])
    parser.add_argument("--force", action="store_true", help="download even if local changes would be lost")
    args = parser.parse_args()
    if args.command == "download":
        download(args.force)
    elif args.command == "upload":
        upload()
    elif args.command == "checkpoint":
        checkpoint(db_path())
    else:
        status()


if __name__ == "__main__":
    main()
