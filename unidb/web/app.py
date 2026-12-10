"""The web part of unidb: the admin review page (/admin) and the read API for the apps (/api).

Start it with:  python -m unidb.serve   →  http://127.0.0.1:8000/admin
"""
from __future__ import annotations

import secrets
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from .. import config, review
from ..db import SessionLocal, init_db
from ..models import STATUSES, History, Programme, SourceRecord, Status, University

HERE = Path(__file__).parent
PAGE_SIZE = 25

@asynccontextmanager
async def lifespan(_app):
    init_db()  # create missing tables on start
    yield


app = FastAPI(title="unidb", docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY or secrets.token_urlsafe(32),
                   same_site="lax", max_age=7 * 24 * 3600, session_cookie="unidb_session")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["flag"] = lambda code: "".join(chr(0x1F1E6 + ord(c) - 65) for c in (code or "").upper()[:2]) if code else ""


def get_db():
    with SessionLocal() as session:
        yield session


# ── Login ───────────────────────────────────────────────────────────────────

_failed: dict[str, list[float]] = defaultdict(list)  # ip → times of failed logins
MAX_FAILURES, WINDOW = 5, 15 * 60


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


def render(request: Request, name: str, **context) -> HTMLResponse:
    return templates.TemplateResponse(request, name, {"csrf": csrf_token(request), **context})


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/admin")


@app.get("/admin/login", response_class=HTMLResponse, include_in_schema=False)
def login_page(request: Request, error: str = ""):
    return render(request, "login.html", error=error, configured=bool(config.ADMIN_PASSWORD))


@app.post("/admin/login", include_in_schema=False)
def login(request: Request, password: str = Form(""), csrf: str = Form("")):
    check_csrf(request, csrf)
    ip = request.client.host if request.client else "?"
    now = time.time()
    _failed[ip] = [t for t in _failed[ip] if now - t < WINDOW]
    if len(_failed[ip]) >= MAX_FAILURES:
        return render(request, "login.html", error="Too many wrong passwords. Wait 15 minutes.", configured=True)
    if config.ADMIN_PASSWORD and secrets.compare_digest(password.encode(), config.ADMIN_PASSWORD.encode()):
        _failed.pop(ip, None)
        request.session["admin"] = True
        return RedirectResponse("/admin", status_code=303)
    _failed[ip].append(now)
    return render(request, "login.html", error="Wrong password.", configured=bool(config.ADMIN_PASSWORD))


@app.post("/admin/logout", include_in_schema=False)
def logout(request: Request, csrf: str = Form("")):
    check_csrf(request, csrf)
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=303)


class LoginRequired(Exception):
    pass


@app.exception_handler(LoginRequired)
def _to_login(_request, _exc):
    return RedirectResponse("/admin/login", status_code=303)


def require_admin(request: Request) -> None:
    if not is_admin(request):
        raise LoginRequired()


# ── Review queue ─────────────────────────────────────────────────────────────

def _changes(old: dict | None, new: dict | None) -> list[tuple[str, object, object]]:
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
        diff = (_changes(h.old_source_data, h.new_source_data) if h.reason == "source_changed"
                else _changes(h.old_values, h.new_values))
        out[rid] = {"when": h.changed_at, "source": h.source, "reason": h.reason, "diff": diff, "old_status": h.old_status}
    return out


def sources_of(db: Session, kind: str, ids: list[int]) -> dict[int, list[SourceRecord]]:
    col = SourceRecord.university_id if kind == "university" else SourceRecord.programme_id
    out: dict[int, list[SourceRecord]] = defaultdict(list)
    if ids:
        for rec in db.scalars(select(SourceRecord).where(col.in_(ids)).order_by(SourceRecord.id)):
            out[rec.university_id if kind == "university" else rec.programme_id].append(rec)
    return out


