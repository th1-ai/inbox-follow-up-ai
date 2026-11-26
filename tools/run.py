#!/usr/bin/env python3
"""tools/run.py - The Nudger's main loop: collect quotes -> stop checks -> due chases -> draft -> queue.

    python3 tools/run.py --once
    python3 tools/run.py --watch
    python3 tools/run.py --once --dry-run
    python3 tools/run.py --once --replies-only      # reply detection and live sends only
    python3 tools/run.py --once --limit 50 --provider mock

One pass: read the open quotes (shared handoff folder or data/imports/open_quotes.csv),
read the mailbox (read-only) to see who answered, stop what must stop, and draft the
follow-up that is due. Every draft waits in the review queue for a person.
In `mode: live`, chases a person approved are sent at the end of the pass.

`--dry-run` lists what the pass would do and calls no model. It writes no business
rows, no quote files and no handoff files. It may create the empty database and one
`runs` row flagged `dry_run`; an `interactive` provider is not asked anything.

Exit codes: 0 ok, 3 waiting on an `interactive` answer (see the message), 1 a real error.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS = Path(__file__).resolve().parent
for path in (str(REPO_ROOT), str(TOOLS)):
    if path not in sys.path:
        sys.path.insert(0, path)

import followup as fu  # noqa: E402
import handoff as ho  # noqa: E402
from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.llm import LLMError, LLMPendingInteractive  # noqa: E402
from core.log import Run, get_logger, summary_line  # noqa: E402
from core.review import WriteBlocked  # noqa: E402
from core.store import Store, StoreError  # noqa: E402

log = get_logger("run")


def one_pass(settings, store, *, limit: int = 200, provider: str | None = None,
             now: datetime | None = None, replies_only: bool = False) -> tuple[int, dict, list]:
    """Run one pass. Returns `(exit_code, stats, notes)`."""
    ho.bind(settings, now)
    mode, note = ho.intake_decision()
    print(note)
    ctx = fu.Context.create(settings, store, now=now, provider=provider, intake=mode)
    code = 0
    with Run("follow-up", settings, store) as run:
        try:
            if not settings.dry_run:
                ho.write_heartbeat()
            quotes = fu.collect_quotes(ctx, limit)
            fu.heal_quote_files(ctx, quotes)
            if mode == "handoff" and fu.process_handoff_files(ctx):
                quotes = fu.refresh(ctx, quotes)
            answered = fu.scan_replies(ctx, quotes)
            if not replies_only:
                fu.sweep(ctx, quotes, answered)
            fu.send_approved(ctx)
            reaped = [] if settings.dry_run else store.reap_stuck_sending()
            if reaped:
                log.warn("reaped stuck sends", count=len(reaped))
        except LLMPendingInteractive as exc:
            print(str(exc))
            parked = len(list((Path(settings.root) / "data" / "pending").glob("*.prompt.md")))
            if parked > 1:
                print(f"  {parked} prompts are parked in data/pending/. Answer them all, then run again.")
            code = 3
        finally:
            run.stats = dict(ctx.stats)
            if settings.dry_run:
                run.stats["dry_run"] = True
    return code, ctx.stats, ctx.notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="run a single pass (default)")
    group.add_argument("--watch", action="store_true", help="keep running on the configured interval")
    parser.add_argument("--dry-run", action="store_true",
                        help="list what would happen; write nothing, call no model")
    parser.add_argument("--replies-only", action="store_true",
                        help="only read replies and send approved chases; draft nothing new")
    parser.add_argument("--limit", type=int, default=None, help="max quotes per pass")
    parser.add_argument("--provider", default=None, help="override llm.provider for this run")
    parser.add_argument("--now", default=None, help="pretend it is this ISO time (testing)")
    parser.add_argument("--poll-seconds", type=int, default=None, help="--watch interval")
    parser.add_argument("--job", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    try:
        settings = load_settings(provider=args.provider, dry_run=args.dry_run)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    now = None
    if args.now:
        from chase_engine import to_dt
        now = to_dt(args.now)
        if now is None:
            print(f"error: --now '{args.now}' is not an ISO date or time", file=sys.stderr)
            return 1
    limit = args.limit or int(settings.agent_get("limit", 200))

    store = Store(settings)
    try:
        if args.watch:
            poll = args.poll_seconds or int(settings.agent_get("poll_seconds", 600))
            while True:
                code, stats, _ = one_pass(settings, store, limit=limit, provider=args.provider,
                                          now=now, replies_only=args.replies_only)
                print(summary_line(stats, settings.mode))
                if code != 0:
                    return code
                time.sleep(poll)
        code, stats, _ = one_pass(settings, store, limit=limit, provider=args.provider,
                                  now=now, replies_only=args.replies_only)
        print(summary_line(stats, settings.mode))
        return code
    except (ConfigError, ho.HandoffError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    except AdapterError as exc:
        print(f"integration error: {exc}", file=sys.stderr)
        print("Run `make doctor` to see what is missing and how to fix it.", file=sys.stderr)
        return 1
    except LLMError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except WriteBlocked as exc:
        print(f"{exc}", file=sys.stderr)
        return 1
    except StoreError as exc:
        print(f"cannot do that: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
