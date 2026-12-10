"""Hipo university-domains-list: ~10,000 universities with their web domains.

https://github.com/Hipo/university-domains-list — one JSON file. The list has no ids, so the
source id is the country code plus the name (e.g. "LV:baltic international academy"). Its
domains are what lets unidb recognise a university that Wikidata already brought in.
"""
from __future__ import annotations

from collections.abc import Iterator

from ..ingest import UniversityData, norm_name
from .base import Importer, get_with_retry, http_client

URL = "https://raw.githubusercontent.com/Hipo/university-domains-list/master/world_universities_and_domains.json"


class HipoImporter(Importer):
    name = "hipo"
    description = "Hipo university-domains-list: names, countries and web domains"

    def fetch(self) -> Iterator[UniversityData]:
        with http_client() as client:
            entries = get_with_retry(client, URL).json()
        # The list has a few repeated name + country pairs: merge them into one record.
        merged: dict[str, dict] = {}
        for e in entries:
            code = (e.get("alpha_two_code") or "").upper()
            if not e.get("name") or not code or (self.countries and code not in self.countries):
                continue
            key = f"{code}:{norm_name(e['name'])}"
            m = merged.setdefault(key, {"name": e["name"].strip(), "code": code, "country": e.get("country"),
                                        "region": e.get("state-province"), "domains": set(), "pages": []})
            m["domains"].update(d.lower() for d in e.get("domains") or [])
            m["pages"].extend(p for p in e.get("web_pages") or [] if p not in m["pages"])
        for key, m in sorted(merged.items()):
            yield UniversityData(
                source_id=key, name=m["name"], country=m["code"], country_name=m["country"],
                website=m["pages"][0] if m["pages"] else None, domains=sorted(m["domains"]),
                source_url="https://github.com/Hipo/university-domains-list",
                extra={"region": m["region"]} if m["region"] else {},
            )
