"""tools/quotes.py - the agent's own tables and the places quotes come from.

Tables (added next to the core ones with `store.migrate`):

    tracked_quotes  one row per quote, by quote_id. A cache of the quote file in
                    handoff mode, the source of truth in standalone (CSV) mode.
    chases          one row per chase. UNIQUE (quote_id, n) and CHECK (n IN (1, 2)):
                    a third chase cannot be stored.
    suppressed      guests who asked not to be contacted (learned from replies).

Quotes come from `quotes/*.json` in the shared handoff folder, or from
`data/imports/open_quotes.csv` for a hotel with no router.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from chase_engine import ChaseRow, Quote, to_dt

SCHEMA = """
CREATE TABLE IF NOT EXISTS tracked_quotes (
  quote_id        TEXT PRIMARY KEY,
  agent           TEXT DEFAULT '',
  guest_email     TEXT DEFAULT '',
  guest_name      TEXT DEFAULT '',
  language        TEXT DEFAULT '',
  mailbox_address TEXT DEFAULT '',
  sent_message_id TEXT DEFAULT '',
  subject         TEXT DEFAULT '',
  sent_at         TEXT DEFAULT '',
  valid_until     TEXT DEFAULT '',
  check_in        TEXT DEFAULT '',
  check_out       TEXT DEFAULT '',
  total           REAL DEFAULT 0,
  currency        TEXT DEFAULT '',
  summary         TEXT DEFAULT '',
  room_types      TEXT DEFAULT '',
  status          TEXT NOT NULL DEFAULT 'open',
  stop_reason     TEXT DEFAULT '',
  shadow          INTEGER DEFAULT 0,
  source          TEXT DEFAULT 'handoff',
  first_seen_at   TEXT,
  updated_at      TEXT,
  stopped_at      TEXT DEFAULT '',
  replied_at      TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS chases (
  quote_id       TEXT NOT NULL,
  n              INTEGER NOT NULL CHECK (n IN (1, 2)),
  due_at         TEXT DEFAULT '',
  item_id        TEXT DEFAULT '',
  drafted_at     TEXT DEFAULT '',
  approved_at    TEXT DEFAULT '',
  sent_at        TEXT DEFAULT '',
  skipped_reason TEXT DEFAULT '',
  late           INTEGER DEFAULT 0,
  UNIQUE (quote_id, n)
);
CREATE TABLE IF NOT EXISTS suppressed (
  email    TEXT PRIMARY KEY,
  reason   TEXT DEFAULT '',
  added_at TEXT
);
"""

CSV_COLUMNS = ("quote_id", "guest_email", "guest_name", "language", "mailbox_address",
               "sent_message_id", "subject", "sent_at", "valid_until", "check_in",
               "check_out", "total", "currency", "summary")


def ensure_schema(store: Any) -> None:
    store.migrate(SCHEMA)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------
# reading quotes
# --------------------------------------------------------------------------
def _to_float(value: Any) -> float:
    try:
        return float(str(value).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def _room_types(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [p.strip() for p in str(value or "").replace(",", ";").split(";") if p.strip()]


def quote_from_dict(raw: dict) -> dict:
    """Normalise a quote file or a CSV row to the dict `upsert_quote` stores."""
    return {
        "quote_id": str(raw.get("quote_id") or "").strip(),
        "agent": str(raw.get("agent") or ""),
        "guest_email": str(raw.get("guest_email") or "").strip().lower(),
        "guest_name": str(raw.get("guest_name") or "").strip(),
        "language": str(raw.get("language") or "").strip().lower(),
        "mailbox_address": str(raw.get("mailbox_address") or "").strip().lower(),
        "sent_message_id": str(raw.get("sent_message_id") or "").strip(),
        "subject": str(raw.get("subject") or "").strip(),
        "sent_at": str(raw.get("sent_at") or "").strip(),
        "valid_until": str(raw.get("valid_until") or "").strip(),
        "check_in": str(raw.get("check_in") or "").strip()[:10],
        "check_out": str(raw.get("check_out") or "").strip()[:10],
        "total": _to_float(raw.get("total")),
        "currency": str(raw.get("currency") or "").strip().upper(),
        "summary": str(raw.get("summary") or "").strip(),
        "room_types": ";".join(_room_types(raw.get("room_types") or raw.get("room_type_ids"))),
        "status": str(raw.get("status") or "open").strip().lower() or "open",
        "shadow": 1 if str(raw.get("shadow", "")).strip().lower() in ("1", "true", "yes") else 0,
    }


def read_csv_quotes(path: Path) -> tuple[list[dict], list[str]]:
    """Read `open_quotes.csv`. Returns `(quotes, problems)`; a bad row is reported, never fatal."""
    quotes: list[dict] = []
    problems: list[str] = []
    if not path.exists():
        return quotes, [f"{path} not found"]
    with path.open(newline="", encoding="utf-8-sig") as fh:
        for line_no, row in enumerate(csv.DictReader(fh), start=2):
            row = {str(k or "").strip().lower(): v for k, v in row.items()}
            q = quote_from_dict(row)
            if not q["quote_id"] or not q["guest_email"] or to_dt(q["sent_at"]) is None:
                problems.append(f"{path.name} line {line_no}: needs quote_id, guest_email "
                                "and a readable sent_at")
                continue
            quotes.append({**q, "source": "csv"})
    return quotes, problems


def row_to_quote(row: Any) -> Quote:
    return Quote(
        quote_id=row["quote_id"], guest_email=row["guest_email"] or "",
        guest_name=row["guest_name"] or "", language=row["language"] or "",
        mailbox_address=row["mailbox_address"] or "",
        sent_message_id=row["sent_message_id"] or "", subject=row["subject"] or "",
        sent_at=row["sent_at"] or "", valid_until=row["valid_until"] or "",
        check_in=row["check_in"] or "", check_out=row["check_out"] or "",
        total=float(row["total"] or 0), currency=row["currency"] or "",
        summary=row["summary"] or "", status=row["status"] or "open",
        shadow=bool(row["shadow"]), agent=row["agent"] or "",
        room_types=_room_types(row["room_types"]))


def upsert_quote(store: Any, q: dict, source: str) -> Quote:
    """Insert or refresh one tracked quote. A status this agent set is never overwritten by an `open` file."""
    row = store.db.execute("SELECT * FROM tracked_quotes WHERE quote_id=?",
                           (q["quote_id"],)).fetchone()
    stamp = now_iso()
    cols = ("agent", "guest_email", "guest_name", "language", "mailbox_address",
            "sent_message_id", "subject", "sent_at", "valid_until", "check_in", "check_out",
            "total", "currency", "summary", "room_types", "shadow")
    if row is None:
        names = ["quote_id", *cols, "status", "source", "first_seen_at", "updated_at"]
        values = [q["quote_id"], *(q[c] for c in cols), q["status"], source, stamp, stamp]
        reason = "" if q["status"] == "open" else "set in the quote source"
        store.db.execute(
            f"INSERT INTO tracked_quotes ({','.join(names)}, stop_reason) "
            f"VALUES ({','.join('?' * (len(names) + 1))})", [*values, reason])
    else:
        sets = ", ".join(f"{c}=?" for c in cols)
        store.db.execute(f"UPDATE tracked_quotes SET {sets}, updated_at=? WHERE quote_id=?",
                         [*(q[c] for c in cols), stamp, q["quote_id"]])
        if row["status"] == "open" and q["status"] != "open":
            set_status(store, q["quote_id"], q["status"], "set in the quote source")
    return get_quote(store, q["quote_id"])  # type: ignore[return-value]


def get_quote(store: Any, quote_id: str) -> Quote | None:
    row = store.db.execute("SELECT * FROM tracked_quotes WHERE quote_id=?", (quote_id,)).fetchone()
    return row_to_quote(row) if row else None


def list_quotes(store: Any, status: str | None = None) -> list[Quote]:
    sql, params = "SELECT * FROM tracked_quotes", []
    if status:
        sql += " WHERE status=?"
        params.append(status)
    rows = store.db.execute(sql + " ORDER BY sent_at ASC, quote_id ASC", params).fetchall()
    return [row_to_quote(r) for r in rows]


def set_status(store: Any, quote_id: str, status: str, reason: str, at: str | None = None) -> None:
    stamp = at or now_iso()
    store.db.execute(
        "UPDATE tracked_quotes SET status=?, stop_reason=?, stopped_at=?, updated_at=?, "
        "replied_at=CASE WHEN ?='replied' THEN ? ELSE replied_at END WHERE quote_id=?",
        (status, reason, stamp, stamp, status, stamp, quote_id))


def quote_source(store: Any, quote_id: str) -> str:
    """Where a tracked quote came from: `handoff`, `csv` or `sent-folder`."""
    row = store.db.execute("SELECT source FROM tracked_quotes WHERE quote_id=?", (quote_id,)).fetchone()
    return (row["source"] if row else "") or ""


def stop_reason_of(store: Any, quote_id: str) -> str:
    row = store.db.execute("SELECT stop_reason FROM tracked_quotes WHERE quote_id=?",
                           (quote_id,)).fetchone()
    return (row["stop_reason"] if row else "") or ""


# --------------------------------------------------------------------------
# chases
# --------------------------------------------------------------------------
def chase_rows(store: Any, quote_id: str) -> dict[int, ChaseRow]:
    out: dict[int, ChaseRow] = {}
    for r in store.db.execute("SELECT * FROM chases WHERE quote_id=? ORDER BY n", (quote_id,)):
        status = ""
        if r["item_id"]:
            item = store.get_item(r["item_id"])
            status = item.review_status if item else ""
        out[int(r["n"])] = ChaseRow(
            n=int(r["n"]), due_at=r["due_at"] or "", item_id=r["item_id"] or "",
            drafted_at=r["drafted_at"] or "", approved_at=r["approved_at"] or "",
            sent_at=r["sent_at"] or "", skipped_reason=r["skipped_reason"] or "",
            item_status=status)
    return out


def insert_chase(store: Any, quote_id: str, n: int, *, due_at: str, item_id: str = "",
                 late: bool = False, skipped_reason: str = "", at: str | None = None) -> bool:
    """INSERT OR IGNORE. False means the row already existed (the unique key said no)."""
    cur = store.db.execute(
        "INSERT OR IGNORE INTO chases (quote_id, n, due_at, item_id, drafted_at, "
        "skipped_reason, late) VALUES (?,?,?,?,?,?,?)",
        (quote_id, n, due_at, item_id, "" if skipped_reason else (at or now_iso()),
         skipped_reason, 1 if late else 0))
    return cur.rowcount == 1


def chase_for_item(store: Any, item_id: str) -> tuple[str, int] | None:
    row = store.db.execute("SELECT quote_id, n FROM chases WHERE item_id=?", (item_id,)).fetchone()
    return (row["quote_id"], int(row["n"])) if row else None


def stamp_chase(store: Any, quote_id: str, n: int, field_name: str, value: str | None = None) -> None:
    if field_name not in ("approved_at", "sent_at"):
        raise ValueError("only approved_at and sent_at can be stamped")
    store.db.execute(f"UPDATE chases SET {field_name}=? WHERE quote_id=? AND n=?",
                     (value or now_iso(), quote_id, n))


def import_file_chases(store: Any, quote_id: str, entries: list) -> int:
    """Copy chases a quote file already lists (from an earlier install) into the table. Returns rows added."""
    added = 0
    for e in entries or []:
        try:
            n = int(e.get("n", 0))
        except (TypeError, ValueError):
            continue
        if n not in (1, 2):
            continue
        cur = store.db.execute(
            "INSERT OR IGNORE INTO chases (quote_id, n, due_at, item_id, drafted_at, approved_at, "
            "sent_at) VALUES (?,?,?,?,?,?,?)",
            (quote_id, n, str(e.get("due_at") or ""), "", str(e.get("drafted_at") or ""),
             str(e.get("approved_at") or ""), str(e.get("sent_at") or "")))
        added += cur.rowcount
    return added


def file_chase_rows(entries: list) -> dict[int, ChaseRow]:
    """The same entries as in-memory rows (used by a dry run, which writes nothing)."""
    out: dict[int, ChaseRow] = {}
    for e in entries or []:
        try:
            n = int(e.get("n", 0))
        except (TypeError, ValueError):
            continue
        if n in (1, 2):
            out[n] = ChaseRow(n=n, due_at=str(e.get("due_at") or ""),
                              drafted_at=str(e.get("drafted_at") or ""),
                              approved_at=str(e.get("approved_at") or ""),
                              sent_at=str(e.get("sent_at") or ""))
    return out


def chase_entries(store: Any, quote_id: str) -> list[dict]:
    """The `chases` list for the quote file: `{n, due_at, drafted_at, approved_at, sent_at}`."""
    out = []
    for n, r in sorted(chase_rows(store, quote_id).items()):
        if r.skipped_reason:
            continue
        out.append({"n": n, "due_at": r.due_at, "drafted_at": r.drafted_at,
                    "approved_at": r.approved_at, "sent_at": r.sent_at})
    return out


# --------------------------------------------------------------------------
# do not contact
# --------------------------------------------------------------------------
def load_do_not_contact(settings: Any) -> list[str]:
    """Entries of the do-not-contact file: full addresses, or `@domain` / bare domains."""
    rel = str(settings.agent_get("do_not_contact_file", "knowledge/do-not-contact.csv"))
    path = Path(rel)
    if not path.is_absolute():
        path = Path(settings.root) / path
    if not path.exists():
        example = path.with_name(path.name.replace(".csv", ".example.csv"))
        path = example if example.exists() else path
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        text = line.split("#", 1)[0].strip()
        if not text:
            continue
        first = text.split(",", 1)[0].strip().lower()
        if first and first not in ("address", "email"):
            entries.append(first)
    return entries


def matches_dnc(email: str, entries: list[str]) -> bool:
    email = (email or "").strip().lower()
    domain = email.rsplit("@", 1)[-1]
    for entry in entries:
        if entry == email or entry.lstrip("@") == domain and "@" not in entry.lstrip("@"):
            return True
    return False


def suppress(store: Any, email: str, reason: str) -> None:
    store.db.execute("INSERT OR IGNORE INTO suppressed (email, reason, added_at) VALUES (?,?,?)",
                     (email.lower(), reason, now_iso()))


def is_suppressed(store: Any, email: str) -> bool:
    return store.db.execute("SELECT 1 FROM suppressed WHERE email=?",
                            (email.lower(),)).fetchone() is not None
