"""The web part of KrEd-DB: the admin pages (/admin) and the read API for the apps (/api).

Two workspaces, each with its own colour band (see common.WORKSPACES):
  All data  /admin          shared facts: review queue, edit, countries, permanent delete, Sync with Aplist  (this file)
  Kahrabo   /admin/kahrabo  link to the website's records, approve for Kahrabo, edit the website content  (kahrabo.py)
Aplist approves in its own admin; "Sync with Aplist" exchanges data with it (unidb/aplist_sync.py).

Start it with:  python -m unidb.serve   →  http://127.0.0.1:8000/admin
"""
from __future__ import annotations

import secrets
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from .. import aplist_sync, config, review
from ..db import init_db
from ..models import PRODUCTS, Country, History, Programme, Status, University
from ..regions import REGIONS
from . import kahrabo
from .common import (HERE, LoginRequired, changes, check_csrf, get_db, latest_changes, render, require_admin,
                     safe_back, sources_of)
from .queue import queue_page


@asynccontextmanager
async def lifespan(_app):
    init_db()  # create missing tables and columns on start
    yield


app = FastAPI(title="KrEd-DB", docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY or secrets.token_urlsafe(32),
                   same_site="lax", max_age=7 * 24 * 3600, session_cookie="unidb_session")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
app.include_router(kahrabo.router)


@app.exception_handler(LoginRequired)
def _to_login(_request, _exc):
    return RedirectResponse("/admin/login", status_code=303)


# ── Login ───────────────────────────────────────────────────────────────────

_failed: dict[str, list[float]] = defaultdict(list)  # ip → times of failed logins
MAX_FAILURES, WINDOW = 5, 15 * 60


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


# ── All data: review queue ───────────────────────────────────────────────────

@app.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def queue(request: Request, what: str = "universities", status: str = "pending", country: str = "",
          q: str = "", university: int | None = None, page: int = 1,
          db: Session = Depends(get_db), _=Depends(require_admin)):
    return queue_page(request, db, "all", what, status, country, q, university, page)


@app.post("/admin/{what}/{record_id:int}/status", include_in_schema=False)
def change_status(request: Request, what: str, record_id: int, status: str = Form(...), csrf: str = Form(""),
                  back: str = Form("/admin"), db: Session = Depends(get_db), _=Depends(require_admin)):
    check_csrf(request, csrf)
    if what not in review.MODELS:
        raise HTTPException(404)
    review.set_status(db, what, record_id, status)
    if status == Status.later_review.value:  # "Later review" opens the edit form straight away
        return RedirectResponse(f"/admin/{what}/{record_id}/edit?" + urlencode({"back": safe_back(back)}), status_code=303)
    return RedirectResponse(safe_back(back), status_code=303)


@app.post("/admin/{what}/{record_id:int}/product", include_in_schema=False)
def change_product_status(request: Request, what: str, record_id: int, product: str = Form(...),
                          status: str = Form(...), csrf: str = Form(""), back: str = Form("/admin"),
                          db: Session = Depends(get_db), _=Depends(require_admin)):
    """Kahrabo / Aplist decision for one record (used by the Kahrabo and Aplist workspaces)."""
    check_csrf(request, csrf)
    if what not in review.MODELS or product not in PRODUCTS:
        raise HTTPException(404)
    try:
        review.set_product_status(db, what, record_id, product, status)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    problem = kahrabo.write_approval(db, what, [record_id]) if product == "kahrabo" else None
    return RedirectResponse(kahrabo.with_param(safe_back(back), "problem", problem) if problem else safe_back(back), status_code=303)


@app.post("/admin/universities/{record_id:int}/approve-all", include_in_schema=False)
def approve_all(request: Request, record_id: int, csrf: str = Form(""), back: str = Form("/admin"),
                product: str = Form(""), db: Session = Depends(get_db), _=Depends(require_admin)):
    check_csrf(request, csrf)
    problem = None
    if product:
        review.approve_for_product_with_programmes(db, record_id, product)
        if product == "kahrabo":
            programme_ids = list(db.scalars(select(Programme.id).where(Programme.university_id == record_id)))
            problem = kahrabo.write_approval(db, "universities", [record_id]) or kahrabo.write_approval(db, "programmes", programme_ids)
    else:
        review.approve_university_with_programmes(db, record_id)
    return RedirectResponse(kahrabo.with_param(safe_back(back), "problem", problem) if problem else safe_back(back), status_code=303)


