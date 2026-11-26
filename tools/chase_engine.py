"""tools/chase_engine.py - when to chase, when to stop, what a chase may say.

Pure functions over small dataclasses: no files, no database, no clock of their
own (the caller passes `now`). Every decision returns a plain reason, so a log
line can say why: "chase 2 due: 5 days after the quote, 10:00 local, chase 1
approved".

The order of the stop checks is the order in specs/inbox-follow-up-ai.md
section 3, step 2. Do not reorder it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

MAX_CHASES = 2


# --------------------------------------------------------------------------
# data
# --------------------------------------------------------------------------
@dataclass
class FollowUpConfig:
    days: tuple[int, int] = (2, 5)
    send_hour: int = 10
    skip_weekends: bool = False
    grace_hours: int = 24
    expire_after_days: int = 8
    late_after_hours: int = 48
    banned_words: tuple[str, ...] = ()
    gate_confidence: float = 0.80

    @classmethod
    def from_settings(cls, settings: Any) -> "FollowUpConfig":
        get = settings.agent_get
        days = get("follow_up.days", [2, 5]) or [2, 5]
        if len(days) != 2 or not all(isinstance(d, int) and d > 0 for d in days) or days[0] >= days[1]:
            raise ValueError("follow_up.days must be two whole days, first smaller than "
                             "second, for example [2, 5]")
        hour = int(get("follow_up.send_hour", 10))
        if not 0 <= hour <= 23:
            raise ValueError("follow_up.send_hour must be a whole hour from 0 to 23")
        return cls(days=(int(days[0]), int(days[1])), send_hour=hour,
                   skip_weekends=bool(get("follow_up.skip_weekends", False)),
                   grace_hours=int(get("follow_up.grace_hours", 24)),
                   expire_after_days=int(get("follow_up.expire_after_days", 8)),
                   late_after_hours=int(get("follow_up.late_after_hours", 48)),
                   banned_words=tuple(str(w).lower() for w in (get("follow_up.banned_words", []) or [])),
                   gate_confidence=float(get("intake.gate_confidence", 0.80)))


@dataclass
class Quote:
    quote_id: str
    guest_email: str = ""
    guest_name: str = ""
    language: str = ""
    mailbox_address: str = ""
    sent_message_id: str = ""
    subject: str = ""
    sent_at: str = ""
    valid_until: str = ""
    check_in: str = ""
    check_out: str = ""
    total: float = 0.0
    currency: str = ""
    summary: str = ""
    status: str = "open"
    shadow: bool = False
    agent: str = ""
    room_types: list = field(default_factory=list)

    @property
    def first_name(self) -> str:
        parts = (self.guest_name or "").strip().split()
        return parts[0] if parts else ""

    @property
    def last_name(self) -> str:
        parts = (self.guest_name or "").strip().split()
        return parts[-1] if len(parts) > 1 else ""


@dataclass
class ChaseRow:
    """One row of the `chases` table, plus the status of its review item."""

    n: int
    due_at: str = ""
    item_id: str = ""
    drafted_at: str = ""
    approved_at: str = ""
    sent_at: str = ""
    skipped_reason: str = ""
    item_status: str = ""

    @property
    def satisfied(self) -> bool:
        """True when the next chase may follow: this one was approved, sent, skipped or set aside."""
        return bool(self.approved_at or self.sent_at or self.skipped_reason
                    or self.item_status in ("approved", "edited", "sending", "sent",
                                            "rejected", "stale"))


@dataclass
class StopResult:
    status: str     # replied | booked | declined | expired | closed | (the quote's own status)
    reason: str


@dataclass
class ChasePlan:
    """What to do for one quote on this pass."""

    draft_n: int = 0                       # 0 = nothing to draft
    skip: list = field(default_factory=list)   # [(n, reason)] rows to record as skipped
    due_at: datetime | None = None
    late: bool = False
    why: str = ""


# --------------------------------------------------------------------------
# time
# --------------------------------------------------------------------------
def to_dt(text: str) -> datetime | None:
    if not text:
        return None
    s = str(text).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # noqa: BLE001 - unknown timezone name
        raise ValueError(f"hotel.timezone '{name}' is not an IANA timezone name, "
                         "for example America/New_York") from None


def local_date(dt: datetime, tz: ZoneInfo) -> date:
    return dt.astimezone(tz).date()


def due_at(sent_at: datetime, n: int, cfg: FollowUpConfig, tz: ZoneInfo) -> datetime:
    """When chase `n` (1 or 2) falls due: `days[n-1]` calendar days after the local send date, at `send_hour`."""
    if n not in (1, 2):
        raise ValueError("there are only chases 1 and 2")
    day = local_date(sent_at, tz) + timedelta(days=cfg.days[n - 1])
    if cfg.skip_weekends:
        while day.weekday() >= 5:
            day += timedelta(days=1)
    local = datetime(day.year, day.month, day.day, cfg.send_hour, 0, tzinfo=tz)
    return local.astimezone(timezone.utc)


# --------------------------------------------------------------------------
# stop checks (spec section 3, step 2)
# --------------------------------------------------------------------------
def stop_check(quote: Quote, now: datetime, cfg: FollowUpConfig, tz: ZoneInfo,
               rows: dict[int, ChaseRow], *, replied: bool = False, booked: bool = False,
               do_not_contact: bool = False) -> StopResult | None:
    """Return why this quote must not be chased, or None. First match wins, in this order:

    1 the quote is not open, 2 the guest replied, 3 the guest booked,
    4 do not contact, 5 expired, 6 the stay date has passed.
    """
    if quote.status != "open":
        return StopResult(quote.status, f"quote status is {quote.status}")
    if replied:
        return StopResult("replied", "the guest replied")
    if booked:
        return StopResult("booked", "the guest booked (reservation found)")
    if do_not_contact:
        return StopResult("closed", "do not contact")
    sent = to_dt(quote.sent_at)
    valid = to_dt(quote.valid_until)
    if valid is not None and now > valid + timedelta(hours=cfg.grace_hours):
        return StopResult("expired", f"valid until {quote.valid_until[:10]} has passed "
                                     f"(+{cfg.grace_hours} h grace)")
    last = rows.get(2)
    if (last is not None and last.satisfied and sent is not None
            and now > sent + timedelta(days=cfg.expire_after_days)):
        return StopResult("expired", f"chase 2 is done and {cfg.expire_after_days} days "
                                     "have passed since the quote")
    if quote.check_in and quote.check_in < local_date(now, tz).isoformat():
        return StopResult("expired", f"stay date {quote.check_in} has passed")
    return None


# --------------------------------------------------------------------------
# which chase is due
# --------------------------------------------------------------------------
def _latest(*stamps: str) -> datetime | None:
    found = [d for d in (to_dt(s) for s in stamps) if d is not None]
    return max(found) if found else None


def plan_chases(quote: Quote, now: datetime, cfg: FollowUpConfig, tz: ZoneInfo,
                rows: dict[int, ChaseRow]) -> ChasePlan:
    """Decide which chase (if any) to draft now. Never more than one draft per pass.

    Rules (spec section 3, step 3): chase n is due at `due_at(n)`; n=2 waits until n=1 was
    approved, sent or set aside, and never falls on the same local day as n=1; when n=2 is
    already due and n=1 was never drafted (the agent was off), n=1 is skipped and n=2 is
    drafted alone. There is no chase 3.
    """
    sent = to_dt(quote.sent_at)
    if sent is None:
        return ChasePlan(why="the quote has no readable sent_at")
    due1, due2 = due_at(sent, 1, cfg, tz), due_at(sent, 2, cfg, tz)
    r1, r2 = rows.get(1), rows.get(2)
    if r2 is not None:
        return ChasePlan(why="both chases already exist (there is no third)")
    late_after = timedelta(hours=cfg.late_after_hours)
    if r1 is None:
        if now >= due2:
            return ChasePlan(
                draft_n=2, due_at=due2, late=now - due2 >= late_after,
                skip=[(1, "chase 2 was already due when this ran: drafted once, not twice")],
                why="chase 1 skipped, chase 2 due")
        if now >= due1:
            return ChasePlan(draft_n=1, due_at=due1, late=now - due1 >= late_after,
                             why=f"chase 1 due since {due1:%Y-%m-%d %H:%M} UTC")
        return ChasePlan(due_at=due1, why=f"chase 1 not due until {due1:%Y-%m-%d %H:%M} UTC")
    if now < due2:
        return ChasePlan(due_at=due2, why=f"chase 2 not due until {due2:%Y-%m-%d %H:%M} UTC")
    if not r1.satisfied:
        return ChasePlan(due_at=due2, why="chase 2 waits: chase 1 is not approved yet")
    last = _latest(r1.drafted_at, r1.approved_at, r1.sent_at)
    if last is not None and local_date(last, tz) >= local_date(now, tz):
        return ChasePlan(due_at=due2, why="chase 2 waits: chase 1 was handled today")
    return ChasePlan(draft_n=2, due_at=due2, late=now - due2 >= late_after,
                     why=f"chase 2 due since {due2:%Y-%m-%d %H:%M} UTC, chase 1 approved")


# --------------------------------------------------------------------------
# the draft: what it may say
# --------------------------------------------------------------------------
_MONEY = re.compile(
    r"(?:[$€£]\s?(\d[\d,]*(?:\.\d+)?))|(?:\b(?:USD|EUR|GBP|NOK|SEK|CAD)\s?(\d[\d,]*(?:\.\d+)?))"
    r"|(?:(\d[\d,]*(?:\.\d+)?)\s?(?:USD|EUR|GBP|NOK|SEK|CAD|dollars|euros|pounds)\b)", re.I)


def amounts_in(text: str) -> list[float]:
    out = []
    for m in _MONEY.finditer(text or ""):
        raw = next(g for g in m.groups() if g)
        try:
            out.append(float(raw.replace(",", "")))
        except ValueError:
            continue
    return out


def draft_problems(body: str, quote: Quote, cfg: FollowUpConfig) -> list[str]:
    """Reasons this draft must go to a person first. Empty means the draft is clean.

    A banned word (pressure, discount, scarcity) or an amount other than the quote
    total both mean "needs a person": the agent never changes the price.
    """
    problems = []
    lowered = (body or "").lower()
    for word in cfg.banned_words:
        if word and word in lowered:
            problems.append(f"draft uses '{word}'")
    for amount in amounts_in(body):
        if not quote.total or abs(amount - float(quote.total)) > 0.5:
            problems.append(f"draft names an amount ({amount:g}) that is not the quote total")
            break
    return problems


def money(amount: float, currency: str) -> str:
    symbols = {"USD": "$", "EUR": "EUR ", "GBP": "GBP ", "NOK": "NOK ", "SEK": "SEK "}
    code = (currency or "").upper()
    return f"{symbols.get(code, code + ' ')}{amount:,.2f}".replace("$ ", "$").strip()


def subject_for(quote: Quote) -> str:
    """`Re: <original subject>`, with the `[quote_id]` token so a reply can be matched."""
    base = re.sub(r"^(re:\s*)+", "", (quote.subject or "").strip(), flags=re.I) or "Your quote"
    subject = f"Re: {base}"
    if f"[{quote.quote_id}]" not in subject:
        subject += f" [{quote.quote_id}]"
    return subject


def chase_instructions(n: int, quote: Quote, availability_ok: bool | None) -> str:
    """The step-specific half of the prompt (spec section 3, step 4)."""
    if n == 1:
        text = ("This is a short check-in. Ask whether the quote arrived and whether "
                "the guest has any questions.")
        if availability_ok:
            text += (" The availability check passed: you may say the dates are still "
                     "free for now. Do not add urgency.")
        return text
    until = quote.valid_until[:10] if quote.valid_until else ""
    text = ("This is a last, kind note. Tell the guest the team will keep the quote "
            "open")
    text += f" until {until}" if until else " for a few more days"
    text += (", and that if plans changed the guest can just say so and the team will "
             "close the file. No pressure.")
    return text


def availability_ok(quote: Quote, rows: list[Any]) -> tuple[bool | None, str]:
    """Re-check the quoted room types. `rows` are rate rows with `date`, `room_type_id`, `available`.

    Returns `(True|False|None, note)`. None means "cannot tell" (no room types on the
    quote, or no rows). False means every quoted room type is sold out on some night.
    """
    types = [str(t) for t in (quote.room_types or []) if t]
    if not types:
        return None, "no room types on the quote, availability not checked"
    try:
        start = date.fromisoformat(quote.check_in)
        end = date.fromisoformat(quote.check_out)
    except ValueError:
        return None, "quote dates are not readable, availability not checked"
    nights = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days)]
    if not nights or not rows:
        return None, "no rate rows for these dates, availability not checked"
    free: dict[str, set[str]] = {}
    for row in rows:
        if int(getattr(row, "available", 0) or 0) > 0 and not getattr(row, "closed", False):
            free.setdefault(str(row.room_type_id), set()).add(str(row.date)[:10])
    open_types = [t for t in types if set(nights) <= free.get(t, set())]
    if open_types:
        return True, f"{', '.join(open_types)} free on all {len(nights)} nights"
    return False, "quoted room type is now sold out"
