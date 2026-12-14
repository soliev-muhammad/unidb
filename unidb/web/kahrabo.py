"""Kahrabo workspace (amber): Kahrabo's universities and programmes, read from the website's data
files, linked to shared records; differences in the facts; approve for Kahrabo; editing the website content (forms over its data files)."""
from __future__ import annotations

import json
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from .. import aplist_sync, kahrabo_files as kf, kahrabo_store as ks, review
from ..ingest import host_of
from ..models import Country, ProductStatus, Programme, Status, University
from .common import check_csrf, get_db, render, require_admin

router = APIRouter(prefix="/admin/kahrabo", include_in_schema=False, dependencies=[Depends(require_admin)])
KINDS = {"universities": "universities", "programmes": "programmes"}


def _country_iso(db: Session) -> dict[str, str]:
    """Kahrabo country slug → ISO code. Also copies Kahrabo's Russian country names where missing."""
    rows = db.scalars(select(Country).where(Country.kahrabo_slug.is_not(None))).all()
    if any(not c.name_ru for c in rows):
        names = {c["slug"]: c.get("name") for c in _load("countries")[0]}
        for c in rows:
            if not c.name_ru and names.get(c.kahrabo_slug):
                c.name_ru = names[c.kahrabo_slug]
        db.commit()
    return {c.kahrabo_slug: c.code for c in rows}


def _load(name: str):
    try:
        return kf.load(name), None
    except kf.WebsiteMissing as exc:
        return [], str(exc)


@router.get("", response_class=HTMLResponse)
def overview(request: Request, tab: str = "universities", db: Session = Depends(get_db)):
    tab = tab if tab in KINDS else "universities"
    records, error = _load(tab)
    model = University if tab == "universities" else Programme
    linked = {r.kahrabo_slug: r for r in db.scalars(select(model).where(model.kahrabo_slug.is_not(None)))}
    iso = _country_iso(db)
    websites = kf.official_websites() if tab == "universities" and not error else {}
    kahrabo_unis = {u["slug"]: u for u in _load("universities")[0]}
    rows = []
    for k in records:
        shared = linked.get(k["slug"])
        if tab == "universities":
            facts = kf.university_rows(iso, websites, {"k": k, "shared": shared}) if shared else []
            parent = None
        else:
            facts = kf.programme_rows(k, shared) if shared else []
            parent = kahrabo_unis.get(k.get("university"), {}).get("name")
        rows.append({"k": k, "shared": shared, "facts": facts, "parent": parent,
                     "differences": sum(f["differs"] for f in facts)})
    counts = {"linked": sum(1 for r in rows if r["shared"]), "total": len(rows),
              "approved": sum(1 for r in rows if r["shared"] and r["shared"].kahrabo_status == "approved"),
              "on_site": sum(1 for r in rows if r["k"].get("approved"))}
    return render(request, "kahrabo.html", workspace="kahrabo", tab=tab, rows=rows, error=error, counts=counts,
                  back=f"/admin/kahrabo?tab={tab}")


