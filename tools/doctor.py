#!/usr/bin/env python3
"""tools/doctor.py - is the follow-up agent configured and reachable right now?

    make doctor
    python3 tools/doctor.py

Runs the generic core checks (python, deps, config, .env, hotel identity, mode, llm
provider, every adapter, the store, knowledge) plus the checks that matter here: the
follow-up rules, where quotes come from, every mailbox, the PMS booked check, the
signature, the do-not-contact file and the prompts. Exit 0 when nothing failed, 1 when
a FAIL line needs fixing. Never a traceback.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS = Path(__file__).resolve().parent
for path in (str(REPO_ROOT), str(TOOLS)):
    if path not in sys.path:
        sys.path.insert(0, path)

import followup as fu  # noqa: E402
import handoff as ho  # noqa: E402
import mailreader as mr  # noqa: E402
import quotes as qx  # noqa: E402
from core.config import ConfigError, Settings, load_settings  # noqa: E402
from core.doctor import FAIL, PASS, WARN, Check, print_table, run_checks  # noqa: E402


def check_rules(settings: Settings) -> Check:
    try:
        fu.validate_agent_config(settings)
    except ConfigError as exc:
        return Check("follow-up rules", FAIL, str(exc), "Edit config/agent.yaml.")
    days = settings.agent_get("follow_up.days", [2, 5])
    hour = settings.agent_get("follow_up.send_hour", 10)
    return Check("follow-up rules", PASS,
                 f"chase on day {days[0]} and day {days[1]} at {int(hour):02d}:00 "
                 f"{settings.hotel.timezone}; actions.chase is draft")


def check_intake(settings: Settings) -> Check:
    ho.bind(settings)
    try:
        mode, note = ho.intake_decision()
    except ho.HandoffError as exc:
        return Check("intake", FAIL, str(exc), "Create the folder with the router, or set "
                     "intake.mode: imap in config/agent.yaml.")
    except ConfigError as exc:
        return Check("intake", FAIL, str(exc), "Edit config/agent.yaml.")
    return Check("intake", PASS, note)


def check_quote_source(settings: Settings) -> Check:
    ho.bind(settings)
    try:
        mode = ho.intake_decision()[0]
    except Exception:  # noqa: BLE001 - reported by check_intake
        return Check("quotes", WARN, "intake not resolved", "Fix the intake line above first.")
    if mode == "handoff":
        found = ho.read_quotes(None)
        open_n = sum(1 for q in found if q.get("status") == "open")
        return Check("quotes", PASS, f"{len(found)} quote file(s) in {ho.handoff_dir()}, {open_n} open")
    path = REPO_ROOT / "data" / "imports" / "open_quotes.csv"
    rows, problems = qx.read_csv_quotes(path)
    if not path.exists():
        return Check("quotes", WARN, f"{path.relative_to(REPO_ROOT)} not found",
                     "Standalone mode reads that file. See workflows/20-quotes-csv.md, or "
                     "run `cp fixtures/imports/open_quotes.csv data/imports/open_quotes.csv` to try it.")
    if problems:
        return Check("quotes", WARN, f"{len(rows)} readable, {len(problems)} problem(s): {problems[0]}",
                     "Each row needs quote_id, guest_email and a sent_at like 2026-06-02T14:10:00Z.")
    return Check("quotes", PASS, f"{len(rows)} quote(s) in data/imports/open_quotes.csv")


def check_mailboxes(settings: Settings) -> list[Check]:
    if not settings.agent_get("follow_up.scan_replies", True):
        return [Check("reply scan", WARN, "follow_up.scan_replies is false",
                      "Without it the agent cannot see a guest answer by mail.")]
    out = []
    for reader in mr.build_mailboxes(settings):
        health = reader.adapter.ping()
        out.append(Check(f"mailbox {reader.name}", PASS if health.ok else FAIL,
                         f"{reader.address or 'no address'}: {health.detail}", health.fix_hint))
    return out


def check_booked_lookup(settings: Settings) -> Check:
    """The same call the run loop makes for the booked check."""
    try:
        from core.adapters import get_pms
        from datetime import date
        today = date.today().isoformat()
        get_pms(settings).list_reservations(today, today)
    except Exception as exc:  # noqa: BLE001 - shown as one readable row
        return Check("booked check", FAIL, str(exc).splitlines()[0][:140],
                     "Connect the PMS (docs/integrations.md). Without it the agent could chase a guest who already booked.")
    return Check("booked check", PASS, f"PMS reservation lookup works ({settings.systems.pms.adapter})")


def check_signature(settings: Settings) -> Check:
    path = REPO_ROOT / "knowledge" / "signature.md"
    if not path.exists():
        return Check("signature", WARN, "knowledge/signature.md is missing",
                     "cp knowledge/signature.example.md knowledge/signature.md and edit it. "
                     "It is added to every follow-up and holds the AI disclosure line.")
    return Check("signature", PASS, "knowledge/signature.md present")


def check_do_not_contact(settings: Settings) -> Check:
    rel = str(settings.agent_get("do_not_contact_file", "knowledge/do-not-contact.csv"))
    path = REPO_ROOT / rel
    if not path.exists():
        return Check("do not contact", WARN, f"{rel} is missing",
                     "cp knowledge/do-not-contact.example.csv knowledge/do-not-contact.csv "
                     "and list the guests you must never write to.")
    return Check("do not contact", PASS, f"{len(qx.load_do_not_contact(settings))} entr(ies) in {rel}")


def check_prompts(settings: Settings) -> Check:
    wanted = ("prompts/chase.md", "prompts/gate.md", "prompts/schemas/chase.json",
              "prompts/schemas/gate.json")
    missing = [p for p in wanted if not (REPO_ROOT / p).is_file()]
    if missing:
        return Check("prompts", FAIL, f"missing {', '.join(missing)}", "Restore them from git.")
    return Check("prompts", PASS, "chase.md + gate.md and their schemas present")


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        checks = run_checks(None) + [Check("config", FAIL, str(exc), "Fix config/hotel.yaml or config/agent.yaml.")]
        return print_table(checks, title="Inbox Follow-up AI - doctor")
    extra = [check_rules, check_intake, check_quote_source, check_mailboxes, check_booked_lookup,
             check_signature, check_do_not_contact, check_prompts]
    return print_table(run_checks(settings, extra=extra), title="Inbox Follow-up AI - doctor")


if __name__ == "__main__":
    raise SystemExit(main())
