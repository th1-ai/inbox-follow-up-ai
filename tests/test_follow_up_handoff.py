"""The inbox-handoff/1 contract, as implemented in tools/handoff.py."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta

import pytest

import handoff as ho
from helpers import NOW, make_handoff, quote_file, settings


def bound(tmp_path, monkeypatch, **kw):
    folder = make_handoff(tmp_path, monkeypatch)
    s = settings(**kw)
    ho.bind(s, NOW)
    return folder, s


def sha16(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def test_dedup_key_matches_the_contract_formula():
    msg = {"message_id_header": "<A1B2@Mail.Example.com>"}
    assert ho.dedup_key(msg, "Reservations@Example.com") == sha16(
        "reservations@example.com\na1b2@mail.example.com")


def test_dedup_key_without_a_message_id_uses_sender_subject_date_body():
    msg = {"message_id_header": "", "from_email": "Dana@Example.com", "subject": "Hello",
           "received_at": "2026-06-02T08:11:40Z", "body_text": "x" * 900}
    expected = sha16("dana@example.com\nHello\n2026-06-02T08:11:40Z\n" + "x" * 500)
    assert ho.dedup_key(msg, "reservations@example.com") == expected


def test_claim_email_is_exclusive_and_names_the_owner(tmp_path, monkeypatch):
    folder, _ = bound(tmp_path, monkeypatch)
    assert ho.claim_email("abc123", "inbox-router-ai", "ho_abc123_1") is True
    assert ho.claim_email("abc123", ho.SLUG) is False
    assert ho.LAST_CLAIM_OWNER == "inbox-router-ai"
    assert ho.claim_email("abc123", "inbox-router-ai") is True          # the owner again
    body = json.loads((folder / "claims" / "abc123.json").read_text())
    assert body["owner"] == "inbox-router-ai" and body["handoff_id"] == "ho_abc123_1"


def queued_file(folder, name="ho_k1_1", **extra):
    path = folder / "queue" / "follow_up" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"contract": "inbox-handoff/1", "handoff_id": name, "dedup_key": "k1", "hop": 1,
            "status": "queued", "created_at": "2026-06-04T14:00:00Z",
            "expires_at": "2026-06-04T18:00:00Z", "history": [],
            "mailbox": {"name": "reservations", "address": "reservations@example.com"},
            "email": {"from_email": "x@example.com"}, "route": {"agent": "follow_up"},
            "result": None, **extra}
    path.write_text(json.dumps(data))
    return path


def test_claim_next_renames_into_claimed_and_ignores_tmp_files(tmp_path, monkeypatch):
    folder, _ = bound(tmp_path, monkeypatch)
    queued_file(folder)
    (folder / "queue" / "follow_up" / "half.json.tmp").write_text("{")
    (folder / "queue" / "follow_up" / "notes.txt").write_text("hi")
    got = ho.claim_next("follow_up")
    assert [h.handoff_id for h in got] == ["ho_k1_1"]
    assert (folder / "claimed" / "follow_up" / "ho_k1_1.json").exists()
    assert not (folder / "queue" / "follow_up" / "ho_k1_1.json").exists()
    assert got[0].data["status"] == "claimed"
    assert ho.claim_next("follow_up") == []                           # nothing left, no error


def test_claim_next_skips_expired_and_foreign_contract_files(tmp_path, monkeypatch):
    folder, _ = bound(tmp_path, monkeypatch)
    queued_file(folder, "ho_old_1", expires_at="2026-06-04T10:00:00Z")
    queued_file(folder, "ho_odd_1", contract="inbox-handoff/2")
    assert ho.claim_next("follow_up") == []
    assert (folder / "queue" / "follow_up" / "ho_odd_1.json").exists()   # left untouched


def test_finish_writes_the_done_file_and_rewrites_it_later(tmp_path, monkeypatch):
    folder, _ = bound(tmp_path, monkeypatch)
    queued_file(folder)
    h = ho.claim_next("follow_up")[0]
    done = ho.finish(h, {"outcome": "skipped", "item_id": "i1", "review_status": "skipped",
                         "summary": "quote marked replied", "quote_id": "Q-ENQ-20260602-0007"})
    assert done.parent.parent.name == "follow_up" and done.name == "ho_k1_1.json"
    assert not (folder / "claimed" / "follow_up" / "ho_k1_1.json").exists()
    again = ho.finish(h, {"outcome": "needs_human", "summary": "a person read it"})
    assert again == done                                               # same file, newest truth
    data = json.loads(done.read_text())
    assert data["status"] == "done" and data["result"]["outcome"] == "needs_human"
    assert len(data["history"]) >= 3


def test_return_to_router_marks_the_agent_as_tried(tmp_path, monkeypatch):
    folder, _ = bound(tmp_path, monkeypatch)
    queued_file(folder)
    h = ho.claim_next("follow_up")[0]
    path = ho.return_to_router(h, "no open quote matches this email")
    data = json.loads(path.read_text())
    assert path.parent.name == "returned" and data["status"] == "returned"
    assert data["route"]["tried_agents"] == ["follow_up"]
    assert data["result"]["outcome"] == "skipped"


def test_writes_are_atomic_and_leave_no_tmp_files(tmp_path, monkeypatch):
    folder, _ = bound(tmp_path, monkeypatch)
    ho.write_heartbeat()
    ho.update_quote("Q-ENQ-20260602-0007", status="replied")
    assert list((folder / "tmp").glob("*")) == []
    beat = json.loads((folder / "agents" / "follow_up.heartbeat.json").read_text())
    assert beat["slug"] == "inbox-follow-up-ai" and beat["mode"] == "shadow"


def test_update_quote_writes_only_follow_up_fields(tmp_path, monkeypatch):
    folder, _ = bound(tmp_path, monkeypatch)
    before = quote_file(folder, "Q-ENQ-20260602-0007")
    ho.update_quote("Q-ENQ-20260602-0007", status="replied",
                    chases=[{"n": 1, "due_at": "x", "drafted_at": "y"}])
    after = quote_file(folder, "Q-ENQ-20260602-0007")
    changed = {k for k in after if after[k] != before.get(k)}
    assert changed <= {"status", "chases", "updated_at"} and "status" in changed
    with pytest.raises(ValueError, match="may only write"):
        ho.update_quote("Q-ENQ-20260602-0007", guest_email="other@example.com")
    with pytest.raises(ValueError, match="unknown quote status"):
        ho.update_quote("Q-ENQ-20260602-0007", status="won")


def test_a_quote_file_with_another_contract_is_left_alone(tmp_path, monkeypatch):
    folder, _ = bound(tmp_path, monkeypatch)
    path = folder / "quotes" / "Q-ENQ-20260602-0007.json"
    data = json.loads(path.read_text())
    data["contract"] = "inbox-handoff/2"
    path.write_text(json.dumps(data))
    assert ho.update_quote("Q-ENQ-20260602-0007", status="replied") is None
    assert json.loads(path.read_text())["status"] == "open"
    assert all(q["quote_id"] != "Q-ENQ-20260602-0007" for q in ho.read_quotes(None))


def test_read_quotes_filters_by_status(tmp_path, monkeypatch):
    bound(tmp_path, monkeypatch)
    assert len(ho.read_quotes("open")) == 5
    ho.update_quote("Q-ENQ-20260602-0007", status="closed")
    assert len(ho.read_quotes("open")) == 4 and len(ho.read_quotes(None)) == 5


def test_register_thread_names_the_agent(tmp_path, monkeypatch):
    folder, _ = bound(tmp_path, monkeypatch)
    path = ho.register_thread("<sent1@mail.example.com>", "follow_up", "item9", "Q-ENQ-20260602-0007")
    assert path.name == f"{ho.thread_key('<sent1@mail.example.com>')}.json"
    assert json.loads(path.read_text())["agent"] == "follow_up"


def test_intake_auto_follows_the_router_heartbeat(tmp_path, monkeypatch):
    folder, s = bound(tmp_path, monkeypatch)
    assert ho.resolve_intake(s) == "handoff"
    ho.bind(s, NOW + timedelta(minutes=30))                             # router silent for 35 min
    mode, note = ho.intake_decision()
    assert mode == "imap" and "router last seen" in note
    (folder / "CONTRACT").write_text("inbox-handoff/2\n")
    ho.bind(s, NOW)
    assert ho.intake_decision()[0] == "imap"


def test_intake_handoff_without_the_folder_is_one_readable_line(tmp_path, monkeypatch):
    monkeypatch.setenv("INBOX_HANDOFF_DIR", str(tmp_path / "nowhere"))
    s = settings()
    s.agent["intake"]["mode"] = "handoff"
    s.agent["handoff"]["dir"] = "../inbox-handoff"
    ho.bind(s, NOW)
    with pytest.raises(ho.HandoffError) as err:
        ho.intake_decision()
    assert str(err.value) == ("handoff folder ../inbox-handoff not found: run inbox-router-ai "
                              "setup or set intake.mode: imap")


def test_dry_run_writes_nothing_into_the_handoff_folder(tmp_path, monkeypatch):
    folder, s = bound(tmp_path, monkeypatch, dry_run=True)
    queued_file(folder)
    snapshot = sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())
    assert ho.write_heartbeat() is None
    assert ho.claim_email("zz9", "inbox-follow-up-ai") is True
    got = ho.claim_next("follow_up")
    assert len(got) == 1 and got[0].dry
    assert ho.finish(got[0], {"outcome": "skipped"}) is None
    assert ho.update_quote("Q-ENQ-20260602-0007", status="replied")["status"] == "replied"
    assert ho.register_thread("<x@y>", "follow_up", "i", "q") is None
    assert sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()) == snapshot
    assert quote_file(folder, "Q-ENQ-20260602-0007")["status"] == "open"


def test_no_shared_folder_means_no_claims_and_no_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setenv("INBOX_HANDOFF_DIR", str(tmp_path / "absent"))
    ho.bind(settings(), NOW)
    assert ho.claim_email("k", "inbox-follow-up-ai") is True
    assert ho.write_heartbeat() is None
    assert not (tmp_path / "absent").exists()


def test_prefilter_applies_the_three_rules_in_order():
    own = ["reservations@example.com"]
    auto = {"from_email": "a@example.com", "subject": "Hi", "extra": {"headers": {"Auto-Submitted": "auto-replied"}}}
    assert "auto" in ho.prefilter(auto, own)
    out = {"from_email": "a@example.com", "subject": "Out of Office: back Monday", "extra": {}}
    assert "auto" in ho.prefilter(out, own)
    mine = {"from_email": "Reservations@example.com", "subject": "fwd", "extra": {}}
    assert ho.prefilter(mine, own) == "our own mail"
    news = {"from_email": "n@example.com", "subject": "Deals", "extra": {"headers": {"List-Unsubscribe": "<x>"}}}
    assert "newsletter" in ho.prefilter(news, own)
    assert ho.prefilter(news, own, thread_match=True) == ""
    ota = {"from_email": "no-reply@booking.example", "subject": "Automatic reply: x",
           "extra": {"headers": {"Auto-Submitted": "auto-generated"}}}
    assert ho.prefilter(ota, own, ota_domains=["booking.example"]) == ""
    assert ho.prefilter({"from_email": "g@example.com", "subject": "Question", "extra": {}}, own) == ""
