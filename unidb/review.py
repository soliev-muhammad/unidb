"""What the admin page can do to a record. Every change is written to `history`."""
from __future__ import annotations

from datetime import date

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .ingest import clean, snapshot
from .models import (PRODUCT_STATUSES, PRODUCTS, PROGRAMME_FIELDS, UNIVERSITY_FIELDS, History, ProductStatus,
                     Programme, SourceRecord, Status, University, utcnow)

MODELS = {"universities": (University, "university", UNIVERSITY_FIELDS),
          "programmes": (Programme, "programme", PROGRAMME_FIELDS)}

# Fields the edit form offers (country_name follows the country code; source_url is the source's).
EDITABLE = {
    "universities": ["name", "country", "country_name", "city", "website", "logo_url"],
    "programmes": ["name", "degree_level", "language", "tuition_international", "currency",
                   "application_deadline", "requirements"],
}


def _record_history(session: Session, entity, kind: str, fields: list[str], reason: str,
                    old_status: str, old_values: dict) -> None:
    session.add(History(
        kind=kind, reason=reason,
        university_id=entity.id if kind == "university" else None,
        programme_id=entity.id if kind == "programme" else None,
        old_status=old_status, new_status=entity.status,
        old_values=old_values, new_values=snapshot(entity, fields),
    ))


def set_status(session: Session, what: str, record_id: int, status: str) -> None:
    model, kind, fields = MODELS[what]
    entity = session.get(model, record_id)
    if entity is None or status not in {s.value for s in Status}:
        raise ValueError("unknown record or status")
    if entity.status != status:
        old_status, old_values = entity.status, snapshot(entity, fields)
        entity.status = status
        entity.reviewed_at = utcnow()
        session.flush()
        _record_history(session, entity, kind, fields, "review", old_status, old_values)
    session.commit()


def approve_university_with_programmes(session: Session, university_id: int) -> int:
    """Approve the university and every programme of it that is pending or set aside for later.
    Rejected programmes stay rejected. Returns how many records changed."""
    uni = session.get(University, university_id)
    if uni is None:
        raise ValueError("unknown university")
    changed = 0
    targets = [("universities", uni)] if uni.status != Status.approved.value else []
    targets += [("programmes", p) for p in session.scalars(
        select(Programme).where(Programme.university_id == university_id,
                                Programme.status.in_([Status.pending.value, Status.later_review.value])))]
    for what, entity in targets:
        _, kind, fields = MODELS[what]
        old_status, old_values = entity.status, snapshot(entity, fields)
        entity.status = Status.approved.value
        entity.reviewed_at = utcnow()
        session.flush()
        _record_history(session, entity, kind, fields, "review", old_status, old_values)
        changed += 1
    session.commit()
    return changed


def parse_value(field: str, raw: str):
    """Form text → the right type. Raises ValueError with a readable message."""
    value = clean(raw)
    if value is None:
        return None
    if field == "tuition_international":
        try:
            return float(value.replace(",", "").replace(" ", ""))
        except ValueError:
            raise ValueError("Tuition must be a number, e.g. 12500") from None
    if field == "application_deadline":
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError("Deadline must be a date like 2027-05-15") from None
    if field in ("country", "currency"):
        return value.upper()
    return value


def edit(session: Session, what: str, record_id: int, form: dict, *, approve: bool, unlock: list[str]) -> None:
    """Save hand-made corrections. Changed fields are locked so imports never overwrite them."""
    model, kind, fields = MODELS[what]
    entity = session.get(model, record_id)
    if entity is None:
        raise ValueError("unknown record")
    new_values = {f: parse_value(f, form.get(f, "")) for f in EDITABLE[what]}
    if not new_values["name"]:
        raise ValueError("Name cannot be empty")
    old_status, old_values = entity.status, snapshot(entity, fields)
    locked = set(entity.locked_fields or [])
    for field, value in new_values.items():
        if getattr(entity, field) != value:
            setattr(entity, field, value)
            locked.add(field)
    locked -= set(unlock)
    entity.locked_fields = sorted(locked)
    entity.status = Status.approved.value if approve else Status.later_review.value
    entity.reviewed_at = utcnow()
    session.flush()
    _record_history(session, entity, kind, fields, "manual_edit", old_status, old_values)
    session.commit()


