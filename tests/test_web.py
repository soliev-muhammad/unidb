"""Admin login, the review buttons and the read API."""
import re

from fastapi.testclient import TestClient
from sqlalchemy import select

from unidb.ingest import Ingestor, ProgrammeData, UniversityData
from unidb.models import Programme, University
from unidb.web.app import app, _failed


def seed(session):
    ing = Ingestor(session, "wikidata")
    ing.university(UniversityData(source_id="Q1", name="Riga Technical University", country="LV", website="https://rtu.lv"))
    ing.programme(ProgrammeData(source_id="P1", university_source_id="Q1", name="Telecom", degree_level="master"))
    ing.finish()


def logged_in_client():
    _failed.clear()
    client = TestClient(app)
    page = client.get("/admin/login").text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    r = client.post("/admin/login", data={"password": "test-password", "csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303
    return client, csrf


def test_admin_needs_the_password(session):
    client = TestClient(app)
    assert client.get("/admin", follow_redirects=False).headers["location"] == "/admin/login"
    page = client.get("/admin/login").text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    assert "Wrong password" in client.post("/admin/login", data={"password": "nope", "csrf": csrf}).text


def test_forms_without_the_csrf_token_are_refused(session):
    seed(session)
    client, _ = logged_in_client()
    uni = session.scalar(select(University))
    r = client.post(f"/admin/universities/{uni.id}/status", data={"status": "approved", "csrf": "forged"})
    assert r.status_code == 400


def test_api_returns_only_approved_records(session):
    seed(session)
    client, csrf = logged_in_client()
    api = TestClient(app)
    assert api.get("/api/universities").json()["total"] == 0

    uni = session.scalar(select(University))
    client.post(f"/admin/universities/{uni.id}/status", data={"status": "approved", "csrf": csrf})
    assert [u["name"] for u in api.get("/api/universities?country=lv").json()["items"]] == ["Riga Technical University"]
    # The programme is still pending, so it is not returned yet.
    assert api.get("/api/programmes").json()["total"] == 0

    client.post(f"/admin/universities/{uni.id}/approve-all", data={"csrf": csrf})
    items = api.get("/api/programmes?degree_level=master").json()["items"]
    assert [p["name"] for p in items] == ["Telecom"] and items[0]["university_name"] == "Riga Technical University"


def test_rejected_records_are_hidden_from_the_default_queue(session):
    seed(session)
    client, csrf = logged_in_client()
    uni = session.scalar(select(University))
    client.post(f"/admin/universities/{uni.id}/status", data={"status": "rejected", "csrf": csrf})
    assert "Riga Technical University" not in client.get("/admin?status=all").text
    assert "Riga Technical University" in client.get("/admin?status=rejected").text


def test_later_review_opens_the_edit_form(session):
    seed(session)
    client, csrf = logged_in_client()
    p = session.scalar(select(Programme))
    r = client.post(f"/admin/programmes/{p.id}/status", data={"status": "later_review", "csrf": csrf}, follow_redirects=False)
    assert r.headers["location"].startswith(f"/admin/programmes/{p.id}/edit")
