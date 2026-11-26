#!/usr/bin/env python3
"""tools/review.py - work the review queue: list / show / approve / edit / reject / close / send.

    python3 tools/review.py list [--status pending_review] [--kind chase]
    python3 tools/review.py show <id>
    python3 tools/review.py approve <id> [--note "..."]
    python3 tools/review.py edit <id> --body-file draft.txt [--subject "..."] [--note "..."]
    python3 tools/review.py reject <id> --reason "wrong tone" [--close-quote]
    python3 tools/review.py close <quote_id> --reason "guest called to book"
    python3 tools/review.py quotes [--status open]
    python3 tools/review.py retry <id>          # re-queue a failed send
    python3 tools/review.py send                # send everything approved (live mode only)
    python3 tools/review.py stale               # go-live step: clear the shadow-era queue

Only this tool writes `approved` / `edited` / `rejected` for a person. Approving in
`mode: shadow` is recorded and sends nothing. Approving a chase fills `approved_at`, so
the next chase can follow. Nothing here bypasses `mode: shadow` - see docs/safety.md.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS = Path(__file__).resolve().parent
for path in (str(REPO_ROOT), str(TOOLS)):
    if path not in sys.path:
        sys.path.insert(0, path)

import followup as fu  # noqa: E402
import handoff as ho  # noqa: E402
import quotes as qx  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.review import (WriteBlocked, approve, edit, list_queue, reject, retry,  # noqa: E402
                         show, stale_backlog)
from core.store import Store, StoreError  # noqa: E402


def _intake(settings) -> str:
    ho.bind(settings)
    try:
        return ho.intake_decision()[0]
    except ho.HandoffError:
        return "imap"


def _write_file(settings, store, quote_id: str, status: str | None = None) -> None:
    """Mirror a change into the quote file, for a quote that came from the shared folder."""
    ho.bind(settings)
    if qx.quote_source(store, quote_id) != "handoff" or not ho.shared_folder_present():
        return
    fields: dict = {"chases": qx.chase_entries(store, quote_id)}
    if status:
        fields["status"] = status
    ho.update_quote(quote_id, **fields)


def _label(item) -> str:
    payload = item.payload or {}
    if item.kind == "chase":
        flags = []
        if payload.get("late"):
            flags.append("late")
        if payload.get("needs_human_reasons"):
            flags.append("check: " + "; ".join(payload["needs_human_reasons"]))
        tail = f"  [{', '.join(flags)}]" if flags else ""
        return f"chase {payload.get('n')} for {payload.get('quote_id')} ({payload.get('guest', '')}){tail}"
    if item.kind == "reply":
        return f"reply from {payload.get('from', '')} on {', '.join(payload.get('quote_ids', []))}"
    return payload.get("subject", "")


def cmd_list(store, args) -> int:
    items = list_queue(store, status=args.status, kind=args.kind, limit=args.limit)
    if not items:
        print("Nothing is waiting for you.")
        return 0
    print(f"{len(items)} item(s) waiting:\n")
    for item in items:
        sample = " [SAMPLE]" if item.is_sample else ""
        print(f"  {item.id}  {item.review_status:<14} {item.kind:<6} {_label(item)[:100]}{sample}")
    print("\nRun `python3 tools/review.py show <id>` for the full draft.")
    return 0


def cmd_show(store, args) -> int:
    try:
        detail = show(store, args.id)
    except KeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(detail, indent=2, ensure_ascii=False, default=str))
    return 0


def _need_chase(store, item_id: str):
    item = store.get_item(item_id)
    if item is None:
        raise StoreError(f"no item {item_id}")
    return item


def cmd_approve(store, settings, args) -> int:
    item = _need_chase(store, args.id)
    if item.kind != "chase":
        print("error: this item has no draft to approve. Read it, then dismiss it with "
              f"`python3 tools/review.py reject {item.id} --reason \"read\"`.", file=sys.stderr)
        return 1
    done = approve(store, args.id, note=args.note or "")
    _after_approval(store, settings, done)
    print(f"approved {done.id} - in the send queue" +
          (" (mode is shadow: recorded, nothing is sent)" if settings.mode == "shadow" else ""))
    return 0


def _after_approval(store, settings, item) -> None:
    link = qx.chase_for_item(store, item.id)
    if link:
        qx.stamp_chase(store, link[0], link[1], "approved_at")
        _write_file(settings, store, link[0])


def cmd_edit(store, settings, args) -> int:
    item = _need_chase(store, args.id)
    if item.kind != "chase":
        print("error: only a chase draft can be edited.", file=sys.stderr)
        return 1
    new_draft = dict(item.draft or {})
    new_draft["body"] = Path(args.body_file).read_text(encoding="utf-8")
    if args.subject:
        new_draft["subject"] = args.subject
    done = edit(store, args.id, new_draft, note=args.note or "")
    _after_approval(store, settings, done)
    print(f"edited {done.id} - in the send queue")
    return 0


def cmd_reject(store, settings, args) -> int:
    item = reject(store, args.id, reason=args.reason or "")
    print(f"rejected {item.id}")
    link = qx.chase_for_item(store, item.id)
    if link and args.close_quote:
        _close_quote(store, settings, link[0], args.reason or "closed with a rejected chase")
    return 0


def _close_quote(store, settings, quote_id: str, reason: str) -> None:
    quote = qx.get_quote(store, quote_id)
    if quote is None:
        raise StoreError(f"no quote {quote_id} is tracked here (run `make run` first)")
    qx.set_status(store, quote_id, "closed", reason or "closed by a person")
    for item in store.list_items(status=["pending_review", "needs_human", "stale"], kind="chase"):
        link = qx.chase_for_item(store, item.id)
        if link and link[0] == quote_id:
            store.transition(item.id, "rejected", "human", {"reason": "quote closed"})
    _write_file(settings, store, quote_id, "closed")
    print(f"closed {quote_id}: no more chases")


def cmd_close(store, settings, args) -> int:
    _close_quote(store, settings, args.quote_id, args.reason or "")
    return 0


def _chase_state(row) -> str:
    if row.sent_at:
        return "sent"
    if row.approved_at:
        return "approved"
    if row.skipped_reason:
        return "skipped"
    return row.item_status or "drafted"


def cmd_quotes(store, args) -> int:
    rows = qx.list_quotes(store, args.status)
    if not rows:
        print("No quotes are tracked yet. Run `make run`, or read workflows/20-quotes-csv.md.")
        return 0
    print(f"{len(rows)} quote(s):\n")
    for q in rows:
        chases = qx.chase_rows(store, q.quote_id)
        state = ", ".join(f"chase {n}: {_chase_state(r)}" for n, r in sorted(chases.items())) or "no chase yet"
        why = qx.stop_reason_of(store, q.quote_id)
        print(f"  {q.quote_id}  {q.status:<9} {q.guest_name[:22]:<22} {state}" + (f"  ({why})" if why and q.status != "open" else ""))
    return 0


def cmd_retry(store, args) -> int:
    item = retry(store, args.id)
    print(f"queued {item.id} for another send attempt")
    return 0


def cmd_send(store, settings, args) -> int:
    if not settings.is_live:
        waiting = len(store.list_items(status=["approved", "edited"], kind="chase", limit=500))
        print(f"mode is {settings.mode}: nothing is sent. {waiting} approved chase(s) stay "
              "recorded. See workflows/90-go-live.md.")
        return 0
    ho.bind(settings)
    ctx = fu.Context.create(settings, store, intake=_intake(settings))
    sent = fu.send_approved(ctx)
    for line in ctx.notes:
        print(line)
    print(f"\n{sent} sent.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list", help="what is waiting for a person")
    p.add_argument("--status", default=None)
    p.add_argument("--kind", default=None, help="chase or reply")
    p.add_argument("--limit", type=int, default=50)
    p = sub.add_parser("show", help="full detail for one item")
    p.add_argument("id")
    p = sub.add_parser("approve", help="approve the draft unchanged")
    p.add_argument("id")
    p.add_argument("--note", default="")
    p = sub.add_parser("edit", help="rewrite the draft, then queue it")
    p.add_argument("id")
    p.add_argument("--body-file", required=True)
    p.add_argument("--subject", default=None)
    p.add_argument("--note", default="")
    p = sub.add_parser("reject", help="discard a draft, or dismiss a reply")
    p.add_argument("id")
    p.add_argument("--reason", "--note", dest="reason", default="")
    p.add_argument("--close-quote", action="store_true", help="also stop all chases for this quote")
    p = sub.add_parser("close", help="close a quote: no more chases")
    p.add_argument("quote_id")
    p.add_argument("--reason", default="")
    p = sub.add_parser("quotes", help="every tracked quote and its state")
    p.add_argument("--status", default=None)
    p = sub.add_parser("retry", help="re-queue a failed send")
    p.add_argument("id")
    sub.add_parser("send", help="send everything approved (live mode only)")
    sub.add_parser("stale", help="go-live step: mark everything still un-sent as stale")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    store = Store(settings)
    qx.ensure_schema(store)
    try:
        if args.command == "list":
            return cmd_list(store, args)
        if args.command == "show":
            return cmd_show(store, args)
        if args.command == "approve":
            return cmd_approve(store, settings, args)
        if args.command == "edit":
            return cmd_edit(store, settings, args)
        if args.command == "reject":
            return cmd_reject(store, settings, args)
        if args.command == "close":
            return cmd_close(store, settings, args)
        if args.command == "quotes":
            return cmd_quotes(store, args)
        if args.command == "retry":
            return cmd_retry(store, args)
        if args.command == "send":
            return cmd_send(store, settings, args)
        if args.command == "stale":
            moved = stale_backlog(store)
            print(f"marked {len(moved)} item(s) stale. Nothing from before go-live will be sent.")
            return 0
        parser.error(f"unknown command {args.command}")
        return 2
    except (StoreError, ho.HandoffError, ConfigError) as exc:
        print(f"cannot do that: {exc}", file=sys.stderr)
        return 1
    except WriteBlocked as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
