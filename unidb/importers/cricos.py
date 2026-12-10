"""Australia: CRICOS, the register of institutions and courses open to overseas students.

https://data.gov.au/data/dataset/cricos — monthly CSV files. The current download links are looked
up through the data.gov.au catalogue API on every run, so a renamed file does not break the import.

Only institutions with degree-level courses are imported (most CRICOS providers are colleges and
language schools). Expired courses are skipped.

Tuition: CRICOS gives the fee for the whole course. unidb stores a yearly figure,
fee ÷ (duration in weeks ÷ 52), and keeps the published total and weeks on the review card.
"""
from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator

from ..ingest import ProgrammeData, UniversityData
from .base import Importer, get_with_retry, http_client

PACKAGE_API = "https://data.gov.au/data/api/3/action/package_show"
DATASET_PAGE = "https://data.gov.au/data/dataset/cricos"

LEVELS = {
    "Bachelor Degree": "bachelor", "Bachelor Honours Degree": "bachelor",
    "Masters Degree (Coursework)": "master", "Masters Degree (Research)": "master",
    "Masters Degree (Extended)": "master", "Doctoral Degree": "phd",
}


def money(text: str | None) -> float | None:
    """'$13,300.00' → 13300.0"""
    digits = re.sub(r"[^\d.]", "", text or "")
    return float(digits) if digits else None


def read_csv(client, url: str) -> list[dict]:
    text = get_with_retry(client, url).content.decode("utf-8-sig", errors="replace")
    return list(csv.DictReader(io.StringIO(text)))


class CricosImporter(Importer):
    name = "cricos"
    description = "Australia CRICOS (data.gov.au): institutions and degree courses"

    def available(self) -> tuple[bool, str]:
        if self.countries and "AU" not in self.countries:
            return False, "only covers Australia"
        return True, ""

    def fetch(self) -> Iterator[UniversityData | ProgrammeData]:
        with http_client() as client:
            resources = get_with_retry(client, PACKAGE_API, params={"id": "cricos"}).json()["result"]["resources"]
            urls = {r["name"]: r["url"] for r in resources}
            institutions = read_csv(client, urls["CRICOS Institutions.csv"])
            courses = read_csv(client, urls["CRICOS Courses.csv"])

        by_provider: dict[str, list[dict]] = {}
        for c in courses:
            if c.get("Expired") == "Yes":
                continue
            level = LEVELS.get(c.get("Course Level", ""))
            if not level and c.get("Foundation Studies") == "Yes":
                level = "foundation"
            if level:
                by_provider.setdefault(c["CRICOS Provider Code"], []).append({**c, "_level": level})

        for inst in sorted(institutions, key=lambda i: i["CRICOS Provider Code"]):
            code = inst["CRICOS Provider Code"]
            if code not in by_provider:
                continue
            website = inst.get("Website") or None
            if website and "://" not in website:
                website = "https://" + website
            city = (inst.get("Postal Address City") or "").title() or None
            yield UniversityData(
                source_id=code, name=inst.get("Institution Name") or inst.get("Trading Name") or "",
                country="AU", country_name="Australia", city=city, website=website, source_url=DATASET_PAGE,
                extra={"state": inst.get("Postal Address State"), "institution_type": inst.get("Institution Type"),
                       "trading_name": inst.get("Trading Name") or None},
            )
            for c in by_provider[code]:
                fee, weeks = money(c.get("Tuition Fee")), money(c.get("Duration (Weeks)"))
                per_year = round(fee / (weeks / 52)) if fee and weeks else None
                yield ProgrammeData(
                    source_id=c["CRICOS Course Code"], university_source_id=code, name=c.get("Course Name") or "",
                    degree_level=c["_level"], language=c.get("Course Language") or None,
                    tuition_international=per_year, currency="AUD", source_url=DATASET_PAGE,
                    extra={"course_level": c.get("Course Level"), "tuition_total": fee, "duration_weeks": weeks,
                           "field": c.get("Field of Education 1 Broad Field") or None},
                )
