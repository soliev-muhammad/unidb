"""The import engine shared by every importer.

An importer only fetches and translates data into UniversityData / ProgrammeData. This module
decides what happens to each record:

1. Known record (same source + source_id seen before):
   - same data hash  → nothing changes (a rejected record stays rejected, an approved one approved)
   - different hash  → the old version goes to `history`, fields are updated and the record goes
                       back to `pending`, whatever its status was.
2. New record from this source, but the university already exists (same website domain, or same
   name in the same country) → the source is linked to it; empty fields are filled in.
3. Otherwise → a new record with status `pending`.

Fields an admin edited by hand (locked_fields) are never overwritten by an import.
Whenever a record goes back to `pending`, an approval for Kahrabo or Aplist goes back to `pending`
too, so the change is looked at before the products use it.
A record that was permanently deleted keeps its source records with `no_reimport`, and is skipped.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .models import (PRODUCTS, PROGRAMME_FIELDS, UNIVERSITY_FIELDS, History, ProductStatus, Programme, SourceRecord,
                     Status, University, utcnow)


# ── What importers produce ───────────────────────────────────────────────────

@dataclass
class UniversityData:
    source_id: str
    name: str
    country: str | None = None  # ISO 3166-1 alpha-2
    country_name: str | None = None
    city: str | None = None
    website: str | None = None
    logo_url: str | None = None
    source_url: str | None = None  # the record's page at the source, for the review card
    domains: list[str] = field(default_factory=list)  # extra web domains, used only to find duplicates
    extra: dict = field(default_factory=dict)  # other source facts worth showing on the review card


@dataclass
class ProgrammeData:
    source_id: str
    university_source_id: str  # the university's source_id in the same source
    name: str
    degree_level: str | None = None
    language: str | None = None
    tuition_international: float | None = None
    currency: str | None = None
    application_deadline: date | None = None
    requirements: str | None = None
    source_url: str | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class ImportStats:
    created: int = 0
    changed: int = 0
    unchanged: int = 0
    linked: int = 0  # matched an existing university from another source
    skipped: int = 0

    def __str__(self) -> str:
        return (f"{self.created} new, {self.changed} changed, {self.unchanged} unchanged, "
                f"{self.linked} linked to existing, {self.skipped} skipped")


# ── Helpers ──────────────────────────────────────────────────────────────────

def clean(value):
    """Empty strings become None; text is trimmed."""
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _json_default(value):
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"not JSON serialisable: {value!r}")


def to_json(data: dict) -> dict:
    """A plain JSON-safe copy (dates as text), as stored in source_records and history."""
    return json.loads(json.dumps(data, default=_json_default))


def data_hash(data: dict) -> str:
    """Fingerprint of the source data. Key order does not matter."""
    text = json.dumps(data, sort_keys=True, ensure_ascii=False, default=_json_default)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def host_of(url: str | None) -> str | None:
    """'https://www.RTU.lv/en/' → 'rtu.lv'."""
    if not url:
        return None
    if "://" not in url:
        url = "http://" + url
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return None
    host = host.removeprefix("www.")
    return host or None


def norm_name(name: str | None) -> str:
    """For matching only: lower case, no accents or punctuation, no leading 'the'."""
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    text = re.sub(r"[^\w\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.removeprefix("the ")


def back_to_pending(entity) -> None:
    """The facts changed: review them again, and so must each product that had approved them."""
    entity.status = Status.pending.value
    for product in PRODUCTS:
        if getattr(entity, f"{product}_status") == ProductStatus.approved.value:
            setattr(entity, f"{product}_status", ProductStatus.pending.value)


def snapshot(entity, fields: list[str]) -> dict:
    return to_json({f: getattr(entity, f) for f in fields})


# ── The engine ───────────────────────────────────────────────────────────────

class Ingestor:
    """Writes one importer's records. Create one per import run and call finish() at the end."""

    BATCH = 1000

    def __init__(self, session: Session, source: str):
        self.session = session
        self.source = source
        self.stats = ImportStats()
        self._pending_writes = 0
        # Indexes for finding a university that another source already created.
        # (Loading all universities first also lets the records below find theirs without extra queries.)
        self.by_host: dict[str, University] = {}
        self.by_name: dict[tuple[str, str], University] = {}
        universities = {uni.id: uni for uni in session.scalars(select(University))}
        # Everything this source sent before, by (kind, source_id).
        self.records: dict[tuple[str, str], SourceRecord] = {
            (r.kind, r.source_id): r
            for r in session.scalars(select(SourceRecord).where(SourceRecord.source == source)
                                     .options(selectinload(SourceRecord.programme)))
        }
        for uni in universities.values():
            self._index(uni, [])
        for uni_id, data in session.execute(
                select(SourceRecord.university_id, SourceRecord.data).where(SourceRecord.kind == "university")):
            if uni_id in universities:
                for d in (data or {}).get("domains", []):
                    self.by_host.setdefault(d, universities[uni_id])

    def _index(self, uni: University, domains: list[str]) -> None:
        for h in [host_of(uni.website), *domains]:
            if h:
                self.by_host.setdefault(h, uni)
        if uni.country:
            self.by_name.setdefault((norm_name(uni.name), uni.country), uni)

    def _find_existing(self, values: dict, domains: list[str]) -> University | None:
        """Uses the cleaned values (e.g. country already upper-case), so 'lv' matches 'LV'."""
        for h in [host_of(values["website"]), *domains]:
            if h and h in self.by_host:
                return self.by_host[h]
        if values["country"]:
            return self.by_name.get((norm_name(values["name"]), values["country"]))
        return None

    def _wrote(self) -> None:
        self._pending_writes += 1
        if self._pending_writes >= self.BATCH:
            self.session.commit()
            self._pending_writes = 0

    def _history(self, entity, kind: str, reason: str, fields: list[str], old_values: dict,
                 old_status: str, old_source: dict | None, new_source: dict | None) -> None:
        self.session.add(History(
            kind=kind, reason=reason, source=self.source,
            university_id=entity.id if kind == "university" else None,
            programme_id=entity.id if kind == "programme" else None,
            old_status=old_status, new_status=entity.status,
            old_values=old_values, new_values=snapshot(entity, fields),
            old_source_data=old_source, new_source_data=new_source,
        ))

    def _apply(self, entity, values: dict, owner: bool) -> None:
        """Copy values onto the record. The source that created it may change filled fields;
        other sources only fill empty ones. Locked fields are never touched."""
        locked = set(entity.locked_fields or [])
        for key, value in values.items():
            if key in locked or value is None:
                continue
            if owner or getattr(entity, key) in (None, ""):
                setattr(entity, key, value)

    # -- universities ---------------------------------------------------------

    def university(self, data: UniversityData) -> University | None:
        values = {f: clean(getattr(data, f)) for f in UNIVERSITY_FIELDS}
        if values["country"]:
            values["country"] = values["country"].upper()
        if not values["name"]:
            self.stats.skipped += 1
            return None
        domains = sorted({d.lower().removeprefix("www.") for d in data.domains if d})
        source_data = to_json({**values, "source_url": clean(data.source_url), "domains": domains, **data.extra})
        digest = data_hash(source_data)
        key = ("university", data.source_id)
        rec = self.records.get(key)
        now = utcnow()
        if rec is not None and rec.no_reimport:
            self.stats.skipped += 1  # permanently deleted by the admin
            return None

        if rec is not None and rec.university is not None:
            uni = rec.university
            rec.last_seen = now
            if rec.data_hash == digest:
                self.stats.unchanged += 1
                return uni
            old_values, old_status, old_source = snapshot(uni, UNIVERSITY_FIELDS), uni.status, rec.data
            self._apply(uni, values, owner=(uni.source == self.source and uni.source_id == data.source_id))
            back_to_pending(uni)
            uni.updated_at = now
            rec.data, rec.data_hash, rec.source_url = source_data, digest, clean(data.source_url)
            self.session.flush()
            self._history(uni, "university", "source_changed", UNIVERSITY_FIELDS, old_values, old_status, old_source, source_data)
            self.stats.changed += 1
            self._wrote()
            return uni

        uni = self._find_existing(values, domains)
        if uni is not None:
            # Another source already has this university: link to it and fill gaps.
            old_values, old_status = snapshot(uni, UNIVERSITY_FIELDS), uni.status
            self._apply(uni, values, owner=False)
            filled = snapshot(uni, UNIVERSITY_FIELDS) != old_values
            if filled:
                back_to_pending(uni)
                uni.updated_at = now
            rec = SourceRecord(kind="university", source=self.source, source_id=data.source_id, university=uni,
                               data=source_data, data_hash=digest, source_url=clean(data.source_url))
            self.session.add(rec)
            self.records[key] = rec
            self._index(uni, domains)
            if filled:
                self.session.flush()
                self._history(uni, "university", "source_added", UNIVERSITY_FIELDS, old_values, old_status, None, source_data)
            self.stats.linked += 1
            self._wrote()
            return uni

        uni = University(**values, source=self.source, source_id=data.source_id, status=Status.pending.value,
                         locked_fields=[])
        rec = SourceRecord(kind="university", source=self.source, source_id=data.source_id, university=uni,
                           data=source_data, data_hash=digest, source_url=clean(data.source_url))
        self.session.add_all([uni, rec])
        self.records[key] = rec
        self._index(uni, domains)
        self.stats.created += 1
        self._wrote()
        return uni

    # -- programmes -----------------------------------------------------------

    def programme(self, data: ProgrammeData) -> Programme | None:
        parent = self.records.get(("university", data.university_source_id))
        if parent is None or parent.university is None:
            self.stats.skipped += 1  # the importer must send the university first
            return None
        values = {f: clean(getattr(data, f)) for f in PROGRAMME_FIELDS}
        if not values["name"]:
            self.stats.skipped += 1
            return None
        source_data = to_json({**values, "university_source_id": data.university_source_id, **data.extra})
        digest = data_hash(source_data)
        key = ("programme", data.source_id)
        rec = self.records.get(key)
        now = utcnow()
        if rec is not None and rec.no_reimport:
            self.stats.skipped += 1
            return None

        if rec is not None and rec.programme is not None:
            prog = rec.programme
            rec.last_seen = now
            if rec.data_hash == digest:
                self.stats.unchanged += 1
                return prog
            old_values, old_status, old_source = snapshot(prog, PROGRAMME_FIELDS), prog.status, rec.data
            self._apply(prog, values, owner=True)
            back_to_pending(prog)
            prog.updated_at = now
            rec.data, rec.data_hash, rec.source_url = source_data, digest, values["source_url"]
            self.session.flush()
            self._history(prog, "programme", "source_changed", PROGRAMME_FIELDS, old_values, old_status, old_source, source_data)
            self.stats.changed += 1
            self._wrote()
            return prog

        prog = Programme(**values, university=parent.university, source=self.source, source_id=data.source_id,
                         status=Status.pending.value, locked_fields=[])
        rec = SourceRecord(kind="programme", source=self.source, source_id=data.source_id, programme=prog,
                           data=source_data, data_hash=digest, source_url=values["source_url"])
        self.session.add_all([prog, rec])
        self.records[key] = rec
        self.stats.created += 1
        self._wrote()
        return prog

    def finish(self) -> ImportStats:
        self.session.commit()
        return self.stats


__all__ = ["UniversityData", "ProgrammeData", "ImportStats", "Ingestor", "data_hash", "host_of", "norm_name", "asdict"]
