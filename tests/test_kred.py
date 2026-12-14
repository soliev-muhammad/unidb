"""KrEd-DB stage 1: workspaces, per-product approval, Kahrabo links, countries, permanent delete, migration."""
import json
import re
import sqlite3

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select

from unidb import config, db as dbmod, review
from unidb.ingest import Ingestor, ProgrammeData, UniversityData
from unidb.models import Country, History, Programme, SourceRecord, University
from unidb.regions import region_of
from unidb.web.app import app

from test_web import logged_in_client


def seed(session, name="Riga Technical University"):
    ing = Ingestor(session, "wikidata")
    ing.university(UniversityData(source_id="Q1", name=name, country="LV", city="Riga", website="https://rtu.lv"))
    ing.programme(ProgrammeData(source_id="P1", university_source_id="Q1", name="Telecom", degree_level="master"))
    ing.finish()
    return session.scalar(select(University)), session.scalar(select(Programme))


def test_regions_come_from_the_country_code():
    assert region_of("lv") == "Baltic states"
    assert region_of("TJ") == "Central Asia"
    assert region_of("PL") == "Eastern Europe"
    assert region_of("ZZ") is None


def test_countries_table_is_filled_with_regions(session):
    seed(session)
    dbmod.refresh_countries(session)
    lv = session.get(Country, "LV")
    assert lv.region == "Baltic states" and lv.kahrabo_slug == "latvia"
    assert session.get(Country, "IT").kahrabo_slug == "italy"  # Kahrabo's countries even without universities


def test_api_for_a_product_returns_only_what_that_product_approved(session):
    uni, prog = seed(session)
    api = TestClient(app)
    review.set_product_status(session, "programmes", prog.id, "kahrabo", "approved")
    # Approving the programme for Kahrabo also marks the facts of it and its university as reviewed.
    session.refresh(uni)
    assert uni.status == "approved" and uni.kahrabo_status == "unused"
    assert [p["name"] for p in api.get("/api/programmes?for=kahrabo").json()["items"]] == ["Telecom"]
    assert api.get("/api/universities?for=kahrabo").json()["total"] == 0  # the university itself was not chosen
    assert api.get("/api/programmes?for=aplist").status_code == 400  # Aplist approves in its own admin now
    assert api.get("/api/universities").json()["total"] == 1  # without ?for: facts approved (old behaviour)
    assert api.get("/api/programmes?for=other").status_code == 400


def test_a_source_change_sends_product_approvals_back_to_pending(session):
    uni, _ = seed(session)
    review.set_product_status(session, "universities", uni.id, "kahrabo", "approved")
    ing = Ingestor(session, "wikidata")
    ing.university(UniversityData(source_id="Q1", name="Riga Technical University", country="LV", city="Rīga", website="https://rtu.lv"))
    ing.finish()
    session.refresh(uni)
    assert (uni.status, uni.kahrabo_status) == ("pending", "pending")


def test_approve_all_for_kahrabo(session):
    uni, prog = seed(session)
    client, csrf = logged_in_client()
    r = client.post(f"/admin/universities/{uni.id}/approve-all", data={"csrf": csrf, "product": "kahrabo", "back": "/admin/kahrabo"},
                    follow_redirects=False)
    assert r.headers["location"] == "/admin/kahrabo"
    session.refresh(uni), session.refresh(prog)
    assert uni.kahrabo_status == prog.kahrabo_status == "approved"
    assert session.scalar(select(History).where(History.reason == "product_review", History.product == "kahrabo")) is not None


def test_permanent_delete_keeps_imports_from_bringing_it_back(session):
    uni, prog = seed(session)
    client, csrf = logged_in_client()
    page = client.get(f"/admin/universities/{uni.id}/delete").text
    assert "cannot be undone" in page and "1 programme" in page
    # Without ticking the box nothing happens.
    client.post(f"/admin/universities/{uni.id}/delete", data={"csrf": csrf})
    assert session.scalar(select(University)) is not None
    client.post(f"/admin/universities/{uni.id}/delete", data={"csrf": csrf, "confirm": "yes"})
    session.expire_all()
    assert session.scalar(select(University)) is None and session.scalar(select(Programme)) is None
    assert all(r.no_reimport for r in session.scalars(select(SourceRecord)))
    deleted = session.scalars(select(History).where(History.reason == "deleted")).all()
    assert {h.old_values["name"] for h in deleted} == {"Riga Technical University", "Telecom"}
    # The next import skips it.
    seed_again = Ingestor(session, "wikidata")
    assert seed_again.university(UniversityData(source_id="Q1", name="Riga Technical University", country="LV")) is None
    assert seed_again.finish().skipped == 1
    assert session.scalar(select(University)) is None