@router.get("/{what}/{slug}/link", response_class=HTMLResponse)
def link_page(request: Request, what: str, slug: str, q: str = "", db: Session = Depends(get_db)):
    if what not in KINDS:
        raise HTTPException(404)
    records, error = _load(what)
    k = next((r for r in records if r["slug"] == slug), None)
    if k is None:
        raise HTTPException(404, error or f"No Kahrabo record with the slug {slug}")
    iso = _country_iso(db)
    suggestions, results, context = [], [], {}
    if what == "universities":
        country = iso.get(k.get("country"))
        website = kf.official_websites().get(slug)
        pool = db.scalars(select(University).where(University.country == country, University.status != Status.rejected.value)).all() if country else []
        scored = []
        for u in pool:
            score = max(kf.name_score(k.get("nameEn"), u.name), kf.name_score(k.get("name"), u.name))
            if website and host_of(website) == host_of(u.website):
                score = 2.0
            if score > 0:
                scored.append((score, u))
        suggestions = [u for _, u in sorted(scored, key=lambda t: -t[0])[:6]]
        if q:
            results = db.scalars(select(University).where(
                or_(University.name.ilike(f"%{q}%"), University.website.ilike(f"%{q}%")),
                *( [University.country == country] if country else [])).limit(30)).all()
        context = {"country": country, "website": website}
    else:
        parent_slug = k.get("university")
        parent = db.scalar(select(University).where(University.kahrabo_slug == parent_slug)) if parent_slug else None
        if parent is not None:
            pool = [p for p in parent.programmes if p.status != Status.rejected.value]
            suggestions = sorted(pool, key=lambda p: (p.degree_level != k.get("level"), p.name))[:30]
        if q:
            query = select(Programme).where(Programme.name.ilike(f"%{q}%"))
            if parent is not None:
                query = query.where(Programme.university_id == parent.id)
            results = db.scalars(query.limit(30)).all()
        context = {"parent": parent, "parent_slug": parent_slug}
    current = db.scalar(select(University if what == "universities" else Programme)
                        .where((University if what == "universities" else Programme).kahrabo_slug == slug))
    return render(request, "kahrabo_link.html", workspace="kahrabo", what=what, k=k, q=q, suggestions=suggestions,
                  results=results, current=current, **context)


@router.post("/{what}/{slug}/link")
def link_save(request: Request, what: str, slug: str, record_id: str = Form(""), csrf: str = Form(""),
              db: Session = Depends(get_db)):
    check_csrf(request, csrf)
    if what not in KINDS:
        raise HTTPException(404)
    try:
        review.link_kahrabo(db, what, int(record_id) if record_id.isdigit() else None, slug)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return RedirectResponse(f"/admin/kahrabo?" + urlencode({"tab": what}) + f"#k-{slug}", status_code=303)


# ── Editing the website's content (the files stay the store; see kahrabo_store.py) ──────────

# ── "Approved" on the website ─────────────────────────────────────────────────
# Kahrabo's decision lives in KrEd-DB (kahrabo_status) but the website is built from its files, so
# Approve for Kahrabo / Don't use / Not decided also write "approved" into the linked website record.
# "Look again" (a source changed the shared record) leaves the website as it is.

FILE_FLAG = {ProductStatus.approved.value: True, ProductStatus.rejected.value: False, ProductStatus.unused.value: False}


def write_approval(db: Session, what: str, record_ids: list[int]) -> str | None:
    """Mirror kahrabo_status of these records into the website's files. Returns an error message or None."""
    model = {"universities": University, "programmes": Programme}[what]
    flags: dict[str, dict[str, bool]] = {"universities": {}, "programmes": {}}
    for rec in db.scalars(select(model).where(model.id.in_(record_ids), model.kahrabo_slug.is_not(None))):
        if rec.kahrabo_status in FILE_FLAG:
            flags[what][rec.kahrabo_slug] = FILE_FLAG[rec.kahrabo_status]
    try:
        for kind, f in flags.items():
            ks.set_approved(kind, f)
    except ks.StoreError as exc:
        return f"Recorded in KrEd-DB, but the website's file was not updated: {exc}"
    return None


def with_param(url: str, key: str, value: str) -> str:
    """Add a query parameter to an address that may end in #fragment."""
    base, _, fragment = url.partition("#")
    return f"{base}{'&' if '?' in base else '?'}{urlencode({key: value})}" + (f"#{fragment}" if fragment else "")


def _store():
    try:
        return ks.read(), None
    except ks.StoreError as exc:
        return None, str(exc)


def _linked_status(db: Session, kind: str) -> dict[str, str]:
    model = {"universities": University, "programmes": Programme}.get(kind)
    if model is None:
        return {}
    return dict(db.execute(select(model.kahrabo_slug, model.kahrabo_status).where(model.kahrabo_slug.is_not(None))).all())


