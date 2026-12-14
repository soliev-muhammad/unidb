"""The review queue of the All data workspace: reviews the facts (`status`: pending, approved, later
review, rejected). Aplist's own approvals happen in Aplist admin (see unidb/aplist_sync.py)."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import review
from ..models import STATUSES, Programme, Status, University
from .common import PAGE_SIZE, latest_changes, render, sources_of

MODES = {
    # workspace: (status column name, statuses, default status, base URL)
    "all": ("status", STATUSES, "pending", "/admin"),
}


def queue_page(request: Request, db: Session, workspace: str, what: str, status: str, country: str, q: str,
               university: int | None, page: int, message: str = ""):
    column_name, statuses, _default, base = MODES[workspace]
    what = what if what in review.MODELS else "universities"
    model = review.MODELS[what][0]
    column = getattr(model, column_name)
    query = select(model)
    if what == "programmes":
        query = query.join(University, Programme.university_id == University.id)
        if university:
            query = query.where(Programme.university_id == university)
    if workspace != "all":
        query = query.where(model.status != Status.rejected.value)
    if status in statuses:
        query = query.where(column == status)
    else:
        status = "all"
        if workspace == "all":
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
    waiting_programmes: dict[int, int] = {}
    if what == "universities" and ids:
        waiting = ([Status.pending.value, Status.later_review.value] if workspace == "all" else ["unused", "pending"])
        pcol = getattr(Programme, column_name)
        cond = [Programme.university_id.in_(ids), pcol.in_(waiting)]
        if workspace != "all":
            cond.append(Programme.status != Status.rejected.value)
        waiting_programmes = dict(db.execute(select(Programme.university_id, func.count()).where(*cond)
                                             .group_by(Programme.university_id)).all())

    def count_query(m):
        cq = select(getattr(m, column_name), func.count())
        if workspace != "all":
            cq = cq.where(m.status != Status.rejected.value)
        return dict(db.execute(cq.group_by(getattr(m, column_name))).all())

    counts = {w: count_query(m) for w, (m, _, _) in review.MODELS.items()}
    countries = db.execute(select(University.country, func.max(University.country_name), func.count())
                           .where(University.country.is_not(None)).group_by(University.country)
                           .order_by(func.max(University.country_name))).all()
    params = {"what": what, "status": status, "country": country, "q": q, **({"university": university} if university else {})}
    return render(request, "queue.html", workspace=workspace, base=base, message=message, column=column_name, default_status=_default,
                  what=what, status=status, country=country, q=q, university=university,
                  items=items, total=total, page=page, pages=max(1, -(-total // PAGE_SIZE)),
                  changes=latest_changes(db, kind, ids), sources=sources_of(db, kind, ids),
                  waiting_programmes=waiting_programmes, counts=counts, countries=countries, statuses=statuses,
                  page_url=lambda p: f"{base}?" + urlencode({**params, "page": p}),
                  back=f"{base}?" + urlencode({**params, "page": page}))
