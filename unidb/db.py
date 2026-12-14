"""Database connection. `init_db()` creates missing tables, adds missing columns to an older
database file (after a backup copy) and fills in the countries table. Safe to call every time."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, event, func, inspect, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from . import config
from .models import Base, Country, Programme, ProductStatus, Status, University
from .regions import region_of

if config.DATABASE_URL.startswith("sqlite:///"):
    Path(config.DATABASE_URL.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)

engine = create_engine(config.DATABASE_URL)

if engine.dialect.name == "sqlite":
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")  # the admin page can read while an import writes
        cursor.close()

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


# Columns added after the first version (KrEd-DB stage 1, Dec 2026): table → [(column, SQL type and default)].
_ADDED_COLUMNS = {
    "universities": [("kahrabo_status", "VARCHAR(20) NOT NULL DEFAULT 'unused'"),
                     ("aplist_status", "VARCHAR(20) NOT NULL DEFAULT 'unused'"),
                     ("kahrabo_slug", "VARCHAR(200)")],
    "programmes": [("kahrabo_status", "VARCHAR(20) NOT NULL DEFAULT 'unused'"),
                   ("aplist_status", "VARCHAR(20) NOT NULL DEFAULT 'unused'"),
                   ("kahrabo_slug", "VARCHAR(200)")],
    "source_records": [("no_reimport", "BOOLEAN NOT NULL DEFAULT 0"), ("lead_users", "INTEGER")],
    "history": [("product", "VARCHAR(20)")],
}


def _backup_sqlite() -> Path | None:
    """Copy the SQLite file (with SQLite's own backup, safe while open) to data/backups/."""
    if engine.dialect.name != "sqlite" or engine.url.database in (None, "", ":memory:"):
        return None
    src = Path(engine.url.database)
    if not src.exists():
        return None
    target = src.parent / "backups" / f"{src.stem}-{datetime.now():%Y%m%d-%H%M%S}.sqlite"
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(src) as a, sqlite3.connect(target) as b:
        a.backup(b)
    return target


def _migrate() -> list[str]:
    """Add columns that an older database file lacks. Returns the columns added."""
    insp = inspect(engine)
    missing = [(t, c, ddl) for t, cols in _ADDED_COLUMNS.items() if insp.has_table(t)
               for c, ddl in cols if c not in {col["name"] for col in insp.get_columns(t)}]
    if not missing:
        return []
    backup = _backup_sqlite()
    if backup:
        print(f"Database backup before adding new columns: {backup}")
    with engine.begin() as conn:
        for table, column, ddl in missing:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
        # Until now "approved" meant "Aplist may use it" (Aplist was the only reader).
        for table, column, _ in missing:
            if column == "aplist_status":
                model = University if table == "universities" else Programme
                conn.execute(update(model).where(model.status == Status.approved.value)
                             .values(aplist_status=ProductStatus.approved.value))
    return [f"{t}.{c}" for t, c, _ in missing]


# Kahrabo's countries (slug in website/src/data/countries.json → ISO code).
KAHRABO_COUNTRIES = {"latvia": "LV", "lithuania": "LT", "estonia": "EE", "poland": "PL", "finland": "FI", "italy": "IT"}


def refresh_countries(session: Session) -> int:
    """Make sure every country code used by a university has a row, with its region. Returns rows added."""
    known = {c.code: c for c in session.scalars(select(Country))}
    added = 0
    used = session.execute(select(University.country, func.max(University.country_name))
                           .where(University.country.is_not(None)).group_by(University.country)).all()
    for code, name in [*used, *[(c, None) for c in KAHRABO_COUNTRIES.values()]]:
        code = (code or "").upper()
        if len(code) != 2:
            continue
        row = known.get(code)
        if row is None:
            row = known[code] = Country(code=code, name_en=name)
            session.add(row)
            added += 1
        if not row.name_en and name:
            row.name_en = name
        if not row.region:
            row.region = region_of(code)
    for slug, code in KAHRABO_COUNTRIES.items():
        if not known[code].kahrabo_slug:
            known[code].kahrabo_slug = slug
    session.commit()
    return added


def init_db() -> None:
    Base.metadata.create_all(engine)
    _migrate()
    with SessionLocal() as session:
        refresh_countries(session)


def get_session() -> Session:
    return SessionLocal()
