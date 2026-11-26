"""The chase rules: when a chase is due, when to stop, and what a draft may say."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

import chase_engine as ce
import quotes as qx
from helpers import DAY, new_store, settings

TZ = ce.zone("America/New_York")
CFG = ce.FollowUpConfig(banned_words=("discount", "last chance", "% off"))


def utc(y, m, d, h=0, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=timezone.utc)


def quote(**kw):
    base = dict(quote_id="Q-ENQ-20260602-0007", guest_email="dana@example.com",
                guest_name="Dana Whitfield", sent_at="2026-06-02T12:40:00Z",
                valid_until="2026-06-09T12:40:00Z", check_in="2026-06-26",
                check_out="2026-06-29", total=1245.0, currency="USD",
                subject="Your quote [Q-ENQ-20260602-0007]")
    base.update(kw)
    return ce.Quote(**base)


def test_due_times_follow_hotel_timezone_and_send_hour():
    sent = ce.to_dt("2026-06-02T12:40:00Z")           # 08:40 in New York (summer time)
    assert ce.due_at(sent, 1, CFG, TZ) == utc(2026, 6, 4, 14)    # 10:00 EDT
    assert ce.due_at(sent, 2, CFG, TZ) == utc(2026, 6, 7, 14)
    winter = ce.to_dt("2026-01-05T12:00:00Z")
    assert ce.due_at(winter, 1, CFG, TZ) == utc(2026, 1, 7, 15)  # 10:00 EST


def test_send_hour_is_configurable_and_uses_the_local_send_date():
    cfg = ce.FollowUpConfig(send_hour=9)
    late_evening = ce.to_dt("2026-06-03T02:30:00Z")   # still 2 June in New York
    assert ce.due_at(late_evening, 1, cfg, TZ) == utc(2026, 6, 4, 13)


def test_weekend_skip_moves_a_due_chase_to_monday():
    cfg = ce.FollowUpConfig(skip_weekends=True)
    sent = ce.to_dt("2026-06-02T12:40:00Z")           # a Tuesday
    assert ce.due_at(sent, 2, cfg, TZ) == utc(2026, 6, 8, 14)    # Sunday 7 June -> Monday
    assert ce.due_at(sent, 2, CFG, TZ) == utc(2026, 6, 7, 14)    # off: stays on Sunday


def test_stop_checks_run_in_the_documented_order():
    now = DAY(4)
    rows = {}
    q = quote()
    assert ce.stop_check(q, now, CFG, TZ, rows) is None
    both = ce.stop_check(quote(status="closed"), now, CFG, TZ, rows, replied=True)
    assert both.status == "closed"                                   # 1 beats 2
    assert ce.stop_check(q, now, CFG, TZ, rows, replied=True, booked=True).status == "replied"
    assert ce.stop_check(q, now, CFG, TZ, rows, booked=True, do_not_contact=True).status == "booked"
    dnc = ce.stop_check(quote(valid_until="2026-05-01T00:00:00Z"), now, CFG, TZ, rows,
                        do_not_contact=True)
    assert dnc.status == "closed" and "do not contact" in dnc.reason   # 4 beats 5
    old = ce.stop_check(quote(valid_until="2026-05-01T00:00:00Z", check_in="2026-05-20"),
                        now, CFG, TZ, rows)
    assert old.status == "expired" and "valid until" in old.reason     # 5 beats 6


def test_stay_date_passed_and_grace_hours():
    now = DAY(4)
    assert ce.stop_check(quote(check_in="2026-06-03"), now, CFG, TZ, {}).reason.startswith("stay date")
    just_inside = quote(valid_until="2026-06-03T16:00:00Z")          # 23 h ago: inside the grace
    assert ce.stop_check(just_inside, now, CFG, TZ, {}) is None
    outside = quote(valid_until="2026-06-03T14:00:00Z")              # 25 h ago
    assert ce.stop_check(outside, now, CFG, TZ, {}).status == "expired"


def test_quote_expires_eight_days_after_the_last_chase():
    rows = {2: ce.ChaseRow(n=2, approved_at="2026-06-07T15:00:00Z")}
    q = quote(valid_until="")
    assert ce.stop_check(q, utc(2026, 6, 9, 12), CFG, TZ, rows) is None
    assert ce.stop_check(q, utc(2026, 6, 11, 0), CFG, TZ, rows).status == "expired"
    pending = {2: ce.ChaseRow(n=2)}                                   # drafted, not approved
    assert ce.stop_check(q, utc(2026, 6, 11, 0), CFG, TZ, pending) is None


def test_chase_one_is_due_on_day_two_and_not_before():
    q = quote()
    assert ce.plan_chases(q, utc(2026, 6, 4, 13), CFG, TZ, {}).draft_n == 0
    plan = ce.plan_chases(q, utc(2026, 6, 4, 14, 5), CFG, TZ, {})
    assert plan.draft_n == 1 and not plan.late and not plan.skip


def test_chase_two_waits_for_approval_and_never_shares_a_day():
    q = quote()
    now = utc(2026, 6, 7, 15)
    drafted_only = {1: ce.ChaseRow(n=1, drafted_at="2026-06-04T14:05:00Z", item_status="pending_review")}
    assert ce.plan_chases(q, now, CFG, TZ, drafted_only).draft_n == 0
    approved = {1: ce.ChaseRow(n=1, drafted_at="2026-06-04T14:05:00Z",
                               approved_at="2026-06-04T16:00:00Z")}
    assert ce.plan_chases(q, now, CFG, TZ, approved).draft_n == 2
    same_day = {1: ce.ChaseRow(n=1, drafted_at="2026-06-04T14:05:00Z",
                               approved_at="2026-06-07T13:00:00Z")}   # approved this morning
    assert ce.plan_chases(q, now, CFG, TZ, same_day).draft_n == 0
    assert ce.plan_chases(q, utc(2026, 6, 8, 15), CFG, TZ, same_day).draft_n == 2


def test_late_agent_drafts_once_not_twice():
    q = quote()
    plan = ce.plan_chases(q, utc(2026, 6, 10, 15), CFG, TZ, {})       # off since day 2
    assert plan.draft_n == 2 and plan.late
    assert [n for n, _ in plan.skip] == [1]
    assert "drafted once" in plan.skip[0][1]


def test_there_is_no_third_chase():
    q = quote()
    rows = {1: ce.ChaseRow(n=1, approved_at="x"), 2: ce.ChaseRow(n=2, approved_at="x")}
    assert ce.plan_chases(q, utc(2026, 6, 20, 15), CFG, TZ, rows).draft_n == 0


def test_the_database_cannot_store_a_third_chase_or_a_repeat():
    st = new_store(settings())
    assert qx.insert_chase(st, "Q-ENQ-20260602-0007", 1, due_at="x") is True
    assert qx.insert_chase(st, "Q-ENQ-20260602-0007", 1, due_at="x") is False   # unique (quote_id, n)
    with pytest.raises(sqlite3.IntegrityError):
        st.db.execute("INSERT INTO chases (quote_id, n) VALUES ('Q-ENQ-20260602-0007', 3)")


def test_draft_with_pressure_words_or_a_new_price_goes_to_a_person():
    q = quote()
    clean = "Hi Dana, just checking the quote of $1,245.00 reached you."
    assert ce.draft_problems(clean, q, CFG) == []
    assert any("discount" in p for p in ce.draft_problems("We can give a discount.", q, CFG))
    assert any("last chance" in p for p in ce.draft_problems("This is your Last Chance!", q, CFG))
    assert any("amount" in p for p in ce.draft_problems("How about $1,100 instead?", q, CFG))
    assert any("amount" in p for p in ce.draft_problems("It is 990 EUR for the stay.", q, CFG))
    assert ce.draft_problems("The total is 1245 USD.", q, CFG) == []


def test_subject_is_a_reply_and_keeps_the_quote_token():
    assert ce.subject_for(quote()) == "Re: Your quote [Q-ENQ-20260602-0007]"
    plain = quote(subject="Re: Re: Your quote")
    assert ce.subject_for(plain) == "Re: Your quote [Q-ENQ-20260602-0007]"


def test_money_uses_the_currency_it_is_given():
    assert ce.money(1245, "USD") == "$1,245.00"
    assert ce.money(1245, "GBP") == "GBP 1,245.00"
    assert ce.money(1245, "NOK") == "NOK 1,245.00"


def test_availability_check_says_sold_out_only_when_every_quoted_type_is_gone():
    from core.adapters.base import RateRow
    q = quote(room_types=["std-queen", "std-king"], check_in="2026-06-26", check_out="2026-06-28")
    rows = [RateRow(date="2026-06-26", room_type_id="std-queen", available=3),
            RateRow(date="2026-06-27", room_type_id="std-queen", available=3)]
    assert ce.availability_ok(q, rows)[0] is True
    assert ce.availability_ok(q, rows[:1])[0] is False          # one night missing, no other type
    assert ce.availability_ok(quote(room_types=[]), rows)[0] is None


def test_do_not_contact_matches_an_address_or_a_whole_domain():
    entries = ["unsubscribed.guest@example.com", "@blocked-sender.example.org"]
    assert qx.matches_dnc("Unsubscribed.Guest@example.com", entries)
    assert qx.matches_dnc("anyone@blocked-sender.example.org", entries)
    assert not qx.matches_dnc("other@example.com", entries)
    assert not qx.matches_dnc("x@sub.blocked-sender.example.org", entries)


def test_chases_a_quote_file_already_lists_are_imported_once():
    st = new_store(settings())
    entries = [{"n": 1, "due_at": "d", "drafted_at": "a", "approved_at": "b", "sent_at": ""},
               {"n": 3, "due_at": "x"}, {"n": "bad"}]
    assert qx.import_file_chases(st, "Q-ENQ-20260602-0007", entries) == 1
    assert qx.import_file_chases(st, "Q-ENQ-20260602-0007", entries) == 0
    assert qx.chase_rows(st, "Q-ENQ-20260602-0007")[1].satisfied
