"""Editing the Kahrabo website's content in KrEd-DB, on a throwaway copy of the real website data.

Forms are submitted the way a browser would (all fields as shown), so an unchanged save must leave
every file byte-identical."""
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path

import pytest
from sqlalchemy import select

from unidb import config
from unidb.ingest import Ingestor, ProgrammeData, UniversityData
from unidb.models import University

from test_web import logged_in_client

WEBSITE = Path(__file__).resolve().parents[2] / "website"
pytestmark = pytest.mark.skipif(not shutil.which("node") or not WEBSITE.exists(), reason="needs Node and the website folder")


@pytest.fixture()
def site(tmp_path, monkeypatch):
    for rel in ["scripts/data-rules.mjs", "scripts/editor/schema.mjs", "scripts/editor/store.mjs", "scripts/editor/cli.mjs",
                "src/lib/ru.ts"]:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(WEBSITE / rel, tmp_path / rel)
    for rel in ["src/data", "src/guides"]:
        shutil.copytree(WEBSITE / rel, tmp_path / rel)
    monkeypatch.setattr(config, "WEBSITE_DIR", tmp_path)
    return tmp_path


def snapshot(site: Path) -> dict[str, bytes]:
    return {str(p.relative_to(site)): p.read_bytes() for d in ["src/data", "src/guides"] for p in sorted((site / d).iterdir())}


class FormReader(HTMLParser):
    """Collects what a browser would submit for the form with id="recform"."""
    def __init__(self):
        super().__init__()
        self.fields: list[tuple[str, str]] = []
        self.in_form = False
        self.textarea = None
        self.select = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.in_form = a.get("id") == "recform"
        if not self.in_form or "name" not in a and tag not in ("option",):
            if tag == "option" and self.select is not None:
                pass
            else:
                return
        if tag == "input":
            if a.get("type") == "checkbox":
                if "checked" in a:
                    self.fields.append((a["name"], a.get("value", "on")))
            else:
                self.fields.append((a["name"], a.get("value", "")))
        elif tag == "textarea":
            self.textarea = [a["name"], ""]
        elif tag == "select":
            self.select = {"name": a["name"], "first": None, "chosen": None}
        elif tag == "option" and self.select is not None:
            if self.select["first"] is None:
                self.select["first"] = a.get("value", "")
            if "selected" in a:
                self.select["chosen"] = a.get("value", "")

    def handle_data(self, data):
        if self.textarea is not None:
            self.textarea[1] += data

    def handle_endtag(self, tag):
        if tag == "textarea" and self.textarea is not None:
            name, text = self.textarea
            self.fields.append((name, text[1:] if text.startswith("\n") else text))  # browsers drop one leading newline
            self.textarea = None
        elif tag == "select" and self.select is not None:
            s = self.select
            self.fields.append((s["name"], s["chosen"] if s["chosen"] is not None else (s["first"] or "")))
            self.select = None
        elif tag == "form":
            self.in_form = False


def form_of(page: str) -> list[tuple[str, str]]:
    import html
    r = FormReader()
    r.feed(page)
    return [(k, html.unescape(v)) for k, v in r.fields]


def submit(client, url, fields, **changes):
    data: dict[str, list[str]] = {}
    for k, v in [(k, v) for k, v in fields if k not in changes] + list(changes.items()):
        data.setdefault(k, []).append(v)
    return client.post(url, data=data)


@pytest.mark.parametrize("kind", ["countries", "universities", "programmes", "scholarships", "links", "faq", "services", "guides"])
def test_saving_an_unchanged_form_changes_no_file(session, site, kind):
    client, _ = logged_in_client()
    before = snapshot(site)
    url = f"/admin/kahrabo/edit/{kind}/0"
    if client.get(url).status_code == 404:
        pytest.skip(f"no {kind} in the website data")
    page = client.get(url).text
    assert 'id="recform"' in page, page[:500]
    r = submit(client, url, form_of(page))
    assert "Saved: nothing changed" in r.text, re.findall(r"<li>(.*?)</li>", r.text)[:5]
    assert snapshot(site) == before


def test_editing_one_field_changes_only_that(session, site):
    client, _ = logged_in_client()
    before = (site / "src/data/countries.json").read_text(encoding="utf-8")
    page = client.get("/admin/kahrabo/edit/countries/0").text
    r = submit(client, "/admin/kahrabo/edit/countries/0", form_of(page), **{"f.capital": "Новая столица"})
    assert "Saved: src/data/countries.json" in r.text
    after = (site / "src/data/countries.json").read_text(encoding="utf-8")
    changed = [(a, b) for a, b in zip(before.splitlines(), after.splitlines()) if a != b]
    assert len(changed) == 1 and "Новая столица" in changed[0][1]
    assert list((site / ".editor-backups").iterdir())  # the old file was backed up


