"""US College Scorecard (U.S. Department of Education): US universities and their programmes.

https://collegescorecard.ed.gov/data/api/ — needs a free key from https://api.data.gov/signup/
(SCORECARD_API_KEY in .env). Only institutions that mainly award bachelor's degrees or higher.
Programmes are listed per field of study (CIP code) and degree level.

Tuition: out-of-state tuition per year, the published figure closest to what international
students pay (US public universities charge them the out-of-state rate). No deadlines or
requirements are published here, so those stay empty.
"""
from __future__ import annotations

import time
from collections.abc import Iterator

from .. import config
from ..ingest import ProgrammeData, UniversityData
from .base import Importer, get_with_retry, http_client

URL = "https://api.data.gov/ed/collegescorecard/v1/schools"
FIELDS = [
    "id", "school.name", "school.city", "school.state", "school.school_url",
    "latest.cost.tuition.out_of_state",
    "latest.programs.cip_4_digit.code", "latest.programs.cip_4_digit.title",
    "latest.programs.cip_4_digit.credential.level",
]
# Scorecard credential levels → unidb degree levels (others, e.g. certificates, are skipped)
LEVELS = {3: "bachelor", 5: "master", 6: "phd", 7: "other"}  # 7 = first professional degree (MD, JD…)


def school_page(unit_id) -> str:
    return f"https://collegescorecard.ed.gov/school/?{unit_id}"


class ScorecardImporter(Importer):
    name = "scorecard"
    description = "US College Scorecard API: US universities and programmes"

    def available(self) -> tuple[bool, str]:
        if not config.SCORECARD_API_KEY:
            return False, "set SCORECARD_API_KEY in .env (free key: https://api.data.gov/signup/)"
        if self.countries and "US" not in self.countries:
            return False, "only covers the US"
        return True, ""

    def fetch(self) -> Iterator[UniversityData | ProgrammeData]:
        per_page = 100 if self.limit is None else max(1, min(100, self.limit))
        page = 0
        with http_client() as client:
            while True:
                response = get_with_retry(client, URL, params={
                    "api_key": config.SCORECARD_API_KEY, "fields": ",".join(FIELDS), "per_page": per_page, "page": page,
                    "school.degrees_awarded.predominant__range": "3..4", "sort": "id",
                })
                body = response.json()
                for s in body.get("results", []):
                    yield from self._school(s)
                total = body.get("metadata", {}).get("total", 0)
                page += 1
                if page * per_page >= total:
                    break
                time.sleep(0.5)

    def _school(self, s: dict) -> Iterator[UniversityData | ProgrammeData]:
        unit_id = str(s["id"])
        url = s.get("school.school_url")
        if url and "://" not in url:
            url = "https://" + url
        tuition = s.get("latest.cost.tuition.out_of_state")
        yield UniversityData(
            source_id=unit_id, name=s.get("school.name") or "", country="US", country_name="United States",
            city=s.get("school.city"), website=url, source_url=school_page(unit_id),
            extra={"state": s.get("school.state"), "tuition_out_of_state": tuition},
        )
        seen = set()
        for p in s.get("latest.programs.cip_4_digit") or []:
            level = LEVELS.get((p.get("credential") or {}).get("level"))
            if not level or not p.get("code"):
                continue
            pid = f"{unit_id}:{p['code']}:{level}"
            if pid in seen:
                continue
            seen.add(pid)
            yield ProgrammeData(
                source_id=pid, university_source_id=unit_id, name=(p.get("title") or "").rstrip(". "),
                degree_level=level, language="English", tuition_international=float(tuition) if tuition else None,
                currency="USD", source_url=school_page(unit_id), extra={"cip_code": p["code"]},
            )
