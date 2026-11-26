#!/usr/bin/env python3
"""tools/report.py - what the agent did, and what it cost.

    make report
    python3 tools/report.py
    python3 tools/report.py --json

Reads data/agent.db only; nothing here calls a model or a mailbox.

``quotes``        tracked quotes by state: open, replied, booked (won), declined, expired, closed.
``chases``        quotes chased once, chased twice, and how many chases were sent or approved.
``after chase``   quotes that were answered or booked after chase 1 or after chase 2.
``days to reply`` median days from the quote to the guest's answer.
``review``        how many chase drafts a person approved unchanged, edited or rejected.
``spend``         model calls, tokens and cost (core.store.usage_totals).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS = Path(__file__).resolve().parent
for path in (str(REPO_ROOT), str(TOOLS)):
    if path not in sys.path:
        sys.path.insert(0, path)

import quotes as qx  # noqa: E402
from chase_engine import to_dt  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.store import Store, StoreError  # noqa: E402

STATES = ("open", "replied", "booked", "declined", "expired", "closed")


def quote_states(store: Store) -> dict:
    rows = store.db.execute("SELECT status, COUNT(*) AS n FROM tracked_quotes GROUP BY status").fetchall()
    counts = {s: 0 for s in STATES}
    counts.update({r["status"]: r["n"] for r in rows})
    return {"total": sum(counts.values()), **counts}


def chase_summary(store: Store) -> dict:
    real = "skipped_reason = ''"
    one = store.db.execute(f"SELECT COUNT(DISTINCT quote_id) AS n FROM chases WHERE {real}").fetchone()["n"]
    two = store.db.execute(
        f"SELECT COUNT(*) AS n FROM (SELECT quote_id FROM chases WHERE {real} "
        "GROUP BY quote_id HAVING COUNT(*) = 2)").fetchone()["n"]
    sent = store.db.execute("SELECT COUNT(*) AS n FROM chases WHERE sent_at != ''").fetchone()["n"]
    approved = store.db.execute(
        "SELECT COUNT(*) AS n FROM chases WHERE approved_at != '' AND sent_at = ''").fetchone()["n"]
    late = store.db.execute("SELECT COUNT(*) AS n FROM chases WHERE late=1").fetchone()["n"]
    return {"chased_once_or_more": one, "chased_twice": two, "sent": sent,
            "approved_not_sent": approved, "late": late}


def after_chase(store: Store) -> dict:
    """Quotes that ended `replied` or `booked` after a chase was approved or sent."""
    out = {"after_chase_1": 0, "after_chase_2": 0, "without_chase": 0}
    rows = store.db.execute(
        "SELECT quote_id, stopped_at FROM tracked_quotes WHERE status IN ('replied','booked')").fetchall()
    for r in rows:
        stop = to_dt(r["stopped_at"])
        marks = {}
        for c in store.db.execute("SELECT n, approved_at, sent_at FROM chases WHERE quote_id=?",
                                  (r["quote_id"],)):
            at = to_dt(c["sent_at"] or c["approved_at"])
            if at is not None and stop is not None and at <= stop:
                marks[int(c["n"])] = at
        if 2 in marks:
            out["after_chase_2"] += 1
        elif 1 in marks:
            out["after_chase_1"] += 1
        else:
            out["without_chase"] += 1
    return out


def days_to_reply(store: Store) -> dict:
    days = []
    for r in store.db.execute("SELECT sent_at, replied_at FROM tracked_quotes WHERE replied_at != ''"):
        a, b = to_dt(r["sent_at"]), to_dt(r["replied_at"])
        if a and b:
            days.append((b - a).total_seconds() / 86400)
    return {"n": len(days), "median_days": round(statistics.median(days), 1) if days else None}


def review_stats(store: Store) -> dict:
    rows = store.db.execute(
        "SELECT e.item_id, e.action FROM events e JOIN items i ON i.id = e.item_id "
        "WHERE i.kind='chase' AND e.action IN ('status:edited','status:approved','status:rejected')").fetchall()
    edited = {r["item_id"] for r in rows if r["action"] == "status:edited"}
    approved = {r["item_id"] for r in rows if r["action"] == "status:approved"} - edited
    rejected = {r["item_id"] for r in rows if r["action"] == "status:rejected"}
    decided = len(edited) + len(approved)
    return {"approved_unchanged": len(approved), "edited": len(edited), "rejected": len(rejected),
            "edit_rate": (len(edited) / decided) if decided else 0.0}


def build_report(store: Store, since: str | None = None) -> dict:
    return {"quotes": quote_states(store), "chases": chase_summary(store),
            "after_chase": after_chase(store), "days_to_reply": days_to_reply(store),
            "review": review_stats(store), "spend": store.usage_totals(since=since)}


def print_report(rep: dict) -> None:
    q = rep["quotes"]
    print("Inbox Follow-up AI - report\n")
    print(f"Quotes tracked: {q['total']}")
    print(f"  open {q['open']}, replied {q['replied']}, booked (won) {q['booked']}, "
          f"declined (lost) {q['declined']}, expired {q['expired']}, closed {q['closed']}")
    c = rep["chases"]
    print(f"\nChases: {c['chased_once_or_more']} quote(s) chased at least once, "
          f"{c['chased_twice']} chased twice; {c['sent']} sent, "
          f"{c['approved_not_sent']} approved and waiting for live mode, {c['late']} drafted late.")
    a = rep["after_chase"]
    print(f"Answered or booked after chase 1: {a['after_chase_1']}; after chase 2: "
          f"{a['after_chase_2']}; with no chase before it: {a['without_chase']}.")
    d = rep["days_to_reply"]
    print("Median days from quote to answer: "
          + (f"{d['median_days']} (from {d['n']} answer(s))" if d["n"] else "no answers recorded yet") + ".")
    r = rep["review"]
    print(f"Review: {r['approved_unchanged']} approved as written, {r['edited']} edited "
          f"({r['edit_rate'] * 100:.0f}% edit rate), {r['rejected']} rejected.")
    s = rep["spend"]
    print(f"\nSpend: {s['calls']} model call(s), {s['input_tokens']} input + {s['output_tokens']} "
          f"output token(s), USD {s['cost_usd']:.4f}.")
    if s["calls"] and s["cost_usd"] == 0.0:
        print("  (0.00 is expected on mock, interactive and claude-code. Only the anthropic provider bills per token.)")
    if not q["total"]:
        print("\nNo quotes yet. Run `make demo`, then `make run` (see README.md).")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--since", default=None, help="ISO timestamp: only spend since then")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    store = Store(settings)
    qx.ensure_schema(store)
    try:
        rep = build_report(store, since=args.since)
    except StoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False, default=str))
    else:
        print_report(rep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
