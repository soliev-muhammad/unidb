"""Sync with Aplist (14 Dec 2026): KrEd-DB is the one database; Aplist admin is Aplist's own window on it.

KrEd-DB runs on this PC and Aplist online, so Aplist can't reach KrEd-DB: KrEd-DB calls Aplist
({APLIST_URL}/api/kred/..., Authorization: Bearer APLIST_TOKEN, the same secret as Aplist's KRED_TOKEN).
One sync does, in this order:
  1. fetch the entries approved in Aplist admin that KrEd-DB doesn't have yet (users' own universities
     and Kahrabo entries sent without a shared record), create or match them as source "aplist"
     with approved facts, and send back their refs so Aplist links each template to its record;
  2. send Aplist a copy of every record that isn't rejected (facts in Aplist's terms, in batches),
     then "finish", which removes from Aplist's copy what KrEd-DB no longer has.
Aplist uses the copy for "From KrEd-DB" (search and add) and for "KrEd-DB has a newer value" offers.

"To Aplist" in the Kahrabo editor (send_to_aplist) puts one record into Aplist's approval window.

Run:  python -m unidb.aplist_sync      (or "Sync with Aplist" in KrEd-DB, All data)
"""
from __future__ import annotations

import hashlib
import sys
import uuid
from dataclasses import dataclass, field

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from . import config
from .ingest import Ingestor, ProgrammeData, UniversityData, norm_name
from .models import DEGREE_LEVELS, Country, Programme, Status, University, utcnow

SOURCE = "aplist"
UNIVERSITY_PREFIX = "uni:"  # source ids of universities made only as the parent of an approved programme
BATCH = 2000


class AplistError(Exception):
    pass


@dataclass
class SyncResult:
    created: int = 0
    linked: int = 0
    sent: int = 0
    removed: int = 0
    refused: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        text = (f"{self.created} approved entr{'y' if self.created == 1 else 'ies'} from Aplist added to KrEd-DB, "
                f"{self.sent} records sent to Aplist, {self.removed} removed from Aplist's copy")
        return text + (f", {len(self.refused)} refused by Aplist" if self.refused else "")


# ── Facts in Aplist's terms ─────────────────────────────────────────────────

def ref_of(entity) -> str:
    return f"unidb:{'programme' if isinstance(entity, Programme) else 'university'}:{entity.id}"


def _country_names(session: Session) -> dict[str, str]:
    return {c.code: c.name_en for c in session.scalars(select(Country)) if c.name_en}


def university_facts(u: University, names: dict[str, str]) -> dict:
    # The English name; without one, the ISO code (Aplist turns codes into names).
    return {"university": u.name, "programme": "", "country": names.get(u.country or "") or u.country_name or u.country or "",
            "city": u.city or "", "level": "", "language": "", "website": u.website or "", "tuition": None,
            "currency": "", "requirements": ""}


def programme_facts(p: Programme, names: dict[str, str]) -> dict:
    tuition = round(p.tuition_international) if p.tuition_international is not None else None
    return {**university_facts(p.university, names), "programme": p.name, "level": p.degree_level or "",
            "language": p.language or "", "tuition": tuition, "currency": (p.currency or "").upper(),
            "requirements": (p.requirements or "")[:2000]}


# ── Talking to Aplist ───────────────────────────────────────────────────────

def _call(client: httpx.Client, method: str, action: str, body: dict | None = None) -> dict:
    if not config.APLIST_TOKEN:
        raise AplistError("APLIST_TOKEN is not set in unidb/.env (it must equal KRED_TOKEN in Aplist's .env).")
    url = f"{config.APLIST_URL}/api/kred/{action}"
    try:
        r = client.request(method, url, json=body, headers={"Authorization": f"Bearer {config.APLIST_TOKEN}"})
    except httpx.HTTPError as exc:
        raise AplistError(f"Aplist is not reachable at {config.APLIST_URL} ({exc.__class__.__name__}).") from None
    if r.status_code == 404:
        raise AplistError(f"Aplist answers 404 at {url}: is KRED_TOKEN set in Aplist (and is it the new version)?")
    if r.status_code == 401:
        raise AplistError("Aplist refused the token: APLIST_TOKEN must equal Aplist's KRED_TOKEN.")
    if r.status_code >= 400:
        raise AplistError(f"Aplist answered HTTP {r.status_code} at {url}: {r.text[:300]}")
    return r.json()


def _client(client: httpx.Client | None) -> tuple[httpx.Client, bool]:
    return (client, False) if client is not None else (httpx.Client(timeout=max(config.HTTP_TIMEOUT, 60)), True)


# ── 1. Approved in Aplist → KrEd-DB ─────────────────────────────────────────