@router.get("/edit", response_class=HTMLResponse)
@router.get("/edit/{kind}", response_class=HTMLResponse)
def edit_list(request: Request, kind: str = "", q: str = "", db: Session = Depends(get_db)):
    store, error = _store()
    if store is None:
        return render(request, "kahrabo_list.html", workspace="kahrabo", schema={}, data={}, spec=None, kind=kind, error=error)
    schema, data = store["schema"], store["data"]
    spec = schema.get(kind)
    rows = []
    if spec:
        title = lambda r: ks.title_of(spec, r)  # noqa: E731
        needle = q.strip().casefold()
        rows = [(i, r) for i, r in enumerate(data[kind]) if not needle or needle in json.dumps(r, ensure_ascii=False).casefold()]
    return render(request, "kahrabo_list.html", workspace="kahrabo", schema=schema, data=data, spec=spec, kind=kind, q=q,
                  rows=rows, title=lambda r: ks.title_of(spec, r), linked=_linked_status(db, kind), errors=store["errors"], error=None)


def _copyable(kind: str, rec: dict, shared) -> list[dict]:
    """Facts that can be copied from the linked shared record into Kahrabo's record."""
    if kind == "universities":
        return [{"key": "nameEn", "label": "Name in English", "shared": shared.name, "kahrabo": rec.get("nameEn")}]
    deadline = shared.application_deadline.isoformat() if shared.application_deadline else None
    lang = next((code for code, name in kf.LANGUAGE_NAMES.items() if name.casefold() == (shared.language or "").casefold()), None)
    tuition = round(shared.tuition_international) if shared.tuition_international is not None else None
    return [
        {"key": "level", "label": "Level", "shared": shared.degree_level, "kahrabo": rec.get("level")},
        {"key": "language", "label": "Language", "shared": lang, "kahrabo": rec.get("language")},
        {"key": "tuitionPerYear", "label": "Tuition per year", "shared": tuition, "kahrabo": rec.get("tuitionPerYear")},
        {"key": "currency", "label": "Currency", "shared": shared.currency, "kahrabo": rec.get("currency")},
        {"key": "deadline", "label": "Deadline", "shared": deadline, "kahrabo": (rec.get("deadline") or None) and rec["deadline"][:10]},
    ]


def _form_page(request, db, store, kind, index, rec, *, errors=None, message="", hashes=None, original_slug=None):
    spec = store["schema"][kind]
    shared = None
    if kind in ("universities", "programmes") and rec.get("slug"):
        model = University if kind == "universities" else Programme
        shared = db.scalar(select(model).where(model.kahrabo_slug == rec["slug"]))
    refs = ks.find_references(store["references"], store["data"], kind, rec["slug"]) if index is not None and rec.get("slug") else []
    heading = ks.title_of(spec, rec) if index is not None else f"New: {spec['label']}"
    return render(request, "kahrabo_form.html", workspace="kahrabo", kind=kind, index=index, spec=spec, rec=rec,
                  schema=store["schema"], data=store["data"], errors=errors or [], message=message, heading=heading,
                  hashes_json=json.dumps(hashes if hashes is not None else store["hashes"]),
                  original_slug=original_slug if original_slug is not None else rec.get("slug"),
                  shared=shared, copyable=_copyable(kind, rec, shared) if shared else [], refs=refs)


def _record_at(store, kind: str, index: str):
    if kind not in store["schema"]:
        raise HTTPException(404)
    if index == "new":
        return None, ks.new_record(store["schema"][kind])
    records = store["data"][kind]
    if not index.isdigit() or int(index) >= len(records):
        raise HTTPException(404, "No such record (the list may have changed). Go back to the list.")
    return int(index), records[int(index)]


@router.get("/edit/{kind}/{index}", response_class=HTMLResponse)
def edit_form(request: Request, kind: str, index: str, db: Session = Depends(get_db)):
    store, error = _store()
    if store is None:
        raise HTTPException(500, error)
    i, rec = _record_at(store, kind, index)
    return _form_page(request, db, store, kind, i, rec)