def _website(tmp_path):
    data = tmp_path / "src" / "data"
    data.mkdir(parents=True)
    files = {
        "countries": [{"slug": "latvia", "name": "Латвия"}],
        "universities": [{"slug": "rtu", "name": "Рижский технический университет", "nameEn": "Riga Technical University",
                          "country": "latvia", "city": "Рига", "placeholder": True}],
        "programmes": [{"slug": "rtu-telecom", "name": "Телекоммуникации", "university": "rtu", "level": "bachelor",
                        "language": "en", "tuitionPerYear": 4000, "currency": "EUR", "deadline": None}],
        "links": [{"ownerType": "university", "ownerId": "rtu", "type": "university-website", "url": "https://www.rtu.lv/en"}],
    }
    for name, rows in files.items():
        (data / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def test_kahrabo_workspace_links_and_compares(session, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WEBSITE_DIR", _website(tmp_path))
    uni, prog = seed(session)
    client, csrf = logged_in_client()
    page = client.get("/admin/kahrabo").text
    assert "KrEd-DB" in page and "· Kahrabo" in page and "ws-kahrabo" in page
    assert "0</strong> of 1 linked" in page

    # The website and the English name suggest the right record.
    link_page = client.get("/admin/kahrabo/universities/rtu/link").text
    assert "Riga Technical University" in link_page
    client.post("/admin/kahrabo/universities/rtu/link", data={"csrf": csrf, "record_id": str(uni.id)})
    session.refresh(uni)
    assert uni.kahrabo_slug == "rtu"
    assert session.get(Country, "LV").name_ru == "Латвия"  # copied from Kahrabo's countries.json

    # Programme: suggestions come from the linked university; level differs → one difference.
    assert "Telecom" in client.get("/admin/kahrabo/programmes/rtu-telecom/link").text
    client.post("/admin/kahrabo/programmes/rtu-telecom/link", data={"csrf": csrf, "record_id": str(prog.id)})
    programmes = client.get("/admin/kahrabo?tab=programmes").text
    assert "1 difference in the facts" in programmes

    # Approve for Kahrabo, then unlink.
    client.post(f"/admin/universities/{uni.id}/product", data={"csrf": csrf, "product": "kahrabo", "status": "approved", "back": "/admin/kahrabo"})
    session.refresh(uni)
    assert uni.kahrabo_status == "approved"
    client.post("/admin/kahrabo/universities/rtu/link", data={"csrf": csrf, "record_id": ""})
    session.refresh(uni)
    assert uni.kahrabo_slug is None


def test_kahrabo_workspace_says_when_the_website_is_missing(session, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WEBSITE_DIR", tmp_path / "nowhere")
    client, _ = logged_in_client()
    assert "Kahrabo website data not found" in client.get("/admin/kahrabo").text


def test_each_workspace_has_its_band(session, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WEBSITE_DIR", _website(tmp_path))
    seed(session)
    client, _ = logged_in_client()
    for url, ws, name in [("/admin", "all", "All data"), ("/admin/countries", "all", "All data"),
                          ("/admin/aplist-sync", "all", "All data"),
                          ("/admin/kahrabo/edit/countries", "kahrabo", "Kahrabo")]:
        page = client.get(url).text
        assert f'class="ws-{ws}"' in page and f"· {name}" in page, url
    # The edit form keeps the colour of the workspace it was opened from.
    uni = session.scalar(select(University))
    assert 'class="ws-kahrabo"' in client.get(f"/admin/universities/{uni.id}/edit?back=/admin/kahrabo").text
    assert client.get("/admin/aplist", follow_redirects=False).status_code == 404  # the Aplist workspace is gone
    assert "Baltic states" in client.get("/admin/countries").text


def test_an_old_database_file_gets_the_new_columns(tmp_path, monkeypatch):
    path = tmp_path / "old.sqlite"
    with sqlite3.connect(path) as conn:  # the first unidb schema, with one approved university
        conn.executescript("""
          CREATE TABLE universities (id INTEGER PRIMARY KEY, name VARCHAR(500), country VARCHAR(2), country_name VARCHAR(200),
            city VARCHAR(200), website VARCHAR(500), logo_url VARCHAR(1000), source VARCHAR(50), source_id VARCHAR(200),
            status VARCHAR(20), locked_fields JSON, created_at DATETIME, updated_at DATETIME, reviewed_at DATETIME);
          INSERT INTO universities (name, country, source, source_id, status, locked_fields) VALUES ('Old Uni', 'LV', 'hipo', 'h1', 'approved', '[]');
        """)
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    monkeypatch.setattr(dbmod, "engine", engine)
    assert "universities.aplist_status" in dbmod._migrate()
    assert "aplist_status" in {c["name"] for c in inspect(engine).get_columns("universities")}
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT aplist_status, kahrabo_status FROM universities").one() == ("approved", "unused")
    assert list((tmp_path / "backups").glob("old-*.sqlite"))  # a copy was made first
    assert dbmod._migrate() == []  # second run: nothing to do
