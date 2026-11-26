"""Small helpers shared by the follow-up tests (not a test module).

The autouse fixture in conftest.py gives every test a sandbox repo root and a copy of
the shipped example config, so nothing here touches the hotel's own files.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
for _p in (str(REPO), str(REPO / "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import followup as fu  # noqa: E402
import handoff as ho  # noqa: E402
import quotes as qx  # noqa: E402
from core.config import load_settings  # noqa: E402
from core.store import Store  # noqa: E402

NOW = datetime(2026, 6, 4, 15, 0, tzinfo=timezone.utc)
DAY = lambda d: datetime(2026, 6, d, 15, 0, tzinfo=timezone.utc)  # noqa: E731

DANA = "Q-ENQ-20260602-0007"      # chase 1 due on NOW
MARCUS = "Q-GRP-20260530-0003"    # chase 2 due on NOW, shadow quote
PRIYA = "Q-ENQ-20260601-0004"     # the guest replied
TOM = "Q-EVT-20260528-0002"       # the guest booked
GRACE = "Q-ENQ-20260520-0001"     # expired


def make_handoff(tmp_path: Path, monkeypatch, name: str = "inbox-handoff") -> Path:
    """Copy fixtures/handoff to a temp folder and point the agent at it."""
    dest = tmp_path / name
    shutil.copytree(REPO / "fixtures" / "handoff", dest)
    monkeypatch.setenv("INBOX_HANDOFF_DIR", str(dest))
    return dest


def settings(**kw):
    return load_settings(provider=kw.pop("provider", "mock"), **kw)


def new_store(s) -> Store:
    st = Store(s)
    qx.ensure_schema(st)
    return st


def context(s, st, *, intake: str = "handoff", now: datetime = NOW, provider: str | None = "mock"):
    ho.bind(s, now)
    return fu.Context.create(s, st, now=now, provider=provider, intake=intake)


def pass_once(s, st, *, now: datetime = NOW, provider: str | None = "mock", replies_only=False,
              router: bool = True):
    """One full pass through tools/run.py. Returns (exit_code, stats)."""
    import run as run_tool
    folder = os.environ.get("INBOX_HANDOFF_DIR")
    if router and folder and (Path(folder) / "CONTRACT").exists():   # the router is still running
        (Path(folder) / "router.heartbeat.json").write_text(
            json.dumps({"at": ho.iso(now - timedelta(minutes=1)), "pass_id": "t", "mailboxes": []}))
    code, stats, _ = run_tool.one_pass(s, st, now=now, provider=provider, replies_only=replies_only)
    return code, stats


def quote_file(handoff_dir: Path, quote_id: str) -> dict:
    return json.loads((handoff_dir / "quotes" / f"{quote_id}.json").read_text(encoding="utf-8"))


def write_quote_file(handoff_dir: Path, quote: dict) -> None:
    path = handoff_dir / "quotes" / f"{quote['quote_id']}.json"
    path.write_text(json.dumps({"contract": "inbox-handoff/1", "chases": [], "status": "open",
                                "shadow": False, "language": "en",
                                "mailbox_address": "reservations@example.com", **quote}),
                    encoding="utf-8")


def add_inbound(s, email_id: str, **fields) -> None:
    """Drop one more guest email into the sandbox mailbox the mock adapter reads."""
    body = {"id": email_id, "thread_id": email_id, "message_id": f"<{email_id}@mail.example.com>",
            "to": ["reservations@example.com"], "folder": "INBOX", "from_name": "", **fields}
    folder = Path(s.root) / "fixtures" / "inbound"
    (folder / f"{email_id}.json").write_text(json.dumps(body), encoding="utf-8")


def add_expected(s, task: str, name: str, data: dict) -> None:
    folder = Path(s.root) / "fixtures" / "expected" / task
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


def chase_items(st) -> list:
    return st.list_items(kind="chase", limit=100)


def answer_pending(s) -> int:
    """Play the hotel's Claude: answer every parked prompt from fixtures/expected."""
    pending = Path(s.root) / "data" / "pending"
    done = 0
    for prompt in sorted(pending.glob("*.prompt.md")):
        pid = prompt.name[: -len(".prompt.md")]
        task, _, fixture_id = pid.partition("-")
        source = Path(s.root) / "fixtures" / "expected" / task / f"{fixture_id}.json"
        (pending / f"{pid}.answer.json").write_text(source.read_text(encoding="utf-8"),
                                                    encoding="utf-8")
        done += 1
    return done


def patch_config(name: str, changes: dict) -> None:
    """Merge `changes` (nested) into the isolated copy of config/<name>.yaml for this test."""
    import yaml
    path = Path(os.environ["AGENT_CONFIG_DIR"]) / f"{name}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    def merge(into: dict, new: dict) -> None:
        for key, value in new.items():
            if isinstance(value, dict) and isinstance(into.get(key), dict):
                merge(into[key], value)
            else:
                into[key] = value
    merge(data, changes)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
