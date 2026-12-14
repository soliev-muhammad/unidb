"""Read the Kahrabo website's data files (website/src/data/*.json) quickly for the overview and
link pages, and compare Kahrabo's facts with the shared record. Editing goes through kahrabo_store."""
from __future__ import annotations

import json
from datetime import date

from . import config
from .ingest import host_of, norm_name

PLACEHOLDER_HOSTS = {"example.org", "example.com"}
# Kahrabo stores language codes; sources store English names.
LANGUAGE_NAMES = {"en": "English", "ru": "Russian", "lv": "Latvian", "lt": "Lithuanian", "et": "Estonian",
                  "pl": "Polish", "fi": "Finnish", "sv": "Swedish", "it": "Italian", "de": "German"}


class WebsiteMissing(Exception):
    pass


def load(name: str) -> list[dict]:
    path = config.WEBSITE_DIR / "src" / "data" / f"{name}.json"
    if not path.exists():
        raise WebsiteMissing(f"Kahrabo website data not found at {path}. Set KAHRABO_WEBSITE_DIR in .env.")
    return json.loads(path.read_text(encoding="utf-8"))


def official_websites() -> dict[str, str]:
    """University slug → its official website from links.json (placeholder addresses left out)."""
    out = {}
    for link in load("links"):
        if link.get("ownerType") == "university" and link.get("type") == "university-website":
            if host_of(link.get("url")) not in PLACEHOLDER_HOSTS:
                out.setdefault(link["ownerId"], link["url"])
    return out


def _language_name(code) -> str | None:
    return LANGUAGE_NAMES.get(code, code) if code else None


def university_rows(country_iso: dict[str, str], websites: dict[str, str], uni) -> list[dict]:
    """Kahrabo university (dict) vs shared University: label, Kahrabo value, shared value, differs?"""
    def row(label, mine, theirs, comparable=True, same=None):
        if same is None:
            same = (mine or None) == (theirs or None)
        return {"label": label, "kahrabo": mine, "shared": theirs,
                "differs": comparable and bool(mine) and bool(theirs) and not same}
    k = uni["k"]
    site = websites.get(k["slug"])
    return [
        row("Name", k.get("name"), None, comparable=False),
        row("Name in English", k.get("nameEn") or None, uni["shared"].name,
            same=norm_name(k.get("nameEn")) == norm_name(uni["shared"].name)),
        row("Country", country_iso.get(k.get("country"), k.get("country")), uni["shared"].country),
        row("City", k.get("city"), uni["shared"].city, comparable=False),  # Russian vs English, shown only
        row("Website", site, uni["shared"].website, same=host_of(site) == host_of(uni["shared"].website)),
    ]


def programme_rows(k: dict, p) -> list[dict]:
    def row(label, mine, theirs, same=None):
        if same is None:
            same = mine == theirs
        return {"label": label, "kahrabo": mine, "shared": theirs, "differs": mine not in (None, "") and theirs not in (None, "") and not same}
    deadline = (k.get("deadline") or "")[:10] or None
    shared_deadline = p.application_deadline.isoformat() if isinstance(p.application_deadline, date) else None
    lang = _language_name(k.get("language"))
    fee = k.get("tuitionPerYear")
    return [
        row("Level", k.get("level"), p.degree_level),
        row("Language", lang, p.language, same=(lang or "").casefold() == (p.language or "").casefold()),
        row("Tuition per year", f"{fee} {k.get('currency') or ''}".strip() if fee is not None else None,
            f"{p.tuition_international:.0f} {p.currency or ''}".strip() if p.tuition_international is not None else None,
            same=fee is not None and p.tuition_international is not None and round(float(fee)) == round(p.tuition_international)
            and (k.get("currency") or "") == (p.currency or "")),
        row("Deadline", deadline, shared_deadline),
    ]


def name_score(a: str | None, b: str | None) -> float:
    """Share of words two names have in common (0..1), for suggesting a match."""
    wa, wb = set(norm_name(a).split()), set(norm_name(b).split())
    wa -= {"university", "of", "and", "universitate", "universitetas"}
    wb -= {"university", "of", "and", "universitate", "universitetas"}
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)