def test_a_failing_check_writes_nothing(session, site):
    client, _ = logged_in_client()
    before = snapshot(site)
    page = client.get("/admin/kahrabo/edit/universities/0").text
    r = submit(client, "/admin/kahrabo/edit/universities/0", form_of(page), **{"f.country": "nowhere"})
    assert "Not saved" in r.text
    assert snapshot(site) == before


def test_a_file_changed_elsewhere_is_refused(session, site):
    client, _ = logged_in_client()
    page = client.get("/admin/kahrabo/edit/faq/0").text
    path = site / "src/data/faq.json"
    path.write_text(path.read_text(encoding="utf-8").replace("\n", "\n ", 1), encoding="utf-8")
    r = submit(client, "/admin/kahrabo/edit/faq/0", form_of(page), **{"f.question": "Changed?"})
    assert "Changed elsewhere since you opened the form" in r.text


def test_renaming_a_slug_updates_references_and_the_shared_link(session, site):
    import json
    ing = Ingestor(session, "wikidata")
    ing.university(UniversityData(source_id="Q1", name="Riga Technical University", country="LV"))
    ing.finish()
    uni = session.scalar(select(University))
    uni.kahrabo_slug = "rtu"
    session.commit()
    client, _ = logged_in_client()
    universities = json.loads((site / "src/data/universities.json").read_text(encoding="utf-8"))
    i = next(n for n, u in enumerate(universities) if u["slug"] == "rtu")
    page = client.get(f"/admin/kahrabo/edit/universities/{i}").text
    assert "Shared record (KrEd-DB): Riga Technical University" in page
    r = submit(client, f"/admin/kahrabo/edit/universities/{i}", form_of(page), **{"f.slug": "riga-tech"})
    assert "reference(s) renamed" in r.text
    programmes = json.loads((site / "src/data/programmes.json").read_text(encoding="utf-8"))
    assert not any(p["university"] == "rtu" for p in programmes) and any(p["university"] == "riga-tech" for p in programmes)
    session.refresh(uni)
    assert uni.kahrabo_slug == "riga-tech"


def test_copy_from_the_shared_record_fills_the_field_without_saving(session, site):
    import json
    ing = Ingestor(session, "wikidata")
    ing.university(UniversityData(source_id="Q1", name="Riga Technical University", country="LV"))
    ing.finish()
    session.scalar(select(University)).kahrabo_slug = "rtu"
    session.commit()
    client, _ = logged_in_client()
    universities = json.loads((site / "src/data/universities.json").read_text(encoding="utf-8"))
    i = next(n for n, u in enumerate(universities) if u["slug"] == "rtu")
    before = snapshot(site)
    page = client.get(f"/admin/kahrabo/edit/universities/{i}").text
    r = submit(client, f"/admin/kahrabo/edit/universities/{i}", form_of(page), copy="nameEn")
    assert "Copied. Press Save" in r.text and 'value="Riga Technical University"' in r.text
    assert snapshot(site) == before


def test_rows_can_be_removed_added_and_reordered(session, site):
    import json
    client, _ = logged_in_client()
    page = client.get("/admin/kahrabo/edit/countries/0").text
    steps_before = json.loads((site / "src/data/countries.json").read_text(encoding="utf-8"))[0]["page"]["steps"]
    n = len(steps_before)
    r = submit(client, "/admin/kahrabo/edit/countries/0", form_of(page), **{
        "f.page.steps.0.__remove": "on",
        f"f.page.steps.{n}.title": "Новый первый шаг", f"f.page.steps.{n}.when": "сейчас", f"f.page.steps.{n}.__order": "0",
    })
    assert "Saved" in r.text
    steps = json.loads((site / "src/data/countries.json").read_text(encoding="utf-8"))[0]["page"]["steps"]
    assert steps[0] == {"title": "Новый первый шаг", "when": "сейчас"}
    assert steps[1:] == steps_before[1:]