@router.post("/edit/{kind}/{index}", response_class=HTMLResponse)
async def edit_save(request: Request, kind: str, index: str, db: Session = Depends(get_db)):
    form = await request.form()
    check_csrf(request, str(form.get("csrf", "")))
    store, error = _store()
    if store is None:
        raise HTTPException(500, error)
    i, original = _record_at(store, kind, index)
    spec = store["schema"][kind]
    hashes = json.loads(str(form.get("hashes") or "{}"))
    original_slug = str(form.get("original_slug") or "") or None
    try:
        rec = ks.parse(spec["fields"], form, "f", original)
    except ValueError as exc:
        return _form_page(request, db, store, kind, i, original, errors=[str(exc)], hashes=hashes, original_slug=original_slug)

    copy = str(form.get("copy") or "")
    if copy:  # "Copy" from the shared record: fill the field, show the form again, save nothing
        shared_fields = {c["key"]: c["shared"] for c in _form_page_copyable(db, kind, rec)}
        if copy in shared_fields:
            rec[copy] = shared_fields[copy]
        return _form_page(request, db, store, kind, i, rec, message="Copied. Press Save to keep it.", hashes=hashes,
                          original_slug=original_slug)

    records = list(store["data"][kind])
    if i is None:
        records.append(rec)
    else:
        records[i] = rec
    rename = {"from": original_slug, "to": rec.get("slug")} if i is not None and original_slug and rec.get("slug") != original_slug else None
    result = ks.save(kind, records, hashes, rename)
    body = result["body"]
    if result["status"] != 200:
        return _form_page(request, db, store, kind, i, rec, errors=body.get("errors") or [body.get("error", "Not saved.")],
                          hashes=hashes, original_slug=original_slug)
    if rename and kind in ("universities", "programmes"):  # keep the link to the shared record
        model = University if kind == "universities" else Programme
        db.execute(update(model).where(model.kahrabo_slug == rename["from"]).values(kahrabo_slug=rename["to"]))
        db.commit()
    if kind in ("universities", "programmes") and bool(rec.get("approved")) != bool((original or {}).get("approved")):
        # The "Approved" tick and KrEd-DB's Kahrabo decision stay the same for a linked record.
        model = University if kind == "universities" else Programme
        shared = db.scalar(select(model).where(model.kahrabo_slug == rec.get("slug")))
        if shared is not None:
            review.set_product_status(db, kind, shared.id, "kahrabo",
                                      ProductStatus.approved.value if rec.get("approved") else ProductStatus.unused.value)
    new_index = len(records) - 1 if i is None else i
    note = f"Saved: {', '.join(body['changed']) or 'nothing changed'}" + (f" · {body['renamed']} reference(s) renamed" if body.get("renamed") else "")
    return RedirectResponse(f"/admin/kahrabo/edit/{kind}/{new_index}/saved?" + urlencode({"note": note}), status_code=303)


def _form_page_copyable(db, kind, rec):
    if kind not in ("universities", "programmes") or not rec.get("slug"):
        return []
    model = University if kind == "universities" else Programme
    shared = db.scalar(select(model).where(model.kahrabo_slug == rec["slug"]))
    return _copyable(kind, rec, shared) if shared else []


@router.get("/edit/{kind}/{index}/saved", response_class=HTMLResponse)
def edit_saved(request: Request, kind: str, index: str, note: str = "", db: Session = Depends(get_db)):
    store, error = _store()
    if store is None:
        raise HTTPException(500, error)
    i, rec = _record_at(store, kind, index)
    return _form_page(request, db, store, kind, i, rec, message=note[:500])


