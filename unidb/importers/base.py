"""The interface every importer follows.

An importer is a class with a `name` (the source key stored in the database) and a `fetch()`
method that yields UniversityData and ProgrammeData. A university must be yielded before its
programmes. Everything else — duplicates, change detection, history — is done by `run()` here and
the Ingestor, so each importer stays small.
"""
from __future__ import annotations

import time
from collections.abc import Iterator

import httpx
from sqlalchemy.orm import Session

from .. import config
from ..ingest import ImportStats, Ingestor, ProgrammeData, UniversityData


class Importer:
    name: str = ""
    description: str = ""

    def __init__(self, *, countries: list[str] | None = None, limit: int | None = None):
        # countries: ISO codes to import (None = all); limit: stop after this many universities (for tests)
        self.countries = [c.upper() for c in countries] if countries else None
        self.limit = limit

    def available(self) -> tuple[bool, str]:
        """(True, '') if the importer can run, else (False, why) — e.g. a missing API key."""
        return True, ""

    def fetch(self) -> Iterator[UniversityData | ProgrammeData]:
        raise NotImplementedError

    def run(self, session: Session, log=print) -> ImportStats:
        ingestor = Ingestor(session, self.name)
        universities = 0
        for item in self.fetch():
            if isinstance(item, UniversityData):
                if self.limit is not None and universities >= self.limit:
                    break
                universities += 1
                ingestor.university(item)
            else:
                ingestor.programme(item)
        return ingestor.finish()


def http_client() -> httpx.Client:
    return httpx.Client(headers={"User-Agent": config.USER_AGENT}, timeout=config.HTTP_TIMEOUT, follow_redirects=True)


def get_with_retry(client: httpx.Client, url: str, *, tries: int = 4, **kwargs) -> httpx.Response:
    """GET that waits and retries on rate limits, server errors and timeouts."""
    for attempt in range(tries):
        try:
            response = client.get(url, **kwargs)
            if response.status_code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                wait = float(response.headers.get("Retry-After", 0) or 0) or 5 * (attempt + 1)
                time.sleep(min(wait, 60))
                continue
            response.raise_for_status()
            return response
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt == tries - 1:
                raise
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("unreachable")
