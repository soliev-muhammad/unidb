"""The database tables.

universities ─┬─< programmes
              │
source_records   one row per (source, record in that source): which university or programme it
                 belongs to, the last data the source sent, and a hash of that data. A university
                 can have several (e.g. Wikidata and Hipo both list it); this is how duplicates
                 are avoided and how changes are noticed.
history          the previous version of a record each time a source changed it, an admin
                 edited it, or its status changed.
"""
from __future__ import annotations

import enum
from datetime import date, datetime, timezone

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Status(str, enum.Enum):
    pending = "pending"
    approved = "approved"
    later_review = "later_review"
    rejected = "rejected"


STATUSES = [s.value for s in Status]

# Per product: may Kahrabo / Aplist use this record? `status` above says whether the facts are reviewed.
class ProductStatus(str, enum.Enum):
    unused = "unused"      # nobody decided yet
    pending = "pending"    # was approved, then a source changed it: look again
    approved = "approved"
    rejected = "rejected"


PRODUCT_STATUSES = [s.value for s in ProductStatus]
PRODUCTS = ["kahrabo"]  # Aplist decides in its own admin since 14 Dec 2026 (aplist_status kept, unused)


class Base(DeclarativeBase):
    pass


class University(Base):
    __tablename__ = "universities"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(500))
    country: Mapped[str | None] = mapped_column(String(2), index=True)  # ISO 3166-1 alpha-2, e.g. "LV"
    country_name: Mapped[str | None] = mapped_column(String(200))
    city: Mapped[str | None] = mapped_column(String(200))
    website: Mapped[str | None] = mapped_column(String(500))
    logo_url: Mapped[str | None] = mapped_column(String(1000))
    # The source that first created the record. Other sources may add to it (see source_records).
    source: Mapped[str] = mapped_column(String(50))
    source_id: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default=Status.pending.value, index=True)
    kahrabo_status: Mapped[str] = mapped_column(String(20), default=ProductStatus.unused.value, index=True)
    aplist_status: Mapped[str] = mapped_column(String(20), default=ProductStatus.unused.value, index=True)
    # The record's slug in the Kahrabo website's data (website/src/data/universities.json), if linked.
    kahrabo_slug: Mapped[str | None] = mapped_column(String(200), index=True)
    # Fields an admin corrected by hand: imports never overwrite them.
    locked_fields: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    programmes: Mapped[list[Programme]] = relationship(back_populates="university", cascade="all, delete-orphan")
    sources: Mapped[list[SourceRecord]] = relationship(back_populates="university")

    __table_args__ = (UniqueConstraint("source", "source_id", name="uq_university_source"),)


class Programme(Base):
    __tablename__ = "programmes"

    id: Mapped[int] = mapped_column(primary_key=True)
    university_id: Mapped[int] = mapped_column(ForeignKey("universities.id"), index=True)
    name: Mapped[str] = mapped_column(String(500))
    # Same values as Aplist's LEVELS (unitracking/src/lib/domain.ts), so Aplist can read them as-is.
    degree_level: Mapped[str | None] = mapped_column(String(50))  # see DEGREE_LEVELS
    language: Mapped[str | None] = mapped_column(String(100))
    tuition_international: Mapped[float | None] = mapped_column(Float)  # per year
    currency: Mapped[str | None] = mapped_column(String(3))
    application_deadline: Mapped[date | None] = mapped_column(Date)
    requirements: Mapped[str | None] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(String(1000))
    source: Mapped[str] = mapped_column(String(50))
    source_id: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default=Status.pending.value, index=True)
    kahrabo_status: Mapped[str] = mapped_column(String(20), default=ProductStatus.unused.value, index=True)
    aplist_status: Mapped[str] = mapped_column(String(20), default=ProductStatus.unused.value, index=True)
    kahrabo_slug: Mapped[str | None] = mapped_column(String(200), index=True)  # programmes.json slug
    locked_fields: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    university: Mapped[University] = relationship(back_populates="programmes")
    sources: Mapped[list[SourceRecord]] = relationship(back_populates="programme")

    __table_args__ = (UniqueConstraint("source", "source_id", name="uq_programme_source"),)


class SourceRecord(Base):
    __tablename__ = "source_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # "university" or "programme"
    source: Mapped[str] = mapped_column(String(50))
    source_id: Mapped[str] = mapped_column(String(200))
    university_id: Mapped[int | None] = mapped_column(ForeignKey("universities.id"), index=True)
    programme_id: Mapped[int | None] = mapped_column(ForeignKey("programmes.id"), index=True)
    data: Mapped[dict] = mapped_column(JSON)  # what the source sent last time (the fields we use)
    data_hash: Mapped[str] = mapped_column(String(64))
    source_url: Mapped[str | None] = mapped_column(String(1000))
    # Set when the record was permanently deleted: later imports skip it instead of re-creating it.
    no_reimport: Mapped[bool] = mapped_column(Boolean, default=False)
    # Source "aplist-user" only: how many Aplist users added this (kept out of the data hash on purpose,
    # so a new user adding it does not send the record back for review).
    lead_users: Mapped[int | None] = mapped_column(Integer)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    university: Mapped[University | None] = relationship(back_populates="sources")
    programme: Mapped[Programme | None] = relationship(back_populates="sources")

    __table_args__ = (UniqueConstraint("kind", "source", "source_id", name="uq_source_record"),)


class Country(Base):
    """One row per country. The region comes from regions.py (worked out from the code)."""
    __tablename__ = "countries"

    code: Mapped[str] = mapped_column(String(2), primary_key=True)  # ISO 3166-1 alpha-2
    name_en: Mapped[str | None] = mapped_column(String(200))
    name_ru: Mapped[str | None] = mapped_column(String(200))
    region: Mapped[str | None] = mapped_column(String(100), index=True)
    kahrabo_slug: Mapped[str | None] = mapped_column(String(100))  # e.g. "latvia" in countries.json
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class History(Base):
    __tablename__ = "history"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    university_id: Mapped[int | None] = mapped_column(ForeignKey("universities.id"), index=True)
    programme_id: Mapped[int | None] = mapped_column(ForeignKey("programmes.id"), index=True)
    # source_changed · source_added (another source filled empty fields) · manual_edit · review
    # · product_review (Kahrabo/Aplist status) · deleted (permanently; ids are then empty, old_values keeps it)
    reason: Mapped[str] = mapped_column(String(30))
    source: Mapped[str | None] = mapped_column(String(50))
    product: Mapped[str | None] = mapped_column(String(20))  # kahrabo / aplist for product_review
    old_status: Mapped[str | None] = mapped_column(String(20))
    new_status: Mapped[str | None] = mapped_column(String(20))
    old_values: Mapped[dict | None] = mapped_column(JSON)  # the record's fields before
    new_values: Mapped[dict | None] = mapped_column(JSON)  # and after
    old_source_data: Mapped[dict | None] = mapped_column(JSON)  # what the source sent before
    new_source_data: Mapped[dict | None] = mapped_column(JSON)  # and now
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


Index("ix_programmes_status_university", Programme.status, Programme.university_id)

DEGREE_LEVELS = ["bachelor", "master", "phd", "foundation", "other"]  # = Aplist LEVELS

UNIVERSITY_FIELDS =["name", "country", "country_name", "city", "website", "logo_url"]
PROGRAMME_FIELDS = ["name", "degree_level", "language", "tuition_international", "currency",
                    "application_deadline", "requirements", "source_url"]