def _country_code(session: Session, name: str) -> tuple[str | None, str | None]:
    wanted = (name or "").strip().casefold()
    if not wanted:
        return None, None
    for c in session.scalars(select(Country)):
        if wanted in {(c.name_en or "").casefold(), (c.name_ru or "").casefold(), c.code.casefold()}:
            return c.code, c.name_en or name
    return None, name.strip()


def _approve(entity) -> None:
    if entity.status != Status.approved.value:
        entity.status = Status.approved.value  # Sam approved it in Aplist admin
        entity.reviewed_at = utcnow()


def take_approved(session: Session, items: list[dict]) -> list[dict]:
    """Creates (or matches) a record for each approved entry. Returns [{key, ref}] for Aplist."""
    ing = Ingestor(session, SOURCE)
    made: list[tuple[str, object]] = []
    for item in items:
        f, key = item.get("facts") or {}, item.get("key")
        if not key or not (f.get("university") or "").strip():
            continue
        code, country_name = _country_code(session, f.get("country", ""))
        if item.get("country_code"):  # Aplist's ISO code wins (KrEd-DB may not know every English name)
            code, country_name = str(item["country_code"]).upper(), country_name or f.get("country")
        uni_data = UniversityData(source_id=key, name=f["university"], country=code, country_name=country_name,
                                  city=f.get("city") or None, website=f.get("website") or None)
        if not (f.get("programme") or "").strip():
            entity = ing.university(uni_data)
        else:
            # The university part: one per university + country, shared by its programmes.
            uni_data.source_id = UNIVERSITY_PREFIX + hashlib.sha256(
                f"{norm_name(uni_data.name)}|{code or norm_name(country_name)}".encode()).hexdigest()[:24]
            parent = ing.university(uni_data)
            level = f.get("level") or None
            tuition = f.get("tuition")
            entity = ing.programme(ProgrammeData(
                source_id=key, university_source_id=uni_data.source_id, name=f["programme"],
                degree_level=level if level in DEGREE_LEVELS else ("other" if level else None), language=f.get("language") or None,
                tuition_international=float(tuition) if isinstance(tuition, (int, float)) else None,
                currency=f.get("currency") or None, requirements=f.get("requirements") or None))
            if parent is not None:
                _approve(parent)
        if entity is not None:
            _approve(entity)
            made.append((key, entity))
    ing.finish()
    return [{"key": key, "ref": ref_of(entity)} for key, entity in made]


# ── 2. KrEd-DB's copy → Aplist ──────────────────────────────────────────────

def records_for_aplist(session: Session):
    """Every university and programme that isn't rejected, as {ref, status, facts}."""
    names = _country_names(session)
    rejected = Status.rejected.value
    for u in session.scalars(select(University).where(University.status != rejected).order_by(University.id)):
        yield {"ref": ref_of(u), "status": u.status, "facts": university_facts(u, names)}
    query = (select(Programme).join(University, Programme.university_id == University.id)
             .where(Programme.status != rejected, University.status != rejected)
             .options(joinedload(Programme.university)).order_by(Programme.id))
    for p in session.scalars(query):
        yield {"ref": ref_of(p), "status": p.status, "facts": programme_facts(p, names)}


def run(session: Session, client: httpx.Client | None = None) -> SyncResult:
    client, own = _client(client)
    result = SyncResult()
    try:
        approved = _call(client, "GET", "approved").get("items", [])
        if approved:
            acks = take_approved(session, approved)
            result.created = len(acks)
            result.linked = _call(client, "POST", "ack", {"items": acks}).get("linked", 0)

        sync_id = uuid.uuid4().hex
        batch: list[dict] = []
        for rec in records_for_aplist(session):
            batch.append(rec)
            if len(batch) == BATCH:
                answer = _call(client, "POST", "records", {"sync_id": sync_id, "items": batch})
                result.sent += answer.get("stored", 0)
                result.refused += answer.get("refused", [])
                batch = []
        if batch:
            answer = _call(client, "POST", "records", {"sync_id": sync_id, "items": batch})
            result.sent += answer.get("stored", 0)
            result.refused += answer.get("refused", [])
        result.removed = _call(client, "POST", "finish", {"sync_id": sync_id}).get("removed", 0)
    finally:
        if own:
            client.close()
    return result


# ── "To Aplist" (Kahrabo editor) ────────────────────────────────────────────

def send_to_aplist(ref: str | None, facts: dict, client: httpx.Client | None = None) -> None:
    """One record into Aplist admin's approval window."""
    client, own = _client(client)
    try:
        answer = _call(client, "POST", "inbox", {"items": [{"ref": ref, "facts": facts}]})
    finally:
        if own:
            client.close()
    if not answer.get("queued"):
        raise AplistError("Aplist did not accept it (a university name is needed).")


if __name__ == "__main__":
    from .db import get_session, init_db
    init_db()
    with get_session() as s:
        try:
            print(f"Sync with Aplist: {run(s)}")
        except AplistError as exc:
            print(exc)
            sys.exit(1)
