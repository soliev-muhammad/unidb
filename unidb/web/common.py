"""Pieces every KrEd-DB page uses: templates, database session, login check, CSRF, workspaces."""
from __future__ import annotations

import secrets
from collections import defaultdict
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..db import SessionLocal
from ..models import History, SourceRecord

HERE = Path(__file__).parent
PAGE_SIZE = 25

# The three workspaces. Every page says which one it belongs to; base.html colours the band.
WORKSPACES = {
    "all": {"name": "All data", "href": "/admin", "hint": "shared facts, review, sources"},
    "kahrabo": {"name": "Kahrabo", "href": "/admin/kahrabo", "hint": "website content, approve for the website"},
}

STATUS_LABELS = {"pending": "Pending", "approved": "Approved", "later_review": "Later review",
                 "rejected": "Rejected", "all": "All but rejected"}
PRODUCT_LABELS = {"unused": "Not decided", "pending": "Changed, look again", "approved": "Approved",
                  "rejected": "Not used", "all": "All"}

templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(WORKSPACES=WORKSPACES, STATUS_LABELS=STATUS_LABELS, PRODUCT_LABELS=PRODUCT_LABELS)


def get_db():
    with SessionLocal() as session:
        yield session


def is_admin(request: Request) -> bool:
    return bool(config.ADMIN_PASSWORD) and request.session.get("admin") is True


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = request.session["csrf"] = secrets.token_urlsafe(24)
    return token


def check_csrf(request: Request, token: str) -> None:
    if not secrets.compare_digest(token or "", request.session.get("csrf", "")):
        raise HTTPException(400, "The form expired. Go back, reload the page and try again.")


def render(request: Request, name: str, workspace: str = "all", **context) -> HTMLResponse:
    return templates.TemplateResponse(request, name, {"csrf": csrf_token(request), "workspace": workspace, **context})


class LoginRequired(Exception):
    pass


def require_admin(request: Request) -> None:
    if not is_admin(request):
        raise LoginRequired()


def safe_back(back: str) -> str:
    return back if back.startswith("/admin") and not back.startswith("//") else "/admin"


def changes(old: dict | None, new: dict | None) -> list[tuple[str, object, object]]:
    old, new = old or {}, new or {}
    return [(k, old.get(k), new.get(k)) for k in sorted(set(old) | set(new)) if old.get(k) != new.get(k)]


def latest_changes(db: Session, kind: str, ids: list[int]) -> dict[int, dict]:
    """For each record: what the last import changed (source data before → after)."""
    if not ids:
        return {}
    col = History.university_id if kind == "university" else History.programme_id
    rows = db.scalars(select(History).where(col.in_(ids), History.reason.in_(["source_changed", "source_added"]))
                      .order_by(History.changed_at.desc(), History.id.desc()))
    out: dict[int, dict] = {}
    for h in rows:
        rid = h.university_id if kind == "university" else h.programme_id
        if rid in out:
            continue
        diff = (changes(h.old_source_data, h.new_source_data) if h.reason == "source_changed"
                else changes(h.old_values, h.new_values))
        out[rid] = {"when": h.changed_at, "source": h.source, "reason": h.reason, "diff": diff, "old_status": h.old_status}
    return out


def sources_of(db: Session, kind: str, ids: list[int]) -> dict[int, list[SourceRecord]]:
    col = SourceRecord.university_id if kind == "university" else SourceRecord.programme_id
    out: dict[int, list[SourceRecord]] = defaultdict(list)
    if ids:
        for rec in db.scalars(select(SourceRecord).where(col.in_(ids)).order_by(SourceRecord.id)):
            out[rec.university_id if kind == "university" else rec.programme_id].append(rec)
    return out
