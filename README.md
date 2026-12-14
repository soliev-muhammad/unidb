# KrEd-DB (folder and package: unidb) — shared university database

Loads universities and programmes automatically from public sources, lets you review them on a
simple admin page, decides what **Kahrabo** uses, and is the one database for both websites:
Kahrabo's content is edited here, and Aplist gets a copy with **Sync with Aplist** (Aplist decides what
its collection uses in its own admin). The folder, Python package and GitHub repository keep
the name `unidb`; only the name on screen is KrEd-DB.

**Two workspaces**, each with its own colour band and an always-visible switcher, so you know
where you are working:

| Workspace | Colour | Address | What you do there |
| --- | --- | --- | --- |
| All data | black | `/admin` | Review the facts (queue), edit, countries by region, permanent delete, **Sync with Aplist** |
| Kahrabo | amber | `/admin/kahrabo` | Link the website's universities/programmes to shared records, see where facts differ, approve for Kahrabo, **Edit content** (forms over the website's data files) |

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
| KrEd-DB + API | `python -m unidb.serve` → http://127.0.0.1:8000/admin |
| Run the tests | `python -m pytest` |

The first full import takes roughly 15–30 minutes (Wikidata is asked one country at a time, politely).
Later runs only change what changed.

## How reviewing works

Open http://127.0.0.1:8000/admin and log in with `ADMIN_PASSWORD`.

Each record has two statuses:

- **Facts** (`status`, All data workspace): pending / approved / later review / rejected. Are the
  facts right?
- **Kahrabo** (`kahrabo_status`): not decided / approved / not used, plus "changed, look again" when a
  source changed a record you had approved for Kahrabo. Approving for Kahrabo also marks the facts as
  approved (and, for a programme, its university's). (`aplist_status` is still in the file, unused.)

The All data queue:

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
- **Delete permanently…** — on rejected records and at the bottom of the edit form. Asks for
  confirmation; a university takes its programmes with it. Its source records stay, marked
  "do not import again", so imports never bring it back. A history entry keeps the last values.
- **Countries** — region → country → universities. The region is worked out from the country code
  (`unidb/regions.py`); English and Russian names can be corrected.

The Kahrabo workspace reads `website/src/data/*.json` (set `KAHRABO_WEBSITE_DIR` in `.env` if the
website is elsewhere). For each Kahrabo university or programme: **Link to a
shared record** (suggestions from the English name and the official website in links.json, or
search), then the facts side by side with differences in red. Nothing is copied in either
direction. The website shows only approved records: **Approve for Kahrabo** ticks "Approved" in the
website's file, **Don't use** / **Not decided** untick it (a source change, "look again", leaves it), and the
tick in Edit content sets the decision back here. Each record shows whether it is on the website. 

**Edit content** (Kahrabo workspace) edits all of the website's content: countries, universities,
programmes, scholarships, official links, FAQ, service prices and guides. The website's files stay
the store; KrEd-DB reads and saves them through the website's own helper
(`website/scripts/editor/cli.mjs`, needs Node.js), so the checks of `npm run validate`, backups,
"changed elsewhere" protection and slug renames are the same as before. Forms are drawn from
`website/scripts/editor/schema.mjs` (`unidb/kahrabo_store.py`, templates `kahrabo_list.html`,
`kahrabo_form.html`, `_field.html`). Linked records show the shared facts with **Copy** buttons.

**Sync with Aplist** (All data → Sync with Aplist, or `python -m unidb.aplist_sync`; `unidb/aplist_sync.py`).
Aplist is online and KrEd-DB on this PC, so KrEd-DB calls Aplist (`APLIST_URL`, `APLIST_TOKEN` in `.env`,
the same secret as `KRED_TOKEN` in Aplist's `.env`):

1. It fetches the entries you approved in Aplist admin (Одобрение) that KrEd-DB doesn't have yet —
   universities users added themselves, Kahrabo entries sent without a shared record — and adds them
   through the import engine as source `aplist`, with approved facts (a university KrEd-DB already
   knows gets it as one more source). Their ids go back, so Aplist links each template to its record.
2. It sends Aplist a copy of every record that isn't rejected (about 31,000, in batches; a few seconds
   locally). Aplist uses it for "Из KrEd-DB" (search and add) and to offer "KrEd-DB has a newer value"
   on its templates. Aplist never changes a template by itself.

**To Aplist** (Kahrabo → Edit content, on a university or programme) puts that record into Aplist
admin's approval window: the linked shared record with its facts, or — not linked — Kahrabo's facts
with the university's English name (refused without one: Aplist's university data is English, and
the English name lets KrEd-DB match the university it already has).

Rules the importer follows:

- Running an import again never creates duplicates. Records are recognised by their source id,
  and a university already brought in by another source is recognised by its website domain or
  its name within the same country — the new source is then linked to the existing record.
- Each record remembers a fingerprint (hash) of what its source sent. When the fingerprint
  changes, the old version goes to the history and the record goes back to **pending**, even if
  it was approved or rejected. A Kahrabo approval goes back to "changed, look again".
- Fields you corrected by hand are never overwritten by an import (the edit form lets you
  release them again). The record still comes back for review when its source changes.

## Read API for the apps

Approved records only. Interactive documentation: http://127.0.0.1:8000/api/docs

Add `for=kahrabo` to get only what Kahrabo may use. Without `for`, records whose facts are approved
are returned. (Aplist doesn't read this API any more: it gets a copy with Sync with Aplist.)

| Endpoint | Filters |
| --- | --- |
| `GET /api/universities` | `for`, `country` (ISO code, e.g. `LV`), `q` (part of the name), `limit` (≤1000), `offset` |
| `GET /api/universities/{id}` | — |
| `GET /api/programmes` | `for`, `country`, `university_id`, `degree_level`, `q`, `limit`, `offset` |

Programmes are returned only when the programme is approved (for that product, with `for`) **and** its university's facts are approved.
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
| `unidb/models.py` | The tables: universities, programmes, source_records, countries, history |
| `unidb/db.py` | Connection; on start adds missing columns to an older file (backup to `data/backups/` first) and fills countries |
| `unidb/regions.py` | Country code → region |
| `unidb/aplist_sync.py` | Sync with Aplist (approved entries in, copy out) and To Aplist |
| `unidb/kahrabo_files.py` | Reads the Kahrabo website's data files and compares facts |
| `unidb/ingest.py` | The import engine: duplicates, fingerprints, history, statuses |
| `unidb/importers/` | One module per source, all with the same interface (`base.py`) |
| `unidb/import_all.py` | Runs all importers |
| `unidb/review.py` | Approve / later review / reject / edit / approve all; Kahrabo status; Kahrabo links; permanent delete |
| `unidb/web/` | `app.py` (All data, Sync with Aplist, API), `kahrabo.py`, `queue.py`, `common.py`; Jinja2 templates |
| `unidb/sync.py` | Download / upload the database to GitHub |
| `data/unidb.sqlite` | The database (not committed) |
| `tests/` | Tests; they use a temporary database and no internet |
