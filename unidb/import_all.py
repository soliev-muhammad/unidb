"""Run every importer:  python -m unidb.import_all

Options (all optional):
  --only wikidata,hipo     run only these importers
  --countries LV,LT,EE     only these countries (ISO codes) where the source supports it
  --limit 50               stop each importer after 50 universities (quick tests)

Safe to run again and again: existing records are updated, never duplicated.
"""
from __future__ import annotations

import argparse
import sys
import time

from sqlalchemy import func, select

from .db import get_session, init_db
from .importers import BY_NAME, IMPORTERS
from .models import Programme, University


def main(argv: list[str] | None = None) -> int:
    # The Windows console can't show every letter (e.g. "ī"); print a "?" instead of crashing.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="Import university data from all sources.")
    parser.add_argument("--only", help="comma-separated importer names: " + ", ".join(BY_NAME))
    parser.add_argument("--countries", help="comma-separated ISO country codes, e.g. LV,LT")
    parser.add_argument("--limit", type=int, help="max universities per importer (for testing)")
    args = parser.parse_args(argv)

    selected = IMPORTERS
    if args.only:
        names = [n.strip() for n in args.only.split(",") if n.strip()]
        unknown = [n for n in names if n not in BY_NAME]
        if unknown:
            parser.error(f"unknown importer(s): {', '.join(unknown)}. Known: {', '.join(BY_NAME)}")
        selected = [BY_NAME[n] for n in names]
    countries = [c.strip() for c in args.countries.split(",")] if args.countries else None

    init_db()
    failures = 0
    for cls in selected:
        importer = cls(countries=countries, limit=args.limit)
        ok, why = importer.available()
        if not ok:
            print(f"- {cls.name}: skipped - {why}")
            continue
        print(f"- {cls.name}: {cls.description} ...", flush=True)
        started = time.monotonic()
        with get_session() as session:
            try:
                stats = importer.run(session)
                print(f"  {stats}  ({time.monotonic() - started:.0f}s)")
            except Exception as exc:  # one broken source must not stop the others
                session.rollback()
                failures += 1
                print(f"  FAILED: {exc!r}", file=sys.stderr)

    with get_session() as session:
        def count(model, status=None):
            q = select(func.count()).select_from(model)
            return session.scalar(q.where(model.status == status) if status else q)
        print(f"Database: {count(University)} universities ({count(University, 'pending')} pending), "
              f"{count(Programme)} programmes ({count(Programme, 'pending')} pending)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
