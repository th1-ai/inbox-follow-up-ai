"""Intake modes, standalone CSV mode, several mailboxes, and the small tools around the loop."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import doctor as doctor_tool
import handoff as ho
import mailreader as mr
import quotes as qx
import report as report_tool
import review as review_tool
import run as run_tool
from core.store import Store
from helpers import (DANA, NOW, PRIYA, REPO, add_inbound, chase_items, make_handoff, new_store,
                     pass_once, patch_config, settings)

PRIYA_EMAIL = {
    "message_id_header": "<reply-priya@mail.example.com>", "in_reply_to": "<q4@mail.example.com>",
    "references": "<q4@mail.example.com>", "from_email": "priya.nair@example.com",
    "from_name": "Priya Nair", "to": ["reservations@example.com"], "cc": [],
    "subject": "Re: Your quote for 8-11 July [Q-ENQ-20260601-0004]",
    "received_at": "2026-06-03T16:20:00Z", "language": "en", "auto_submitted": False,
    "body_text": "Hello,\n\nThank you, the suite looks lovely. Could you add a crib to the room? "
                 "We would like to go ahead if that is possible.\n\nPriya", "attachments": []}


def queue_file(folder: Path, dk: str) -> Path:
    path = folder / "queue" / "follow_up" / f"ho_{dk}_1.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "contract": "inbox-handoff/1", "handoff_id": f"ho_{dk}_1", "dedup_key": dk, "hop": 1,
        "status": "queued", "created_at": "2026-06-04T14:50:00Z", "updated_at": "2026-06-04T14:50:00Z",
        "expires_at": "2026-06-04T18:50:00Z", "attempts": 0,
        "mailbox": {"name": "reservations", "address": "reservations@example.com"},
        "email": PRIYA_EMAIL, "route": {"agent": "follow_up", "intent": "quote_reply", "confidence": 0.9,
                                       "needs_person": False, "reasons": [], "decided_by": "rule",
                                       "rule": "quote thread", "secondary_intents": [], "facts": {},
                                       "reservation_ref": "", "quote_id": PRIYA, "tried_agents": []},
        "history": [], "result": None}))
    return path


def test_handoff_mode_and_imap_mode_produce_the_same_item(tmp_path, monkeypatch):
    # run A - standalone: the quote is a CSV row, the email is read from the mailbox
    monkeypatch.setenv("INBOX_HANDOFF_DIR", str(tmp_path / "no-folder"))
    s = settings()
    imports = Path(s.root) / "data" / "imports"
    imports.mkdir(parents=True, exist_ok=True)
    (imports / "open_quotes.csv").write_text(
        "quote_id,guest_email,guest_name,language,mailbox_address,sent_message_id,subject,sent_at,"
        "valid_until,check_in,check_out,total,currency,summary\n"
        f"{PRIYA},priya.nair@example.com,Priya Nair,en,reservations@example.com,<q4@mail.example.com>,"
        f"Your quote for 8-11 July [{PRIYA}],2026-06-01T15:00:00Z,2026-06-08T15:00:00Z,2026-07-08,"
        "2026-07-11,1890.00,USD,1 suite\n")
    imap_store = Store(s, path=tmp_path / "imap.db")
    qx.ensure_schema(imap_store)
    code, _ = pass_once(s, imap_store)
    assert code == 0
    assert ho.resolve_intake(s) == "imap"

    # run B - fed by the router: the quote is a file, the email is a handoff file
    folder = make_handoff(tmp_path, monkeypatch)
    dk = ho.dedup_key({"message_id_header": PRIYA_EMAIL["message_id_header"]}, "reservations@example.com")
    queue_file(folder, dk)
    ho.bind(s, NOW)
    handoff_store = Store(s, path=tmp_path / "handoff.db")
    qx.ensure_schema(handoff_store)
    code, _ = pass_once(s, handoff_store)
    assert code == 0 and ho.resolve_intake(s) == "handoff"

    a = imap_store.get_by_external("email", dk)
    b = handoff_store.get_by_external("email", dk)
    assert a is not None and b is not None                       # the same dedup_key in both modes
    assert (a.kind, a.intent, a.review_status) == (b.kind, b.intent, b.review_status)
    assert a.payload["quote_ids"] == b.payload["quote_ids"] == [PRIYA]
    assert qx.get_quote(imap_store, PRIYA).status == qx.get_quote(handoff_store, PRIYA).status == "replied"
    # the handoff file went to done/, and the mailbox scan did not file the same email twice
    assert list((folder / "done" / "follow_up").glob("*/ho_*_1.json"))
    assert handoff_store.db.execute("SELECT COUNT(*) AS n FROM items WHERE kind='reply'").fetchone()["n"] == 1
    assert json.loads((folder / "claims" / f"{dk}.json").read_text())["owner"] == "inbox-follow-up-ai"
    # the mailbox key and the file key agree
    inbound = mr.collect_inbound(mr.build_mailboxes(s), [qx.get_quote(handoff_store, PRIYA)])
    assert dk in {i.dedup_key for i in inbound}


def test_a_handoff_email_for_no_open_quote_goes_back_to_the_router(tmp_path, monkeypatch):
    folder = make_handoff(tmp_path, monkeypatch)
    stranger = {**PRIYA_EMAIL, "message_id_header": "<stranger@mail.example.com>",
                "from_email": "stranger@example.com", "in_reply_to": "", "references": "",
                "subject": "Parking?"}
    path = queue_file(folder, "feedfacefeedface")
    data = json.loads(path.read_text())
    data["email"] = stranger
    path.write_text(json.dumps(data))
    s = settings()
    pass_once(s, new_store(s))
    returned = json.loads((folder / "returned" / "ho_feedfacefeedface_1.json").read_text())
    assert returned["status"] == "returned" and "no open quote" in returned["result"]["summary"]
    assert returned["route"]["tried_agents"] == ["follow_up"]


def test_standalone_csv_mode_needs_no_router_and_no_shared_folder(tmp_path, monkeypatch):
    absent = tmp_path / "no-folder"
    monkeypatch.setenv("INBOX_HANDOFF_DIR", str(absent))
    s = settings()
    imports = Path(s.root) / "data" / "imports"
    imports.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO / "fixtures" / "imports" / "open_quotes.csv", imports / "open_quotes.csv")
    st = new_store(s)
    code, stats = pass_once(s, st)
    assert code == 0 and stats["processed"] == 3 and stats["drafted"] == 3
    assert {q.quote_id: qx.quote_source(st, q.quote_id) for q in qx.list_quotes(st)} == {
        "Q-ENQ-20260602-0011": "csv", "Q-GRP-20260601-0006": "csv", "Q-EVT-20260529-0003": "csv"}
    by_quote = {i.payload["quote_id"]: i for i in chase_items(st)}
    assert by_quote["Q-ENQ-20260602-0011"].payload["n"] == 1
    assert by_quote["Q-GRP-20260601-0006"].draft["language"] == "es"          # Spanish is a hotel language
    assert by_quote["Q-EVT-20260529-0003"].review_status == "needs_human"      # French is not
    assert not absent.exists()                                                  # nothing was created


def test_a_bad_csv_row_is_reported_and_the_rest_still_run(tmp_path, monkeypatch):
    monkeypatch.setenv("INBOX_HANDOFF_DIR", str(tmp_path / "no-folder"))
    s = settings()
    imports = Path(s.root) / "data" / "imports"
    imports.mkdir(parents=True, exist_ok=True)
    good = (REPO / "fixtures" / "imports" / "open_quotes.csv").read_text().splitlines()
    (imports / "open_quotes.csv").write_text("\n".join(good[:2] + ["Q-ENQ-20260602-0099,,No Email,en,,,,not-a-date,,,,,,"]))
    rows, problems = qx.read_csv_quotes(imports / "open_quotes.csv")
    assert len(rows) == 1 and "line 3" in problems[0]
    st = new_store(s)
    assert pass_once(s, st)[0] == 0
    assert len(qx.list_quotes(st)) == 1


def test_the_sent_folder_can_supply_quotes_when_switched_on(tmp_path, monkeypatch):
    monkeypatch.setenv("INBOX_HANDOFF_DIR", str(tmp_path / "no-folder"))
    patch_config("agent", {"follow_up": {"scan_sent_folder": True}})
    s = settings()
    add_inbound(s, "sent-1", **{"from": "reservations@example.com", "to": ["lou.park@example.com"],
                "subject": "Your quote [Q-ENQ-20260602-0050]", "body": "Quote attached.",
                "received_at": "2026-06-02T14:00:00Z", "folder": "Sent"})
    st = new_store(s)
    pass_once(s, st)
    q = qx.get_quote(st, "Q-ENQ-20260602-0050")
    assert q is not None and q.guest_email == "lou.park@example.com"
    assert qx.quote_source(st, q.quote_id) == "sent-folder"


def test_several_mailboxes_each_read_their_own_credentials(tmp_path, monkeypatch):
    patch_config("hotel", {"systems": {"email": {"adapter": "imap"}}})
    patch_config("agent", {"mailboxes": [
        {"name": "reservations", "address": "reservations@example.com", "env_prefix": ""},
        {"name": "sales", "address": "sales@example.com", "env_prefix": "SALES_"}]})
    for var in ("SALES_EMAIL_PASSWORD", "EMAIL_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    s = settings()
    readers = mr.build_mailboxes(s)
    assert [(r.name, r.adapter.env_prefix) for r in readers] == [("reservations", ""), ("sales", "SALES_")]
    health = readers[1].adapter.ping()
    assert health.ok is False and "SALES_" in (health.detail + health.fix_hint)
    assert "sales@example.com" in mr.own_addresses(s, readers)


def test_review_commands_work_end_to_end_in_shadow_mode(tmp_path, monkeypatch, capsys):
    make_handoff(tmp_path, monkeypatch)
    s = settings()
    st = new_store(s)
    pass_once(s, st)
    st.close()
    chases = [i for i in chase_items(Store(s)) if i.payload["quote_id"] == DANA]
    item_id = chases[0].id
    assert review_tool.main(["list"]) == 0
    assert "chase 1 for Q-ENQ-20260602-0007" in capsys.readouterr().out
    assert review_tool.main(["show", item_id]) == 0
    body = tmp_path / "mine.txt"
    body.write_text("Hi Dana, a short personal note from the team.")
    assert review_tool.main(["edit", item_id, "--body-file", str(body), "--note", "warmer"]) == 0
    assert review_tool.main(["send"]) == 0
    assert "mode is shadow: nothing is sent" in capsys.readouterr().out
    assert review_tool.main(["quotes", "--status", "open"]) == 0
    assert review_tool.main(["stale"]) == 0
    reply = Store(s).list_items(kind="reply")[0]
    assert review_tool.main(["approve", reply.id]) == 1
    assert "no draft to approve" in capsys.readouterr().err


def test_run_main_dry_run_and_exit_codes(tmp_path, monkeypatch, capsys):
    make_handoff(tmp_path, monkeypatch)
    assert run_tool.main(["--once", "--dry-run", "--provider", "mock", "--now", "2026-06-04T15:00:00Z"]) == 0
    out = capsys.readouterr().out
    assert "would draft chase 1" in out and "0 drafted" in out
    assert run_tool.main(["--once", "--now", "not-a-date"]) == 1
    monkeypatch.setenv("INBOX_HANDOFF_DIR", str(tmp_path / "gone"))
    patch_config("agent", {"intake": {"mode": "handoff"}})
    assert run_tool.main(["--once", "--provider", "mock"]) == 1
    assert "handoff folder ../inbox-handoff not found" in capsys.readouterr().err


def test_report_counts_quotes_chases_and_answers(tmp_path, monkeypatch, capsys):
    make_handoff(tmp_path, monkeypatch)
    s = settings()
    st = new_store(s)
    pass_once(s, st)
    rep = report_tool.build_report(st)
    assert rep["quotes"]["replied"] == 1 and rep["quotes"]["booked"] == 1 and rep["quotes"]["expired"] == 1
    assert rep["chases"]["chased_twice"] == 2 and rep["after_chase"]["after_chase_1"] == 1
    assert rep["days_to_reply"]["n"] == 1
    report_tool.print_report(rep)
    assert "Quotes tracked: 5" in capsys.readouterr().out


def test_doctor_prints_a_table_not_a_traceback(tmp_path, monkeypatch, capsys):
    make_handoff(tmp_path, monkeypatch)
    code = doctor_tool.main()
    out = capsys.readouterr().out
    assert code == 1 and "hotel identity" in out and "Traceback" not in out   # the sample name is a FAIL
    assert "follow-up rules" in out and "intake" in out and "booked check" in out
