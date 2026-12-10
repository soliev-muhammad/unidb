"""The import rules: no duplicates, change detection, history, statuses, hand-made edits."""
from sqlalchemy import func, select

from unidb import review
from unidb.importers.base import Importer
from unidb.ingest import ProgrammeData, UniversityData
from unidb.models import History, Programme, Status, University


class FakeImporter(Importer):
    """An importer that 'fetches' whatever the test gives it."""

    def __init__(self, name, items):
        super().__init__()
        self.name, self.items = name, items

    def fetch(self):
        yield from self.items


def uni(**kw):
    base = dict(source_id="Q1", name="Riga Technical University", country="LV", country_name="Latvia",
                city="Riga", website="https://www.rtu.lv/")
    return UniversityData(**{**base, **kw})


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def test_new_records_are_pending(session):
    stats = FakeImporter("wikidata", [uni()]).run(session)
    assert stats.created == 1
    assert session.scalar(select(University)).status == Status.pending.value


def test_running_twice_creates_no_duplicates(session):
    for _ in range(3):
        FakeImporter("wikidata", [uni()]).run(session)
    assert count(session, University) == 1


def test_another_source_links_to_the_same_university_by_domain(session):
    FakeImporter("wikidata", [uni()]).run(session)
    stats = FakeImporter("hipo", [UniversityData(source_id="LV:rtu", name="RTU", country="LV", domains=["rtu.lv"])]).run(session)
    assert stats.linked == 1 and count(session, University) == 1


def test_another_source_links_by_name_and_country(session):
    FakeImporter("wikidata", [uni(website=None)]).run(session)
    stats = FakeImporter("hipo", [UniversityData(source_id="x", name="Rīga Technical University", country="lv")]).run(session)
    assert stats.linked == 1 and count(session, University) == 1


def test_same_name_in_another_country_is_a_different_university(session):
    FakeImporter("wikidata", [uni(website=None)]).run(session)
    FakeImporter("hipo", [UniversityData(source_id="x", name="Riga Technical University", country="EE")]).run(session)
    assert count(session, University) == 2


def test_unchanged_data_keeps_the_status(session):
    FakeImporter("wikidata", [uni()]).run(session)
    u = session.scalar(select(University))
    review.set_status(session, "universities", u.id, "rejected")
    stats = FakeImporter("wikidata", [uni()]).run(session)
    assert stats.unchanged == 1
    assert session.get(University, u.id).status == "rejected"


def test_changed_data_saves_history_and_returns_to_pending_even_if_approved_or_rejected(session):
    for status in ("approved", "rejected"):
        sid = f"Q-{status}"
        FakeImporter("wikidata", [uni(source_id=sid, name=f"U {status}", website=None)]).run(session)
        u = session.scalar(select(University).where(University.source_id == sid))
        review.set_status(session, "universities", u.id, status)
        FakeImporter("wikidata", [uni(source_id=sid, name=f"U {status}", website=None, city="Jelgava")]).run(session)
        session.refresh(u)
        assert u.status == "pending" and u.city == "Jelgava"
        h = session.scalars(select(History).where(History.university_id == u.id, History.reason == "source_changed")).one()
        assert h.old_status == status
        assert h.old_values["city"] == "Riga" and h.new_values["city"] == "Jelgava"
        assert h.old_source_data["city"] == "Riga" and h.new_source_data["city"] == "Jelgava"


def test_fields_edited_by_hand_are_not_overwritten(session):
    FakeImporter("wikidata", [uni()]).run(session)
    u = session.scalar(select(University))
    review.edit(session, "universities", u.id, {"name": u.name, "country": "LV", "country_name": "Latvia",
                                                "city": "Rīga", "website": u.website, "logo_url": ""},
                approve=True, unlock=[])
    assert u.locked_fields == ["city"] and u.status == "approved"
    FakeImporter("wikidata", [uni(city="Riga city", logo_url="https://example.org/logo.png")]).run(session)
    session.refresh(u)
    assert u.city == "Rīga"  # kept
    assert u.logo_url == "https://example.org/logo.png"  # other fields still update
    assert u.status == "pending"  # but the change still comes back for review


def test_programmes_attach_to_their_university_and_are_not_duplicated(session):
    items = [uni(), ProgrammeData(source_id="P1", university_source_id="Q1", name="Telecom", degree_level="master",
                                  tuition_international=4000, currency="EUR")]
    FakeImporter("wikidata", items).run(session)
    FakeImporter("wikidata", items).run(session)
    p = session.scalar(select(Programme))
    assert count(session, Programme) == 1 and p.university.name == "Riga Technical University"


def test_approve_all_for_a_university_leaves_rejected_programmes_alone(session):
    items = [uni()] + [ProgrammeData(source_id=f"P{i}", university_source_id="Q1", name=f"Prog {i}") for i in range(3)]
    FakeImporter("wikidata", items).run(session)
    progs = session.scalars(select(Programme).order_by(Programme.id)).all()
    review.set_status(session, "programmes", progs[0].id, "rejected")
    changed = review.approve_university_with_programmes(session, progs[0].university_id)
    assert changed == 3  # the university + 2 programmes
    assert [p.status for p in session.scalars(select(Programme).order_by(Programme.id))] == ["rejected", "approved", "approved"]


def test_edit_form_validates_numbers_and_dates(session):
    FakeImporter("wikidata", [uni(), ProgrammeData(source_id="P1", university_source_id="Q1", name="X")]).run(session)
    p = session.scalar(select(Programme))
    base = {"name": "X", "degree_level": "", "language": "", "currency": "", "requirements": ""}
    for bad in ({"tuition_international": "lots"}, {"application_deadline": "15.05.2027"}):
        try:
            review.edit(session, "programmes", p.id, {**base, "tuition_international": "", "application_deadline": "", **bad},
                        approve=False, unlock=[])
            raise AssertionError("should have refused")
        except ValueError:
            session.rollback()
    review.edit(session, "programmes", p.id, {**base, "tuition_international": "12,500", "application_deadline": "2027-05-15"},
                approve=False, unlock=[])
    assert p.tuition_international == 12500 and str(p.application_deadline) == "2027-05-15" and p.status == "later_review"