# ── Kahrabo / Aplist approval ────────────────────────────────────────────────

def _approve_facts(session: Session, entity, kind: str, fields: list[str]) -> None:
    """Approving a record for a product also marks its facts as reviewed."""
    if entity.status != Status.approved.value:
        old_status, old_values = entity.status, snapshot(entity, fields)
        entity.status = Status.approved.value
        entity.reviewed_at = utcnow()
        session.flush()
        _record_history(session, entity, kind, fields, "review", old_status, old_values)


def _set_product(session: Session, entity, kind: str, fields: list[str], product: str, status: str) -> bool:
    column = f"{product}_status"
    old = getattr(entity, column)
    if status == ProductStatus.approved.value:
        _approve_facts(session, entity, kind, fields)
        if kind == "programme":  # a programme needs its university's facts too
            _approve_facts(session, entity.university, "university", UNIVERSITY_FIELDS)
    if old == status:
        return False
    setattr(entity, column, status)
    session.flush()
    session.add(History(kind=kind, reason="product_review", product=product,
                        university_id=entity.id if kind == "university" else None,
                        programme_id=entity.id if kind == "programme" else None,
                        old_status=old, new_status=status))
    return True


def set_product_status(session: Session, what: str, record_id: int, product: str, status: str) -> None:
    model, kind, fields = MODELS[what]
    entity = session.get(model, record_id)
    if entity is None or product not in PRODUCTS or status not in PRODUCT_STATUSES:
        raise ValueError("unknown record, product or status")
    _set_product(session, entity, kind, fields, product, status)
    session.commit()


def approve_for_product_with_programmes(session: Session, university_id: int, product: str) -> int:
    """Approve the university and its programmes for one product. Programmes whose facts were
    rejected, or that this product rejected, are left alone. Returns how many records changed."""
    uni = session.get(University, university_id)
    if uni is None or product not in PRODUCTS:
        raise ValueError("unknown university or product")
    changed = int(_set_product(session, uni, "university", UNIVERSITY_FIELDS, product, ProductStatus.approved.value))
    column = getattr(Programme, f"{product}_status")
    for prog in session.scalars(select(Programme).where(
            Programme.university_id == university_id, Programme.status != Status.rejected.value,
            column.in_([ProductStatus.unused.value, ProductStatus.pending.value]))):
        changed += _set_product(session, prog, "programme", PROGRAMME_FIELDS, product, ProductStatus.approved.value)
    session.commit()
    return changed


# ── Link to the Kahrabo website's records ────────────────────────────────────

def link_kahrabo(session: Session, what: str, record_id: int | None, slug: str) -> None:
    """Link a Kahrabo slug to one record (record_id None = unlink). A slug links to one record only."""
    model = MODELS[what][0]
    session.execute(update(model).where(model.kahrabo_slug == slug).values(kahrabo_slug=None))
    if record_id is not None:
        entity = session.get(model, record_id)
        if entity is None:
            raise ValueError("unknown record")
        entity.kahrabo_slug = slug
    session.commit()


# ── Permanent delete ─────────────────────────────────────────────────────────

def delete_permanently(session: Session, what: str, record_id: int) -> str:
    """Delete a record for good (a university takes its programmes with it). Its source records
    stay, marked no_reimport, so the next import does not bring it back. A history row keeps the
    old values. Returns the deleted record's name."""
    model, kind, fields = MODELS[what]
    entity = session.get(model, record_id)
    if entity is None:
        raise ValueError("unknown record")
    victims = [(kind, entity, fields)]
    if kind == "university":
        victims += [("programme", p, PROGRAMME_FIELDS) for p in entity.programmes]
    for k, e, f in victims:
        id_col = SourceRecord.university_id if k == "university" else SourceRecord.programme_id
        session.execute(update(SourceRecord).where(id_col == e.id)
                        .values(no_reimport=True, university_id=None, programme_id=None))
        hist_col = History.university_id if k == "university" else History.programme_id
        session.execute(update(History).where(hist_col == e.id).values(**{hist_col.key: None}))
        session.add(History(kind=k, reason="deleted", old_status=e.status,
                            old_values={**snapshot(e, f), "id": e.id, "source": e.source, "source_id": e.source_id}))
    name = entity.name
    session.flush()
    session.expire_all()
    session.delete(session.get(model, record_id))
    session.commit()
    return name
