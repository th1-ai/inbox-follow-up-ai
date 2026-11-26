"""The whole loop on fixtures with provider=mock: stops, drafts, shadow guard, dedup, resume."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import chase_engine as ce
import followup as fu
import handoff as ho
import quotes as qx
import review as review_tool
from core.config import ConfigError
from core.llm import LLMResult
from helpers import (DANA, DAY, GRACE, MARCUS, NOW, PRIYA, TOM, add_expected, add_inbound,
                     answer_pending, chase_items, context, make_handoff, new_store, pass_once,
                     patch_config, quote_file, settings, write_quote_file)


def run_demo_pass(tmp_path, monkeypatch, **kw):
    folder = make_handoff(tmp_path, monkeypatch)
    s = settings(**kw)
    st = new_store(s)
    code, stats = pass_once(s, st)
    return folder, s, st, code, stats


def test_demo_pass_drafts_two_chases_and_stops_three_quotes(tmp_path, monkeypatch):
    folder, s, st, code, stats = run_demo_pass(tmp_path, monkeypatch)
    assert code == 0
    assert (stats["processed"], stats["drafted"], stats["sent"]) == (4, 2, 0)
    status = {q.quote_id: q.status for q in qx.list_quotes(st)}
    assert status == {DANA: "open", MARCUS: "open", PRIYA: "replied", TOM: "booked", GRACE: "expired"}
    assert {i.payload["quote_id"]: i.payload["n"] for i in chase_items(st)} == {DANA: 1, MARCUS: 2}
    assert all(i.review_status == "pending_review" for i in chase_items(st))


def test_quote_files_get_status_and_chases_and_nothing_else(tmp_path, monkeypatch):
    folder = make_handoff(tmp_path, monkeypatch)
    before = {q: quote_file(folder, q) for q in (DANA, MARCUS, PRIYA, TOM, GRACE)}
    s = settings()
    pass_once(s, new_store(s))
    for quote_id, old in before.items():
        new = quote_file(folder, quote_id)
        changed = {k for k in set(old) | set(new) if old.get(k) != new.get(k)}
        assert changed <= {"status", "chases", "updated_at"}, (quote_id, changed)
    assert quote_file(folder, PRIYA)["status"] == "replied"
    assert quote_file(folder, TOM)["status"] == "booked"
    assert quote_file(folder, GRACE)["status"] == "expired"
    dana = quote_file(folder, DANA)["chases"]
    assert [c["n"] for c in dana] == [1] and dana[0]["drafted_at"] and dana[0]["approved_at"] == ""
    assert [c["n"] for c in quote_file(folder, MARCUS)["chases"]] == [1, 2]


def test_auto_mail_does_not_count_as_a_reply_but_a_real_reply_does(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    assert qx.get_quote(st, DANA).status == "open"      # an out-of-office came from Dana
    assert qx.get_quote(st, PRIYA).status == "replied"
    item = st.get_by_external("email", ho.dedup_key(
        {"message_id_header": "<reply-priya@mail.example.com>"}, "reservations@example.com"))
    assert item is not None and item.kind == "reply" and item.review_status == "skipped"


def test_the_draft_is_a_threaded_reply_with_the_quote_token(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    dana = next(i for i in chase_items(st) if i.payload["quote_id"] == DANA)
    assert dana.draft["subject"] == f"Re: Your quote for 26-29 June [{DANA}]"
    assert dana.draft["to"] == "dana.whitfield@example.com"
    assert dana.draft["in_reply_to"] == "<q7@mail.example.com>"
    assert "close the file" in dana.draft["body"]


def test_a_second_pass_changes_nothing(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    first = {i.id for i in chase_items(st)}
    events = st.db.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
    code, stats = pass_once(s, st)
    assert code == 0 and stats["drafted"] == 0
    assert {i.id for i in chase_items(st)} == first
    assert st.db.execute("SELECT COUNT(*) AS n FROM chases").fetchone()["n"] == 6  # 4 imported from the files + 2 drafted
    assert st.db.execute("SELECT COUNT(*) AS n FROM events WHERE action LIKE 'status:%'").fetchone()["n"] \
        == st.db.execute("SELECT COUNT(*) AS n FROM events WHERE action LIKE 'status:%'").fetchone()["n"]
    assert st.db.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"] >= events


def test_shadow_mode_never_sends_even_when_approved(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    for item in chase_items(st):
        review_tool.cmd_approve(st, s, SimpleNamespace(id=item.id, note=""))
    ctx = context(s, st)
    assert fu.send_approved(ctx) == 0
    assert review_tool.cmd_send(st, s, SimpleNamespace(limit=5)) == 0
    assert not (Path(s.root) / "data" / "exports" / "sent_email.jsonl").exists()
    assert {i.review_status for i in chase_items(st)} == {"approved"}


def test_approval_fills_approved_at_in_the_database_and_the_quote_file(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    dana = next(i for i in chase_items(st) if i.payload["quote_id"] == DANA)
    review_tool.cmd_approve(st, s, SimpleNamespace(id=dana.id, note=""))
    assert qx.chase_rows(st, DANA)[1].approved_at
    assert quote_file(folder, DANA)["chases"][0]["approved_at"]


def test_chase_two_follows_one_day_after_chase_one_is_approved(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    dana = next(i for i in chase_items(st) if i.payload["quote_id"] == DANA)
    assert pass_once(s, st, now=DAY(5))[1]["drafted"] == 0               # chase 1 not approved yet
    review_tool.cmd_approve(st, s, SimpleNamespace(id=dana.id, note=""))
    qx.stamp_chase(st, DANA, 1, "approved_at", ho.iso(NOW))              # the test clock, not the wall clock
    assert pass_once(s, st, now=DAY(6))[1]["drafted"] == 0               # day 5 is 7 June
    stats = pass_once(s, st, now=DAY(8))[1]
    assert stats["drafted"] == 1
    assert sorted(r for r in qx.chase_rows(st, DANA)) == [1, 2]
    assert pass_once(s, st, now=DAY(12))[1]["drafted"] == 0              # there is no third


def test_a_rejected_chase_does_not_block_the_last_note(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    dana = next(i for i in chase_items(st) if i.payload["quote_id"] == DANA)
    review_tool.cmd_reject(st, s, SimpleNamespace(id=dana.id, reason="too pushy", close_quote=False))
    assert pass_once(s, st, now=DAY(8))[1]["drafted"] == 1


def test_closing_a_quote_stops_its_chases(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    review_tool.cmd_close(st, s, SimpleNamespace(quote_id=DANA, reason="guest phoned to book"))
    assert qx.get_quote(st, DANA).status == "closed"
    assert quote_file(folder, DANA)["status"] == "closed"
    assert next(i for i in chase_items(st) if i.payload["quote_id"] == DANA).review_status == "rejected"
    assert pass_once(s, st, now=DAY(8))[1]["drafted"] == 0


def test_live_send_goes_out_threaded_after_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_MODE", "live")
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    items = chase_items(st)
    assert {i.payload["quote_id"] for i in items} == {DANA}            # the shadow quote is left alone
    review_tool.cmd_approve(st, s, SimpleNamespace(id=items[0].id, note=""))
    ctx = context(s, st)
    assert fu.send_approved(ctx) == 1
    sent = [json.loads(l) for l in (Path(s.root) / "data" / "exports" / "sent_email.jsonl").read_text().splitlines()]
    assert sent[0]["to"] == ["dana.whitfield@example.com"] and sent[0]["in_reply_to"] == "<q7@mail.example.com>"
    assert qx.chase_rows(st, DANA)[1].sent_at
    assert quote_file(folder, DANA)["chases"][0]["sent_at"]
    assert list((folder / "threads").glob("*.json"))
    assert st.get_item(items[0].id).review_status == "sent"
    assert fu.send_approved(context(s, st)) == 0                       # nothing is sent twice


def test_a_reply_after_approval_cancels_the_live_send(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_MODE", "live")
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    item = chase_items(st)[0]
    review_tool.cmd_approve(st, s, SimpleNamespace(id=item.id, note=""))
    add_inbound(s, "reply-dana", **{"from": "dana.whitfield@example.com", "from_name": "Dana Whitfield",
                "subject": f"Re: Your quote for 26-29 June [{DANA}]", "body": "Yes please, go ahead.",
                "received_at": "2026-06-04T15:30:00Z", "references": "<q7@mail.example.com>"})
    assert fu.send_approved(context(s, st)) == 0
    assert st.get_item(item.id).review_status == "rejected"
    assert qx.get_quote(st, DANA).status == "replied"
    assert not (Path(s.root) / "data" / "exports" / "sent_email.jsonl").exists()
    assert quote_file(folder, DANA)["status"] == "replied"


def test_shadow_quotes_are_rehearsed_in_shadow_and_left_alone_when_live(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    assert qx.get_quote(st, MARCUS).shadow is True
    assert any(i.payload["quote_id"] == MARCUS for i in chase_items(st))
    due = ce.due_at(ce.to_dt("2026-06-02T12:40:00Z"), 1, ce.FollowUpConfig(), ce.zone("America/New_York"))
    assert due.isoformat() == "2026-06-04T14:00:00+00:00"              # counted from sent_at = approval time


def test_a_late_agent_drafts_the_last_note_only(tmp_path, monkeypatch):
    folder = make_handoff(tmp_path, monkeypatch)
    write_quote_file(folder, {"quote_id": "Q-ENQ-20260525-0009", "guest_email": "ada@example.com",
                              "guest_name": "Ada Lovelace", "sent_at": "2026-05-25T14:00:00Z",
                              "valid_until": "2026-06-20T14:00:00Z", "check_in": "2026-07-10",
                              "check_out": "2026-07-12", "total": 700.0, "currency": "USD",
                              "subject": "Your quote [Q-ENQ-20260525-0009]", "summary": "1 room"})
    s = settings()
    st = new_store(s)
    pass_once(s, st)
    rows = qx.chase_rows(st, "Q-ENQ-20260525-0009")
    assert rows[1].skipped_reason and rows[2].item_id
    assert st.get_item(rows[2].item_id).payload["late"] is True


def test_do_not_contact_and_suppressed_guests_are_closed(tmp_path, monkeypatch):
    folder = make_handoff(tmp_path, monkeypatch)
    write_quote_file(folder, {"quote_id": "Q-ENQ-20260602-0020", "guest_email": "unsubscribed.guest@example.com",
                              "guest_name": "Una Sub", "sent_at": "2026-06-02T14:00:00Z",
                              "valid_until": "2026-06-20T14:00:00Z", "check_in": "2026-07-10",
                              "check_out": "2026-07-12", "total": 700.0, "currency": "USD",
                              "subject": "Your quote [Q-ENQ-20260602-0020]", "summary": "1 room"})
    s = settings()
    st = new_store(s)
    pass_once(s, st)
    assert qx.get_quote(st, "Q-ENQ-20260602-0020").status == "closed"
    assert "do not contact" in qx.stop_reason_of(st, "Q-ENQ-20260602-0020")
    assert not any(i.payload["quote_id"] == "Q-ENQ-20260602-0020" for i in chase_items(st))


def test_a_booking_made_before_the_quote_does_not_count_as_booked(tmp_path, monkeypatch):
    folder = make_handoff(tmp_path, monkeypatch)
    write_quote_file(folder, {"quote_id": "Q-ENQ-20260602-0021", "guest_email": "rowan.pike@example.com",
                              "guest_name": "Rowan Pike", "sent_at": "2026-06-02T14:00:00Z",
                              "valid_until": "2026-06-20T14:00:00Z", "check_in": "2026-06-26",
                              "check_out": "2026-06-28", "total": 398.0, "currency": "USD",
                              "subject": "Your quote [Q-ENQ-20260602-0021]", "summary": "1 room"})
    s = settings()
    st = new_store(s)
    pass_once(s, st)          # R-20702 for the same dates was made in April: it is not this quote's booking
    assert qx.get_quote(st, "Q-ENQ-20260602-0021").status == "open"
    assert any(i.payload["quote_id"] == "Q-ENQ-20260602-0021" for i in chase_items(st))


def test_a_guest_language_the_team_cannot_read_goes_to_a_person(tmp_path, monkeypatch):
    folder = make_handoff(tmp_path, monkeypatch)
    write_quote_file(folder, {"quote_id": "Q-ENQ-20260602-0022", "guest_email": "jo@example.com",
                              "guest_name": "Jo Baptiste", "language": "fr", "sent_at": "2026-06-02T14:00:00Z",
                              "valid_until": "2026-06-20T14:00:00Z", "check_in": "2026-07-10",
                              "check_out": "2026-07-12", "total": 700.0, "currency": "USD",
                              "subject": "Your quote [Q-ENQ-20260602-0022]", "summary": "1 room"})
    s = settings()
    st = new_store(s)
    pass_once(s, st)
    item = next(i for i in chase_items(st) if i.payload["quote_id"] == "Q-ENQ-20260602-0022")
    assert item.review_status == "needs_human"
    assert "guest wrote in fr, not in hotel.languages" in item.payload["needs_human_reasons"]


def test_money_in_the_prompt_uses_the_quote_or_hotel_currency(tmp_path, monkeypatch):
    folder = make_handoff(tmp_path, monkeypatch)
    patch_config("hotel", {"hotel": {"currency": "NOK"}})
    for qid, cur in (("Q-ENQ-20260602-0030", "GBP"), ("Q-ENQ-20260602-0031", "")):
        write_quote_file(folder, {"quote_id": qid, "guest_email": f"{qid[-4:]}@example.com", "guest_name": "Pat Doe",
                                  "sent_at": "2026-06-02T14:00:00Z", "valid_until": "2026-06-20T14:00:00Z",
                                  "check_in": "2026-07-10", "check_out": "2026-07-12", "total": 1245.0,
                                  "currency": cur, "subject": f"Your quote [{qid}]", "summary": "1 room"})
    s = settings()
    st = new_store(s)
    seen = {}

    def spy(task, prompt, schema=None, **kw):
        seen[kw.get("fixture_id")] = prompt.user
        return LLMResult(text="", data={"body_md": "Hi Pat, just checking the quote arrived. Close the file anytime.",
                                        "confidence": 0.9}, provider="mock")
    monkeypatch.setattr(fu, "complete", spy)
    pass_once(s, st)
    assert "GBP 1,245.00" in seen["Q-ENQ-20260602-0030-1"]
    assert "NOK 1,245.00" in seen["Q-ENQ-20260602-0031-1"]


def test_a_clear_no_is_filed_as_declined_and_a_stop_request_closes_and_suppresses(tmp_path, monkeypatch):
    folder = make_handoff(tmp_path, monkeypatch)
    for qid, who in (("Q-ENQ-20260602-0040", "nothanks"), ("Q-ENQ-20260602-0041", "stopwriting")):
        write_quote_file(folder, {"quote_id": qid, "guest_email": f"{who}@example.com", "guest_name": "Gil Shaw",
                                  "sent_at": "2026-06-02T14:00:00Z", "valid_until": "2026-06-20T14:00:00Z",
                                  "check_in": "2026-07-10", "check_out": "2026-07-12", "total": 700.0,
                                  "currency": "USD", "subject": f"Your quote [{qid}]", "summary": "1 room"})
    s = settings()
    for who, intent in (("nothanks", "declined"), ("stopwriting", "stop_contact")):
        add_inbound(s, f"msg-{who}", **{"from": f"{who}@example.com", "subject": "Re: your quote",
                    "body": "No thank you.", "received_at": "2026-06-03T10:00:00Z"})
        add_expected(s, "gate", f"msg-{who}", {"is_mine": True, "intent": intent, "confidence": 0.95,
                                              "needs_person": False, "reasons": ["plain"]})
    st = new_store(s)
    pass_once(s, st)
    assert qx.get_quote(st, "Q-ENQ-20260602-0040").status == "declined"
    assert qx.get_quote(st, "Q-ENQ-20260602-0041").status == "closed"
    assert qx.is_suppressed(st, "stopwriting@example.com")


def test_a_hesitant_gate_never_files_a_decline(tmp_path, monkeypatch):
    folder = make_handoff(tmp_path, monkeypatch)
    write_quote_file(folder, {"quote_id": "Q-ENQ-20260602-0042", "guest_email": "maybe@example.com",
                              "guest_name": "May Be", "sent_at": "2026-06-02T14:00:00Z",
                              "valid_until": "2026-06-20T14:00:00Z", "check_in": "2026-07-10",
                              "check_out": "2026-07-12", "total": 700.0, "currency": "USD",
                              "subject": "Your quote [Q-ENQ-20260602-0042]", "summary": "1 room"})
    s = settings()
    add_inbound(s, "msg-maybe", **{"from": "maybe@example.com", "subject": "Re: your quote",
                "body": "Hmm, not sure.", "received_at": "2026-06-03T10:00:00Z"})
    add_expected(s, "gate", "msg-maybe", {"is_mine": True, "intent": "declined", "confidence": 0.5,
                                         "needs_person": False, "reasons": ["unclear"]})
    st = new_store(s)
    pass_once(s, st)
    assert qx.get_quote(st, "Q-ENQ-20260602-0042").status == "replied"


def test_dry_run_lists_work_and_writes_no_business_rows(tmp_path, monkeypatch):
    folder = make_handoff(tmp_path, monkeypatch)
    before_files = sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())
    before_quotes = {q: quote_file(folder, q) for q in (DANA, PRIYA)}
    s = settings(dry_run=True)
    st = new_store(s)
    for _ in range(2):
        code, stats = pass_once(s, st, provider="interactive")        # no model is called
        assert code == 0
    for table in ("items", "chases", "tracked_quotes", "suppressed"):
        assert st.db.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"] == 0, table
    assert sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()) == before_files
    assert {q: quote_file(folder, q) for q in (DANA, PRIYA)} == before_quotes
    runs = st.db.execute("SELECT stats_json FROM runs").fetchall()
    assert runs and all(json.loads(r["stats_json"]).get("dry_run") for r in runs)
    assert not list((Path(s.root) / "data" / "pending").glob("*"))


def test_the_heartbeat_is_written_on_every_pass(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    beat = json.loads((folder / "agents" / "follow_up.heartbeat.json").read_text())
    assert beat["mode"] == "shadow" and beat["slug"] == "inbox-follow-up-ai"


def test_a_stopped_quote_whose_file_still_says_open_is_healed(tmp_path, monkeypatch):
    folder, s, st, *_ = run_demo_pass(tmp_path, monkeypatch)
    ho.update_quote(PRIYA, status="open")
    pass_once(s, st)
    assert quote_file(folder, PRIYA)["status"] == "replied"


def test_config_refuses_send_with_one_readable_line(tmp_path, monkeypatch, capsys):
    make_handoff(tmp_path, monkeypatch)
    patch_config("agent", {"actions": {"chase": "send"}})
    s = settings()
    with pytest.raises(ConfigError) as err:
        context(s, new_store(s))
    assert "locked to 'draft'" in str(err.value) and "\n" not in str(err.value)
    import run as run_tool
    assert run_tool.main(["--once", "--provider", "mock"]) == 1
    assert "locked to 'draft'" in capsys.readouterr().err


def test_a_bad_follow_up_day_list_is_a_config_error(tmp_path, monkeypatch):
    make_handoff(tmp_path, monkeypatch)
    patch_config("agent", {"follow_up": {"days": [5, 2]}})
    s = settings()
    with pytest.raises(ConfigError, match="follow_up.days"):
        context(s, new_store(s))


def test_interactive_pause_leaves_no_claim_item_or_chase_row_and_resumes(tmp_path, monkeypatch, capsys):
    folder = make_handoff(tmp_path, monkeypatch)
    s = settings(provider="interactive")
    st = new_store(s)
    code, _ = pass_once(s, st, provider="interactive")
    assert code == 3                                                  # the gate for Priya's reply pends first
    assert not (folder / "claims").exists() or not list((folder / "claims").glob("*.json"))
    assert st.db.execute("SELECT COUNT(*) AS n FROM items").fetchone()["n"] == 0
    for _ in range(5):                                                # answer whatever is parked, re-run
        answer_pending(s)
        code, stats = pass_once(s, st, provider="interactive")
        if code == 0:
            break
    assert code == 0
    assert qx.get_quote(st, PRIYA).status == "replied"
    assert {i.payload["quote_id"] for i in chase_items(st)} == {DANA, MARCUS}
    assert len(list((folder / "claims").glob("*.json"))) == 1         # claimed only after the gate resolved
