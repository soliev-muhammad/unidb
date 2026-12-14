"""Sync with Aplist and "To Aplist", against a fake Aplist (no network)."""
import json

import httpx
import pytest
from sqlalchemy import select

from unidb import aplist_sync, config, db as dbmod
from unidb.ingest import Ingestor, ProgrammeData, UniversityData
from unidb.models import Programme, SourceRecord, University

from test_kahrabo_edit import site  # noqa: F401  (fixture)
from test_web import logged_in_client


class FakeAplist:
    """Answers /api/kred/* like Aplist does and remembers what it got."""
    def __init__(self, approved=None, status=200):
        self.approved, self.status = approved or [], status
        self.records, self.acks, self.inbox, self.finished, self.calls = {}, [], [], [], []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "no"})
        action = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content) if request.content else {}
        if action == "approved":
            return httpx.Response(200, json={"total": len(self.approved), "items": self.approved})
        if action == "ack":
            self.acks += body["items"]
            return httpx.Response(200, json={"linked": len(body["items"])})
        if action == "records":
            for item in body["items"]:
                self.records[item["ref"]] = item
            return httpx.Response(200, json={"stored": len(body["items"]), "refused": []})
        if action == "finish":
            self.finished.append(body["sync_id"])
            return httpx.Response(200, json={"removed": 0})
        if action == "inbox":
            self.inbox += body["items"]
            return httpx.Response(200, json={"queued": len(body["items"]), "refused": 0})
        return httpx.Response(404)

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self), base_url="http://aplist.test")


@pytest.fixture(autouse=True)
def aplist_settings(monkeypatch):
    monkeypatch.setattr(config, "APLIST_URL", "http://aplist.test")
    monkeypatch.setattr(config, "APLIST_TOKEN", "secret")


def seed(session):
    ing = Ingestor(session, "wikidata")
    ing.university(UniversityData(source_id="Q1", name="Riga Technical University", country="LV", city="Riga", website="https://rtu.lv"))
    ing.programme(ProgrammeData(source_id="P1", university_source_id="Q1", name="Telecom", degree_level="master",
                                tuition_international=4000.4, currency="eur"))
    ing.university(UniversityData(source_id="Q2", name="Rejected University", country="LV"))
    ing.finish()
    session.scalar(select(University).where(University.name == "Rejected University")).status = "rejected"
    session.commit()
    dbmod.refresh_countries(session)


def test_sync_sends_a_copy_of_records_that_are_not_rejected(session):
    seed(session)
    fake = FakeAplist()
    result = aplist_sync.run(session, fake.client())
    uni = session.scalar(select(University).where(University.name == "Riga Technical University"))
    prog = session.scalar(select(Programme))
    assert set(fake.records) == {f"unidb:university:{uni.id}", f"unidb:programme:{prog.id}"}
    facts = fake.records[f"unidb:programme:{prog.id}"]["facts"]
    assert facts == {"university": "Riga Technical University", "programme": "Telecom", "country": "LV", "city": "Riga",
                     "level": "master", "language": "", "website": "https://rtu.lv", "tuition": 4000, "currency": "EUR", "requirements": ""}
    assert fake.records[f"unidb:university:{uni.id}"]["status"] == "pending"
    assert len(fake.finished) == 1 and result.sent == 2
    assert all(c.headers["authorization"] == "Bearer secret" for c in fake.calls)


def test_entries_approved_in_aplist_become_approved_records_and_their_refs_go_back(session):
    seed(session)
    fake = FakeAplist(approved=[
        {"key": "k-prog", "facts": {"university": "Riga Technical University", "programme": "Robotics", "country": "Latvia",
                                    "city": "Riga", "level": "master", "language": "English", "website": "https://rtu.lv"}},
        {"key": "k-uni", "country_code": "EE", "facts": {"university": "Brand New Academy", "programme": "", "country": "Estonia", "city": "Tartu"}},
    ])
    result = aplist_sync.run(session, fake.client())
    assert result.created == 2
    robotics = session.scalar(select(Programme).where(Programme.name == "Robotics"))
    assert robotics.status == "approved" and robotics.university.name == "Riga Technical University"  # matched, not duplicated
    academy = session.scalar(select(University).where(University.name == "Brand New Academy"))
    assert academy.status == "approved" and academy.country == "EE"
    assert {a["key"]: a["ref"] for a in fake.acks} == {"k-prog": f"unidb:programme:{robotics.id}", "k-uni": f"unidb:university:{academy.id}"}
    assert session.scalar(select(SourceRecord).where(SourceRecord.source_id == "k-prog")).source == "aplist"
    # ...and they are in the copy sent in the same sync.
    assert f"unidb:programme:{robotics.id}" in fake.records


def test_clear_errors(session):
    with pytest.raises(aplist_sync.AplistError, match="refused the token"):
        aplist_sync.run(session, FakeAplist(status=401).client())
    with pytest.raises(aplist_sync.AplistError, match="KRED_TOKEN set in Aplist"):
        aplist_sync.run(session, FakeAplist(status=404).client())


def test_sync_page_runs_the_sync(session, monkeypatch):
    fake = FakeAplist()
    real_client = aplist_sync._client
    monkeypatch.setattr(aplist_sync, "_client", lambda client: (fake.client(), True))
    client, csrf = logged_in_client()
    assert "Sync with Aplist" in client.get("/admin/aplist-sync").text
    page = client.post("/admin/aplist-sync", data={"csrf": csrf}).text
    assert "records sent to Aplist" in page
    monkeypatch.setattr(aplist_sync, "_client", real_client)


def test_to_aplist_sends_the_shared_record_or_kahrabo_facts(session, monkeypatch, site):
    import json as _json
    fake = FakeAplist()
    monkeypatch.setattr(aplist_sync, "_client", lambda client: (fake.client(), True))
    client, csrf = logged_in_client()
    universities = _json.loads((site / "src/data/universities.json").read_text(encoding="utf-8"))
    i = next(n for n, u in enumerate(universities) if u["slug"] == "rtu")
    # Not linked and no English name: refused (Aplist's university data is English; avoids duplicates).
    universities[i]["nameEn"] = ""
    (site / "src/data/universities.json").write_text(_json.dumps(universities, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    page = client.post(f"/admin/kahrabo/edit/universities/{i}/to-aplist", data={"csrf": csrf}).text
    assert "Not sent: link this record" in page and fake.inbox == []
    # Not linked, with an English name: Kahrabo's own facts, no ref.
    universities[i]["nameEn"] = "Riga Technical University"
    (site / "src/data/universities.json").write_text(_json.dumps(universities, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    page = client.post(f"/admin/kahrabo/edit/universities/{i}/to-aplist", data={"csrf": csrf}).text
    assert "Sent to Aplist" in page and fake.inbox[-1]["ref"] is None
    assert fake.inbox[-1]["facts"]["university"] == "Riga Technical University"
    assert fake.inbox[-1]["facts"]["country"] in ("Latvia", "LV")
    # Linked: the shared record and its ref.
    seed(session)
    uni = session.scalar(select(University).where(University.name == "Riga Technical University"))
    uni.kahrabo_slug = "rtu"
    session.commit()
    client.post(f"/admin/kahrabo/edit/universities/{i}/to-aplist", data={"csrf": csrf})
    assert fake.inbox[-1]["ref"] == f"unidb:university:{uni.id}"
    assert fake.inbox[-1]["facts"]["website"] == "https://rtu.lv"