def _workspace_of(back: str) -> str:
    """The edit form belongs to the workspace you came from, so the band stays the same colour."""
    for key in ("kahrabo",):
        if safe_back(back).startswith(f"/admin/{key}"):
            return key
    return "all"


@app.get("/admin/{what}/{record_id:int}/edit", response_class=HTMLResponse, include_in_schema=False)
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
    return render(request, "edit.html", workspace=_workspace_of(back), what=what, entity=entity, fields=review.EDITABLE[what], back=safe_back(back),
                  error=error, history=history, sources=sources_of(db, kind, [record_id])[record_id],
                  change=latest_changes(db, kind, [record_id]).get(record_id), diff=changes)


@app.post("/admin/{what}/{record_id:int}/edit", include_in_schema=False)
async def edit_save(request: Request, what: str, record_id: int, db: Session = Depends(get_db), _=Depends(require_admin)):
    form = await request.form()
    check_csrf(request, str(form.get("csrf", "")))
    if what not in review.MODELS:
        raise HTTPException(404)
    back = safe_back(str(form.get("back", "/admin")))
    try:
        review.edit(db, what, record_id, {k: str(v) for k, v in form.items()},
                    approve=form.get("action") == "approve", unlock=[str(v) for v in form.getlist("unlock")])
    except ValueError as exc:
        db.rollback()
        return RedirectResponse(f"/admin/{what}/{record_id}/edit?" + urlencode({"back": back, "error": str(exc)}), status_code=303)
    return RedirectResponse(back if form.get("action") == "approve" else
                            f"/admin/{what}/{record_id}/edit?" + urlencode({"back": back}), status_code=303)


# ── All data: permanent delete ───────────────────────────────────────────────

@app.get("/admin/{what}/{record_id:int}/delete", response_class=HTMLResponse, include_in_schema=False)
def delete_page(request: Request, what: str, record_id: int, back: str = "/admin",
                db: Session = Depends(get_db), _=Depends(require_admin)):
    if what not in review.MODELS:
        raise HTTPException(404)
    entity = db.get(review.MODELS[what][0], record_id)
    if entity is None:
        raise HTTPException(404)
    return render(request, "delete_confirm.html", what=what, entity=entity, back=safe_back(back),
                  programmes=len(entity.programmes) if what == "universities" else 0)


@app.post("/admin/{what}/{record_id:int}/delete", include_in_schema=False)
def delete_record(request: Request, what: str, record_id: int, csrf: str = Form(""), back: str = Form("/admin"),
                  confirm: str = Form(""), db: Session = Depends(get_db), _=Depends(require_admin)):
    check_csrf(request, csrf)
    if what not in review.MODELS:
        raise HTTPException(404)
    if confirm != "yes":
        return RedirectResponse(f"/admin/{what}/{record_id}/delete?" + urlencode({"back": safe_back(back)}), status_code=303)
    review.delete_permanently(db, what, record_id)
    return RedirectResponse(safe_back(back), status_code=303)


# ── All data: countries ──────────────────────────────────────────────────────

@app.get("/admin/countries", response_class=HTMLResponse, include_in_schema=False)
def countries_page(request: Request, db: Session = Depends(get_db), _=Depends(require_admin)):
    unis = dict(db.execute(select(University.country, func.count()).where(University.status != Status.rejected.value)
                           .group_by(University.country)).all())
    rows = db.scalars(select(Country).order_by(Country.name_en)).all()
    by_region: dict[str, list] = {r: [] for r in [*REGIONS, "Unknown region"]}
    for c in rows:
        by_region[c.region or "Unknown region"].append(c)
    return render(request, "countries.html", by_region={r: cs for r, cs in by_region.items() if cs}, unis=unis)


@app.post("/admin/countries/{code}", include_in_schema=False)
def country_save(request: Request, code: str, name_en: str = Form(""), name_ru: str = Form(""), csrf: str = Form(""),
                 db: Session = Depends(get_db), _=Depends(require_admin)):
    check_csrf(request, csrf)
    country = db.get(Country, code.upper())
    if country is None:
        raise HTTPException(404)
    country.name_en, country.name_ru = name_en.strip() or None, name_ru.strip() or None
    db.commit()
    return RedirectResponse(f"/admin/countries#c-{country.code}", status_code=303)


