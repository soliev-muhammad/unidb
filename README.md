# unidb — shared university database

Loads universities and programmes automatically from public sources, lets you review them on a
simple admin page, and serves **only approved records** to Aplist and the Kahrabo website through
a read API.

```
Wikidata ─┐
Hipo     ─┤   python -m unidb.import_all   ┌─ admin page  /admin   (you: approve / later / reject)
Scorecard─┼──────────────────────────────►  data/unidb.sqlite
CRICOS   ─┘   (weekly, GitHub Actions)     └─ read API   /api/... (apps: approved records only)
```

## Setup on Windows (once)

1. Install **Python 3.12** from https://www.python.org/downloads/ (tick "Add python.exe to PATH").
   Newer versions (3.13, 3.14) also work.
2. Open PowerShell in the `unidb` folder and create the project's own Python environment:

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

   If PowerShell refuses to run `Activate.ps1`, run this once:
   `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`. Or skip activation and type
   `.\.venv\Scripts\python.exe` instead of `python` in the commands below.

3. Copy `.env.example` to `.env` and fill it in:
   - `ADMIN_PASSWORD` — the admin page password.
   - `SECRET_KEY` — random text; make one with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
   - `UNIDB_CONTACT` — your email or the project's GitHub page. Wikidata refuses requests without it.
   - `SCORECARD_API_KEY` — free, from https://api.data.gov/signup/ (only needed for US data).

Each time you open a new PowerShell window, activate the environment again
(`.\.venv\Scripts\Activate.ps1`) before running commands.

## Everyday commands

| What | Command |
| --- | --- |
| Import from every source | `python -m unidb.import_all` |
| Only some sources / countries | `python -m unidb.import_all --only wikidata,hipo --countries LV,LT` |
| Quick test (50 universities per source) | `python -m unidb.import_all --limit 50` |
| Admin page + API | `python -m unidb.serve` → http://127.0.0.1:8000/admin |
| Run the tests | `python -m pytest` |

The first full import takes roughly 15–30 minutes (Wikidata is asked one country at a time, politely).
Later runs only change what changed.

## How reviewing works

Open http://127.0.0.1:8000/admin and log in with `ADMIN_PASSWORD`.

- The queue shows **pending** records as cards: logo, name, country, key fields, a link to each
  source, and — if an import changed something — the old value crossed out next to the new one.
- **Approve** — the apps can now read it.
- **Later review** — opens the edit form. Fix fields by hand, then **Save and approve** (or save
  and keep it for later).
- **Reject** — hidden from the queue and the apps, but kept. If its source data ever changes,
  it comes back to pending by itself.
- **Approve all for this university** — the university and all its pending / later-review
  programmes. Rejected programmes stay rejected.
- Filters: status, country, search; the Programmes tab can be narrowed to one university.

Rules the importer follows:

- Running an import again never creates duplicates. Records are recognised by their source id,
  and a university already brought in by another source is recognised by its website domain or
  its name within the same country — the new source is then linked to the existing record.
- Each record remembers a fingerprint (hash) of what its source sent. When the fingerprint
  changes, the old version goes to the history and the record goes back to **pending**, even if
  it was approved or rejected.
- Fields you corrected by hand are never overwritten by an import (the edit form lets you
  release them again). The record still comes back for review when its source changes.

## Read API for the apps

Approved records only. Interactive documentation: http://127.0.0.1:8000/api/docs

| Endpoint | Filters |
| --- | --- |
| `GET /api/universities` | `country` (ISO code, e.g. `LV`), `q` (part of the name), `limit` (≤1000), `offset` |
| `GET /api/universities/{id}` | — |
| `GET /api/programmes` | `country`, `university_id`, `degree_level`, `q`, `limit`, `offset` |

Programmes are returned only when the programme **and** its university are approved.
`degree_level` uses the same values as Aplist: `bachelor`, `master`, `phd`, `foundation`, `other`.
Countries are ISO codes plus `country_name` in English; Aplist and Kahrabo show Russian names, so
map the code to their own country names.

If `API_TOKEN` is set in `.env`, the apps must send `Authorization: Bearer <token>`.

## The sources

| Source | Module | What it gives | Notes |
| --- | --- | --- | --- |
| Wikidata | `importers/wikidata.py` | Universities worldwide: name, country, city, website, logo | Kinds of institution in `TYPES`; add ids there to widen it |
| Hipo university-domains-list | `importers/hipo.py` | ~10,000 universities with web domains | Mainly helps recognise duplicates |
| US College Scorecard | `importers/scorecard.py` | US universities and programmes (field of study × degree), out-of-state tuition | Needs `SCORECARD_API_KEY`. No deadlines or requirements published |
| Australia CRICOS | `importers/cricos.py` | Institutions and degree courses for overseas students, fees | Fee per year = course fee ÷ (weeks ÷ 52); the original total is on the card |

To add a source: copy one of the modules, give the class a new `name`, make `fetch()` yield
`UniversityData` (and `ProgrammeData` after its university), and add it to `importers/__init__.py`.
Everything else — duplicates, fingerprints, history, statuses — is handled by `ingest.py`.

## Weekly automatic import (GitHub Actions)

`.github/workflows/unidb-import.yml` runs every Monday at 03:00 UTC, and
on demand from the Actions tab ("Run workflow").

Because the database will be too big to store in git, it lives as a file attached to a GitHub
release called **unidb-data**. Each week the workflow downloads it, runs `import_all` and uploads
the updated file. It never replaces an existing database with a new one if the download fails.

Repository: https://github.com/soliev-muhammad/unidb (public). Set up once:

1. Repository → Settings → Secrets and variables → Actions → add `UNIDB_CONTACT` and
   `SCORECARD_API_KEY`.
2. Install the GitHub CLI from https://cli.github.com and run `gh auth login` once.

Reviewing with the weekly import:

```powershell
python -m unidb.sync download   # get the latest database
python -m unidb.serve           # review on http://127.0.0.1:8000/admin
python -m unidb.sync upload     # send your decisions back
```

`download` refuses to overwrite review work you haven't uploaded. If an import ran while you
were reviewing, your upload wins and nothing is lost: the next import notices the same source
changes again, because it compares fingerprints.

Prefer not to use GitHub? Run `python -m unidb.import_all` on your PC instead, e.g. weekly with
Windows Task Scheduler (action: `C:\path\to\unidb\.venv\Scripts\python.exe`, arguments
`-m unidb.import_all`, start in: the `unidb` folder).

## Files

| Path | What it is |
| --- | --- |
| `unidb/models.py` | The tables: universities, programmes, source_records, history |
| `unidb/ingest.py` | The import engine: duplicates, fingerprints, history, statuses |
| `unidb/importers/` | One module per source, all with the same interface (`base.py`) |
| `unidb/import_all.py` | Runs all importers |
| `unidb/review.py` | Approve / later review / reject / edit / approve all |
| `unidb/web/` | Admin page and read API (FastAPI + Jinja2 templates) |
| `unidb/sync.py` | Download / upload the database to GitHub |
| `data/unidb.sqlite` | The database (not committed) |
| `tests/` | Tests; they use a temporary database and no internet |