def test_new_record_and_delete(session, site):
    import json
    client, _ = logged_in_client()
    page = client.get("/admin/kahrabo/edit/faq/new").text
    r = submit(client, "/admin/kahrabo/edit/faq/new", form_of(page), **{"f.question": "Новый вопрос?", "f.answer": "Ответ."})
    assert "Saved: src/data/faq.json" in r.text
    faq = json.loads((site / "src/data/faq.json").read_text(encoding="utf-8"))
    assert faq[-1]["question"] == "Новый вопрос?"
    last = len(faq) - 1
    form = client.get(f"/admin/kahrabo/edit/faq/{last}").text
    hashes = re.findall(r'name="hashes" value="([^"]+)"', form)[-1]
    import html as h
    csrf = re.search(r'name="csrf" value="([^"]+)"', form).group(1)
    client.post(f"/admin/kahrabo/edit/faq/{last}/delete", data={"csrf": csrf, "hashes": h.unescape(hashes)})  # not ticked
    assert len(json.loads((site / "src/data/faq.json").read_text(encoding="utf-8"))) == len(faq)
    client.post(f"/admin/kahrabo/edit/faq/{last}/delete", data={"csrf": csrf, "hashes": h.unescape(hashes), "confirm": "yes"})
    assert len(json.loads((site / "src/data/faq.json").read_text(encoding="utf-8"))) == len(faq) - 1


def test_a_country_in_use_cannot_be_deleted(session, site):
    client, _ = logged_in_client()
    page = client.get("/admin/kahrabo/edit/countries/0").text
    assert "Can't delete: used by" in page


def test_kahrabo_decision_writes_approved_into_the_website_file_and_the_tick_writes_it_back(session, site):
    """Only approved records are shown on the website, and the website is built from its files: Approve for
    Kahrabo / Don't use set "approved" in the file; the "Approved" tick in Edit content sets the decision."""
    import json
    from unidb.models import ProductStatus
    ing = Ingestor(session, "wikidata")
    ing.university(UniversityData(source_id="Q1", name="Riga Technical University", country="LV"))
    ing.finish()
    uni = session.scalar(select(University))
    uni.kahrabo_slug = "rtu"
    session.commit()
    client, csrf = logged_in_client()
    approved = lambda: next(u for u in json.loads((site / "src/data/universities.json").read_text(encoding="utf-8"))
                            if u["slug"] == "rtu").get("approved")  # noqa: E731

    def decide(status):
        return client.post(f"/admin/universities/{uni.id}/product", follow_redirects=True, data={
            "csrf": csrf, "product": "kahrabo", "status": status, "back": "/admin/kahrabo?tab=universities#k-rtu"})

    page = decide("approved").text
    assert approved() is True and "On the website" in page
    decide("rejected")
    assert approved() is False
    decide("approved")
    # A file changed elsewhere: the decision is kept in KrEd-DB and the page says the file wasn't updated.
    path = site / "src/data/universities.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.append({**data[0], "slug": "broken", "country": "nowhere"})
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    page = decide("unused").text
    assert "the website&#39;s file was not updated" in page or "the website's file was not updated" in page
    session.refresh(uni)
    assert uni.kahrabo_status == ProductStatus.unused.value
    data.pop()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # The tick in Edit content → KrEd-DB's decision (the file still says approved after the failed write).
    i = next(n for n, u in enumerate(data) if u["slug"] == "rtu")
    url = f"/admin/kahrabo/edit/universities/{i}"
    decide("approved")
    fields = [(k, v) for k, v in form_of(client.get(url).text) if k != "f.approved"]
    submit(client, url, fields)
    session.refresh(uni)
    assert not approved() and uni.kahrabo_status == ProductStatus.unused.value
    fields = [(k, v) for k, v in form_of(client.get(url).text) if k != "f.approved"]
    submit(client, url, fields, **{"f.approved": "on"})
    session.refresh(uni)
    assert approved() is True and uni.kahrabo_status == ProductStatus.approved.value


def test_country_caps_come_from_the_data(session, site):
    """"Universities allowed" (shared between countries if set) replaces the hard-coded limits."""
    import json
    client, _ = logged_in_client()
    countries = json.loads((site / "src/data/countries.json").read_text(encoding="utf-8"))
    i = next(n for n, c in enumerate(countries) if c["slug"] == "latvia")
    url = f"/admin/kahrabo/edit/countries/{i}"
    r = submit(client, url, form_of(client.get(url).text), **{"f.universitiesAllowed": "0"})
    assert "too many universities for latvia+lithuania" in r.text
    r = submit(client, url, form_of(client.get(url).text), **{"f.universitiesAllowed": ""})
    assert "Saved" in r.text