@router.post("/edit/{kind}/{index}/delete")
async def edit_delete(request: Request, kind: str, index: str, db: Session = Depends(get_db)):
    form = await request.form()
    check_csrf(request, str(form.get("csrf", "")))
    store, error = _store()
    if store is None:
        raise HTTPException(500, error)
    i, rec = _record_at(store, kind, index)
    if i is None or form.get("confirm") != "yes":
        return RedirectResponse(f"/admin/kahrabo/edit/{kind}/{index}", status_code=303)
    records = [r for n, r in enumerate(store["data"][kind]) if n != i]
    result = ks.save(kind, records, json.loads(str(form.get("hashes") or "{}")))
    if result["status"] != 200:
        body = result["body"]
        return _form_page(request, db, store, kind, i, rec, errors=body.get("errors") or [body.get("error", "Not deleted.")])
    if kind in ("universities", "programmes") and rec.get("slug"):
        review.link_kahrabo(db, kind, None, rec["slug"])
    return RedirectResponse(f"/admin/kahrabo/edit/{kind}", status_code=303)


# ── "To Aplist": one university or programme into Aplist admin's approval window ─────────────

def _facts_from_kahrabo(db: Session, store: dict, kind: str, rec: dict) -> dict:
    """Kahrabo's own facts (used when the record isn't linked to a shared record), in Aplist's terms."""
    uni = rec if kind == "universities" else next((u for u in store["data"]["universities"] if u.get("slug") == rec.get("university")), {})
    code = _country_iso(db).get(uni.get("country", ""))
    country = db.get(Country, code) if code else None
    # English name, else the ISO code (Aplist turns codes into names), else Kahrabo's own name.
    country_name = (country.name_en if country else None) or code or next(
        (c.get("name", "") for c in store["data"]["countries"] if c.get("slug") == uni.get("country")), "")
    facts = {"university": (uni.get("nameEn") or "").strip(), "programme": "", "country": country_name,
             "city": uni.get("city") or "", "level": "", "language": "", "website": kf.official_websites().get(uni.get("slug"), ""),
             "tuition": None, "currency": "", "requirements": ""}
    if kind == "programmes":
        facts.update(programme=rec.get("name") or "", level=rec.get("level") or "", language=kf._language_name(rec.get("language")) or "",
                     tuition=rec.get("tuitionPerYear"), currency=(rec.get("currency") or "").upper())
    return facts


@router.post("/edit/{kind}/{index}/to-aplist")
async def to_aplist(request: Request, kind: str, index: str, db: Session = Depends(get_db)):
    form = await request.form()
    check_csrf(request, str(form.get("csrf", "")))
    if kind not in ("universities", "programmes"):
        raise HTTPException(404)
    store, error = _store()
    if store is None:
        raise HTTPException(500, error)
    i, rec = _record_at(store, kind, index)
    if i is None:
        raise HTTPException(404)
    model = University if kind == "universities" else Programme
    shared = db.scalar(select(model).where(model.kahrabo_slug == rec.get("slug"))) if rec.get("slug") else None
    if shared is not None:
        names = {c.code: c.name_en for c in db.scalars(select(Country)) if c.name_en}
        ref = aplist_sync.ref_of(shared)
        facts = aplist_sync.university_facts(shared, names) if kind == "universities" else aplist_sync.programme_facts(shared, names)
    else:
        ref, facts = None, _facts_from_kahrabo(db, store, kind, rec)
        uni = rec if kind == "universities" else next((u for u in store["data"]["universities"] if u.get("slug") == rec.get("university")), {})
        if not (uni.get("nameEn") or "").strip():
            # University data in Aplist is English only, and an English name lets KrEd-DB match the university it
            # already has instead of making a Russian-named duplicate.
            note = ("Not sent: link this record to a shared record first (Kahrabo → Universities/Programmes → Link), "
                    "or fill “Name in English” of the university.")
            return RedirectResponse(f"/admin/kahrabo/edit/{kind}/{i}/saved?" + urlencode({"note": note}), status_code=303)
    try:
        aplist_sync.send_to_aplist(ref, facts)
        note = "Sent to Aplist: it now waits in Aplist admin → Одобрение." + ("" if ref else " (Not linked to a shared record: KrEd-DB gets a record once you approve it and run Sync with Aplist.)")
    except aplist_sync.AplistError as exc:
        note = f"Not sent: {exc}"
    return RedirectResponse(f"/admin/kahrabo/edit/{kind}/{i}/saved?" + urlencode({"note": note}), status_code=303)