# ── Sync with Aplist (unidb/aplist_sync.py) ──────────────────────────────────

@app.get("/admin/aplist-sync", response_class=HTMLResponse, include_in_schema=False)
def aplist_sync_page(request: Request, message: str = "", ok: int = 0, _=Depends(require_admin)):
    return render(request, "aplist_sync.html", aplist_sync=True, message=message, ok=ok, url=config.APLIST_URL,
                  token_set=bool(config.APLIST_TOKEN))


@app.post("/admin/aplist-sync", include_in_schema=False)
def aplist_sync_run(request: Request, csrf: str = Form(""), db: Session = Depends(get_db), _=Depends(require_admin)):
    check_csrf(request, csrf)
    started = time.monotonic()
    try:
        result = aplist_sync.run(db)
        message, ok = f"Done in {time.monotonic() - started:.0f} s: {result}.", 1
    except aplist_sync.AplistError as exc:
        message, ok = str(exc), 0
    return RedirectResponse("/admin/aplist-sync?" + urlencode({"message": message, "ok": ok}), status_code=303)


# ── Read API ─────────────────────────────────────────────────────────────────
# ?for=kahrabo: only records approved for Kahrabo. Without it: records whose facts are approved.
# (Aplist no longer reads this API: KrEd-DB sends it a copy with "Sync with Aplist".)

def check_token(request: Request) -> None:
    if config.API_TOKEN:
        sent = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not secrets.compare_digest(sent, config.API_TOKEN):
            raise HTTPException(401, "Send the API token: Authorization: Bearer <token>")


FOR = Query(None, alias="for", description="kahrabo: only records approved for Kahrabo")


def _approved(model, product: str | None):
    if product is None:
        return model.status == Status.approved.value
    if product not in PRODUCTS:
        raise HTTPException(400, "for must be kahrabo")
    return (model.status == Status.approved.value) & (getattr(model, f"{product}_status") == "approved")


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
                     product: str | None = FOR,
                     limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
                     db: Session = Depends(get_db), _=Depends(check_token)):
    """Approved universities only."""
    query = select(University).where(_approved(University, product))
    if country:
        query = query.where(University.country == country.upper())
    if q:
        query = query.where(University.name.ilike(f"%{q}%"))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(University.country, University.name).offset(offset).limit(limit)).all()
    return {"total": total, "limit": limit, "offset": offset, "items": [university_json(u) for u in rows]}


@app.get("/api/universities/{university_id}", tags=["read"])
def api_university(university_id: int, product: str | None = FOR, db: Session = Depends(get_db), _=Depends(check_token)):
    u = db.scalar(select(University).where(University.id == university_id, _approved(University, product)))
    if u is None:
        raise HTTPException(404, "Not found or not approved")
    return university_json(u)


@app.get("/api/programmes", tags=["read"])
def api_programmes(country: str | None = Query(None, description="ISO code of the university's country"),
                   university_id: int | None = None,
                   degree_level: str | None = Query(None, description="bachelor, master, phd, foundation, other"),
                   q: str | None = Query(None, description="part of the programme name"),
                   product: str | None = FOR,
                   limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
                   db: Session = Depends(get_db), _=Depends(check_token)):
    """Approved programmes of universities whose facts are approved."""
    query = (select(Programme).join(University, Programme.university_id == University.id)
             .where(_approved(Programme, product), University.status == Status.approved.value))
    if country:
        query = query.where(University.country == country.upper())
    if university_id:
        query = query.where(Programme.university_id == university_id)
    if degree_level:
        query = query.where(Programme.degree_level == degree_level)
    if q:
        query = query.where(Programme.name.ilike(f"%{q}%"))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(University.name, Programme.name).offset(offset).limit(limit)).all()
    return {"total": total, "limit": limit, "offset": offset, "items": [programme_json(p) for p in rows]}


@app.exception_handler(HTTPException)
def _http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api"):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    return HTMLResponse(f"<p style='font-family:sans-serif'>{exc.detail} <a href='/admin'>Back</a></p>", status_code=exc.status_code)
