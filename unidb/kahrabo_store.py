"""Edit the Kahrabo website's content (website/src/data/*.json, src/guides/*.md) from KrEd-DB.

The files stay the store (they are in git and Vercel builds from them). Reading, validation and
safe saving are done by the website's own Node helper (website/scripts/editor/cli.mjs, the same
rules as `npm run validate`), so the rules exist once. This module runs that helper and turns form
fields into records and back, driven by the field list in website/scripts/editor/schema.mjs.

Form field names are paths: "f.page.steps.2.title" is record["page"]["steps"][2]["title"].
"""
from __future__ import annotations

import json
import shutil
import subprocess
from copy import deepcopy

from . import config


class StoreError(Exception):
    pass


def _run(command: str, payload: dict | None = None) -> dict:
    node = shutil.which("node")
    cli = config.WEBSITE_DIR / "scripts" / "editor" / "cli.mjs"
    if not node:
        raise StoreError("Node.js is not installed (needed to read and check the website's data).")
    if not cli.exists():
        raise StoreError(f"Kahrabo website not found at {config.WEBSITE_DIR}. Set KAHRABO_WEBSITE_DIR in .env.")
    proc = subprocess.run([node, str(cli), command], cwd=config.WEBSITE_DIR, capture_output=True, timeout=60,
                          input=json.dumps(payload).encode() if payload is not None else None)
    if proc.returncode != 0:
        raise StoreError(proc.stderr.decode("utf-8", "replace").strip()[-2000:] or "The website helper failed.")
    return json.loads(proc.stdout.decode("utf-8"))


def read() -> dict:
    """{schema, references, data, hashes, errors}"""
    return _run("read")


def save(collection: str, records: list, hashes: dict, rename: dict | None = None) -> dict:
    """{status, body}: 200 ok · 409 changed elsewhere · 422 {errors} · 400"""
    return _run("save", {"collection": collection, "records": records, "hashes": hashes, "rename": rename})


def set_approved(kind: str, flags: dict[str, bool]) -> list[str]:
    """Write "approved" (shown on the website) for records of one kind, by slug. Returns the slugs that changed.
    Raises StoreError if the website's files can't be read or saved."""
    if not flags:
        return []
    store = read()
    records = [dict(r) for r in store["data"][kind]]
    changed = []
    for r in records:
        if r.get("slug") in flags and bool(r.get("approved")) != flags[r["slug"]]:
            r["approved"] = flags[r["slug"]]
            changed.append(r["slug"])
    if changed:
        result = save(kind, records, store["hashes"])
        if result["status"] != 200:
            body = result["body"]
            raise StoreError("; ".join(body.get("errors") or [body.get("error", "not saved")]))
    return changed


# ── Records ↔ form fields ────────────────────────────────────────────────────

ROWS_EXTRA = 2  # empty rows offered for adding


def title_of(spec: dict, rec: dict) -> str:
    return str(rec.get(spec.get("titleField", "name")) or rec.get("slug") or "(untitled)")


def _text(raw: str | None, original):
    """Browsers send CRLF; an empty box keeps null where the file had null, "" where it had ""."""
    value = (raw or "").replace("\r\n", "\n")
    if value == "" and original is None:
        return None
    return value


def _number(raw: str | None):
    raw = (raw or "").strip().replace(",", ".")
    if not raw:
        return None
    try:
        number = float(raw)
    except ValueError:
        raise ValueError(f"“{raw}” is not a number") from None
    return int(number) if number.is_integer() and "." not in raw else number


def _list(raw: str | None) -> list[str]:
    return [line.strip() for line in (raw or "").replace("\r\n", "\n").split("\n") if line.strip()]


def parse(fields: list[dict], form, prefix: str, original: dict) -> dict:
    """Form → record. Starts from the original, so keys the form does not show are kept as they were."""
    out = dict(original or {})
    for f in fields:
        key, typ, name = f["key"], f.get("type", "text"), f"{prefix}.{f['key']}"
        old = (original or {}).get(key)
        if typ == "group":
            out[key] = parse(f["fields"], form, name, old if isinstance(old, dict) else {})
        elif typ == "rows":
            out[key] = _parse_rows(f, form, name, old if isinstance(old, list) else [])
        elif typ in ("multi", "multiref"):
            out[key] = [v for v in form.getlist(name) if v]
        elif typ == "list":
            out[key] = _list(form.get(name))
        elif typ == "number":
            try:
                out[key] = _number(form.get(name))
            except ValueError as exc:
                raise ValueError(f"{f['label']}: {exc}") from None
        elif typ == "bool":
            out[key] = form.get(name) == "on"
        elif typ == "date":
            out[key] = (form.get(name) or "").strip() or None
        elif typ in ("select", "ref", "owner", "timezone"):
            value = (form.get(name) or "").strip()
            out[key] = value if value or old is not None else None
        else:  # text, textarea, rich
            out[key] = _text(form.get(name), old)
        if original is not None and key not in original and _blank(out[key]):
            del out[key]  # a field added to the schema later stays out of old records until it is filled in
    return out


def _blank(value) -> bool:
    return value is None or value is False or value == "" or value == []


def _parse_rows(f: dict, form, name: str, old_rows: list) -> list:
    rows = []
    for i in range(len(old_rows) + ROWS_EXTRA):
        if form.get(f"{name}.{i}.__remove") == "on":
            continue
        old = old_rows[i] if i < len(old_rows) else {}
        row = dict(old)
        for col in f["columns"]:
            raw = form.get(f"{name}.{i}.{col['key']}")
            row[col["key"]] = _list(raw) if col.get("type") == "list" else (raw or "").replace("\r\n", "\n")
        if i >= len(old_rows) and not any(row.get(c["key"]) for c in f["columns"]):
            continue  # an empty row left empty
        try:
            order = float(form.get(f"{name}.{i}.__order") or i + 1)
        except ValueError:
            order = i + 1
        rows.append((order, i, row))
    return [row for _, _, row in sorted(rows, key=lambda t: (t[0], t[1]))]


def new_record(spec: dict) -> dict:
    return deepcopy(spec.get("defaults", {}))


def find_references(references: dict, data: dict, kind: str, slug: str) -> list[str]:
    """Records that point at this one (deleting it would break them)."""
    found = []
    for target, field, *owner in references.get(kind, []):
        for rec in data.get(target, []):
            if owner and rec.get("ownerType") != owner[0]:
                continue
            value = rec.get(field)
            if value == slug or (isinstance(value, list) and slug in value):
                found.append(f"{target}: {rec.get('slug') or rec.get('title') or rec.get('name')}")
    return found