@app.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def queue(request: Request, what: str = "universities", status: str = "pending", country: str = "",
          q: str = "", university: int | None = None, page: int = 1,
          db: Session = Depends(get_db), _=Depends(require_admin)):
    what = what if what in review.MODELS else "universities"
    model = review.MODELS[what][0]
    query = select(model)
    if what == "programmes":
        query = query.join(University, Programme.university_id == University.id)
        if university:
            query = query.where(Programme.university_id == university)
    if status in STATUSES:
        query = query.where(model.status == status)
    else:
        status = "all"
        query = query.where(model.status != Status.rejected.value)  # rejected stay hidden unless asked for
    if country:
        query = query.where(University.country == country.upper())
    if q:
        like = f"%{q.strip()}%"
        query = query.where(or_(model.name.ilike(like), University.website.ilike(like))) if what == "universities" \
            else query.where(or_(Programme.name.ilike(like), University.name.ilike(like)))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    page = max(1, page)
    items = db.scalars(query.order_by(model.updated_at.desc(), model.id).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)).all()

    kind = review.MODELS[what][1]
    ids = [i.id for i in items]
    pending_programmes: dict[int, int] = {}
    if what == "universities" and ids:
        pending_programmes = dict(db.execute(
            select(Programme.university_id, func.count()).where(
                Programme.university_id.in_(ids), Programme.status.in_([Status.pending.value, Status.later_review.value]))
            .group_by(Programme.university_id)).all())

    counts = {w: dict(db.execute(select(m.status, func.count()).group_by(m.status)).all())
              for w, (m, _, _) in review.MODELS.items()}
    countries = db.execute(select(University.country, func.max(University.country_name), func.count())
                           .where(University.country.is_not(None)).group_by(University.country)
                           .order_by(func.max(University.country_name))).all()
    params = {"what": what, "status": status, "country": country, "q": q, **({"university": university} if university else {})}
    return render(request, "queue.html", what=what, status=status, country=country, q=q, university=university,
                  items=items, total=total, page=page, pages=max(1, -(-total // PAGE_SIZE)),
                  changes=latest_changes(db, kind, ids), sources=sources_of(db, kind, ids),
                  pending_programmes=pending_programmes, counts=counts, countries=countries, statuses=STATUSES,
                  page_url=lambda p: "/admin?" + urlencode({**params, "page": p}),
                  back="/admin?" + urlencode({**params, "page": page}))


def _safe_back(back: str) -> str:
    return back if back.startswith("/admin") and not back.startswith("//") else "/admin"


@app.post("/admin/{what}/{record_id}/status", include_in_schema=False)
def change_status(request: Request, what: str, record_id: int, status: str = Form(...), csrf: str = Form(""),
                  back: str = Form("/admin"), db: Session = Depends(get_db), _=Depends(require_admin)):
    check_csrf(request, csrf)
    if what not in review.MODELS:
        raise HTTPException(404)
    review.set_status(db, what, record_id, status)
    if status == Status.later_review.value:  # "Later review" opens the edit form straight away
        return RedirectResponse(f"/admin/{what}/{record_id}/edit?" + urlencode({"back": _safe_back(back)}), status_code=303)
    return RedirectResponse(_safe_back(back), status_code=303)


@app.post("/admin/universities/{record_id}/approve-all", include_in_schema=False)
def approve_all(request: Request, record_id: int, csrf: str = Form(""), back: str = Form("/admin"),
                db: Session = Depends(get_db), _=Depends(require_admin)):
    check_csrf(request, csrf)
    review.approve_university_with_programmes(db, record_id)
    return RedirectResponse(_safe_back(back), status_code=303)


@app.get("/admin/{what}/{record_id}/edit", response_class=HTMLResponse, include_in_schema=False)
def edit_page(request: Request, what: str, record_id: int, back: str = "/admin", error: str = "",
              db: Session = Depends(get_db), _=Depends(require_admin)):
    if what not in review.MODELS:
        raise HTTPException(404)
    model, kind, _fields = review.MODELS[what]
    entity = db.get(model, record_id)
    if entity is None:
        raise HTTPException(404)
    col = History.university_id if kind == "university" else History.programme_id
    history = db.scalars(select(History).where(col == record_id).order_by(History.changed_at.desc(), History.id.desc()).limit(15)).all()
    return render(request, "edit.html", what=what, entity=entity, fields=review.EDITABLE[what], back=_safe_back(back),
                  error=error, history=history, sources=sources_of(db, kind, [record_id])[record_id],
                  change=latest_changes(db, kind, [record_id]).get(record_id), diff=_changes)


@app.post("/admin/{what}/{record_id}/edit", include_in_schema=False)
async def edit_save(request: Request, what: str, record_id: int, db: Session = Depends(get_db), _=Depends(require_admin)):
    form = await request.form()
    check_csrf(request, str(form.get("csrf", "")))
    if what not in review.MODELS:
        raise HTTPException(404)
    back = _safe_back(str(form.get("back", "/admin")))
    try:
        review.edit(db, what, record_id, {k: str(v) for k, v in form.items()},
                    approve=form.get("action") == "approve", unlock=[str(v) for v in form.getlist("unlock")])
    except ValueError as exc:
        db.rollback()
        return RedirectResponse(f"/admin/{what}/{record_id}/edit?" + urlencode({"back": back, "error": str(exc)}), status_code=303)
    return RedirectResponse(back if form.get("action") == "approve" else
                            f"/admin/{what}/{record_id}/edit?" + urlencode({"back": back}), status_code=303)


# ── Read API (approved records only) ─────────────────────────────────────────

def check_token(request: Request) -> None:
    if config.API_TOKEN:
        sent = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not secrets.compare_digest(sent, config.API_TOKEN):
            raise HTTPException(401, "Send the API token: Authorization: Bearer <token>")


def university_json(u: University) -> dict:
    return {"id": u.id, "name": u.name, "country": u.country, "country_name": u.country_name, "city": u.city,
            "website": u.website, "logo_url": u.logo_url, "updated_at": u.updated_at.isoformat() if u.updated_at else None}


def programme_json(p: Programme) -> dict:
    return {"id": p.id, "university_id": p.university_id, "university_name": p.university.name,
            "country": p.university.country, "name": p.name, "degree_level": p.degree_level, "language": p.language,
            "tuition_international": p.tuition_international, "currency": p.currency,
            "application_deadline": p.application_deadline.isoformat() if p.application_deadline else None,
            "requirements": p.requirements, "source_url": p.source_url,
            "updated_at": p.updated_at.isoformat() if p.updated_at else None}


@app.get("/api/universities", tags=["read"])
def api_universities(country: str | None = Query(None, description="ISO code, e.g. LV"),
                     q: str | None = Query(None, description="part of the name"),
                     limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
                     db: Session = Depends(get_db), _=Depends(check_token)):
    """Approved universities only."""
    query = select(University).where(University.status == Status.approved.value)
    if country:
        query = query.where(University.country == country.upper())
    if q:
        query = query.where(University.name.ilike(f"%{q}%"))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(University.country, University.name).offset(offset).limit(limit))
    return {"total": total, "limit": limit, "offset": offset, "items": [university_json(u) for u in rows]}


@app.get("/api/universities/{university_id}", tags=["read"])
def api_university(university_id: int, db: Session = Depends(get_db), _=Depends(check_token)):
    u = db.get(University, university_id)
    if u is None or u.status != Status.approved.value:
        raise HTTPException(404, "Not found or not approved")
    return university_json(u)


@app.get("/api/programmes", tags=["read"])
def api_programmes(country: str | None = Query(None, description="ISO code of the university's country"),
                   university_id: int | None = None,
                   degree_level: str | None = Query(None, description="bachelor, master, phd, foundation, other"),
                   q: str | None = Query(None, description="part of the programme name"),
                   limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
                   db: Session = Depends(get_db), _=Depends(check_token)):
    """Approved programmes of approved universities only."""
    query = (select(Programme).join(University, Programme.university_id == University.id)
             .where(Programme.status == Status.approved.value, University.status == Status.approved.value))
    if country:
        query = query.where(University.country == country.upper())
    if university_id:
        query = query.where(Programme.university_id == university_id)
    if degree_level:
        query = query.where(Programme.degree_level == degree_level)
    if q:
        query = query.where(Programme.name.ilike(f"%{q}%"))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(University.name, Programme.name).offset(offset).limit(limit))
    return {"total": total, "limit": limit, "offset": offset, "items": [programme_json(p) for p in rows]}


@app.exception_handler(HTTPException)
def _http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api"):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    return HTMLResponse(f"<p style='font-family:sans-serif'>{exc.detail} <a href='/admin'>Back</a></p>", status_code=exc.status_code)
