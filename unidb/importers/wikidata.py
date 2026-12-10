"""Wikidata: the world's universities with country, city, website and logo.

Queries the public SPARQL endpoint one country at a time, which keeps each query small enough
to never time out. Source id = the Wikidata item id (e.g. Q1060795).
"""
from __future__ import annotations

import time
from collections.abc import Iterator

from .. import config
from ..ingest import UniversityData
from .base import Importer, get_with_retry, http_client

ENDPOINT = "https://query.wikidata.org/sparql"

# Which kinds of item count as a university ("instance of" one of these). Add more ids here to
# widen the net, e.g. wd:Q1371037 (technical university) or wd:Q38723 (higher education institution).
TYPES = "wd:Q3918 wd:Q875538 wd:Q902104 wd:Q15936437"  # university, public, private, research university

# Every country with an ISO code. (Counting universities for the whole world in one query times out,
# so the universities are asked for country by country instead.)
COUNTRIES_QUERY = """
SELECT ?country ?code ?countryLabel WHERE {
  ?country wdt:P297 ?code ; rdfs:label ?countryLabel . FILTER(LANG(?countryLabel) = "en")
}
"""

UNIVERSITIES_QUERY = """
SELECT ?u ?uLabel ?website ?logo ?cityLabel WHERE {{
  VALUES ?type {{ {types} }}
  ?u wdt:P31 ?type ; wdt:P17 wd:{country} .
  OPTIONAL {{ ?u wdt:P856 ?website }}
  OPTIONAL {{ ?u wdt:P154 ?logo }}
  OPTIONAL {{ ?u wdt:P131 ?city }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en,mul". }}
}}
"""


def logo_thumbnail(commons_url: str | None) -> str | None:
    """Wikidata gives the full-size Commons file; ask Commons for a 200px version instead."""
    if not commons_url:
        return None
    return commons_url.replace("http://", "https://", 1) + "?width=200"


class WikidataImporter(Importer):
    name = "wikidata"
    description = "Wikidata (SPARQL): universities worldwide with website and logo"

    def available(self) -> tuple[bool, str]:
        if not config.CONTACT:
            return False, "set UNIDB_CONTACT in .env (Wikidata blocks requests without contact details)"
        return True, ""

    def _query(self, client, query: str) -> list[dict]:
        response = get_with_retry(client, ENDPOINT, params={"query": query, "format": "json"},
                                  headers={"Accept": "application/sparql-results+json"})
        return response.json()["results"]["bindings"]

    def fetch(self) -> Iterator[UniversityData]:
        with http_client() as client:
            countries: dict[str, tuple[str, str]] = {}
            for row in self._query(client, COUNTRIES_QUERY):
                code = row["code"]["value"].upper()
                if self.countries is None or code in self.countries:
                    qid = row["country"]["value"].rsplit("/", 1)[-1]
                    countries.setdefault(code, (qid, row["countryLabel"]["value"]))  # one item per code
            for code, (qid, country_name) in sorted(countries.items()):
                rows = self._query(client, UNIVERSITIES_QUERY.format(types=TYPES, country=qid))
                # One university can come back on several rows (two websites, two cities…): keep the first of each.
                items: dict[str, dict] = {}
                for row in rows:
                    item_id = row["u"]["value"].rsplit("/", 1)[-1]
                    item = items.setdefault(item_id, {"id": item_id, "name": row.get("uLabel", {}).get("value")})
                    for key, field in (("website", "website"), ("logo", "logo"), ("city", "cityLabel")):
                        if key not in item and field in row:
                            item[key] = row[field]["value"]
                for item in items.values():
                    if not item["name"] or item["name"] == item["id"]:  # no label in any language we asked for
                        continue
                    yield UniversityData(
                        source_id=item["id"], name=item["name"], country=code, country_name=country_name,
                        city=item.get("city"), website=item.get("website"), logo_url=logo_thumbnail(item.get("logo")),
                        source_url=f"https://www.wikidata.org/wiki/{item['id']}",
                    )
                time.sleep(1)  # be polite: one query at a time, with a pause
