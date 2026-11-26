#!/usr/bin/env python3
"""tools/demo.py - the whole loop on the bundled fixtures, zero credentials.

    make demo
    python3 tools/demo.py

Forces `llm.provider=mock`, `mode=shadow` and `mock` adapters whatever config/hotel.yaml
says, and freezes the clock at `follow_up.demo_now` so the same 5 quotes give the same
answer every time. It copies fixtures/handoff/ to data/demo/handoff/ and works on the
copy, so the fixtures never change. It runs against its own database (data/demo/demo.db).

Prints one line every check reads for the pass/fail signal:

    DEMO OK - 4 items processed, 2 drafted, 0 sent (shadow)
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS = Path(__file__).resolve().parent
for path in (str(REPO_ROOT), str(TOOLS)):
    if path not in sys.path:
        sys.path.insert(0, path)

from core.config import ConfigError, load_settings, sub_data_dir  # noqa: E402
from core.log import summary_line  # noqa: E402
from core.store import Store  # noqa: E402


def main() -> int:
    try:
        settings = load_settings(demo=True)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1

    demo_dir = sub_data_dir("demo")
    demo_db = demo_dir / "demo.db"
    if demo_db.exists():
        demo_db.unlink()  # every `make demo` is a clean, repeatable run
    folder = demo_dir / "handoff"
    if folder.exists():
        shutil.rmtree(folder)
    shutil.copytree(REPO_ROOT / "fixtures" / "handoff", folder)
    os.environ["INBOX_HANDOFF_DIR"] = str(folder)

    import chase_engine as ce
    import handoff as ho
    import quotes as qx
    from run import one_pass

    now = ce.to_dt(str(settings.agent_get("follow_up.demo_now", "")))
    store = Store(settings, path=demo_db)
    print("Inbox Follow-up AI demo - 5 sample quotes from The Marlow House, "
          f"clock frozen at {now:%Y-%m-%d %H:%M} UTC\n")
    try:
        code, stats, notes = one_pass(settings, store, now=now, provider="mock")
        if code != 0:
            return code
        print()
        for q in qx.list_quotes(store):
            rows = qx.chase_rows(store, q.quote_id)
            sent = ", ".join(f"chase {n}" for n in sorted(rows)) or "none yet"
            why = qx.stop_reason_of(store, q.quote_id)
            line = f"  {q.quote_id}  {q.status:<8} {q.guest_name:<16} chases: {sent}"
            print(line + (f"   <- {why}" if why and q.status != "open" else ""))
        print()
        for item in store.list_items(kind="chase"):
            draft = item.draft or {}
            print(f"  queued for your team ({item.review_status}): {draft.get('subject', '')}")
            print("    " + (draft.get("body", "").splitlines() or [""])[0][:90])
        print("\nNothing was sent: mode is shadow, and the demo never calls send().")
        print("Next: `make review` to see the drafts, or read workflows/10-sweep.md.\n")
        print(f"DEMO OK — {summary_line(stats, settings.mode)}")
        return 0
    except (ConfigError, ho.HandoffError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
