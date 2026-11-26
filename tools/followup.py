"""tools/followup.py - one pass of The Nudger: collect, stop, due, draft, queue.

    collect quotes -> read replies -> stop checks -> due chases -> draft -> queue

Deterministic code decides everything except the words: which quotes are open, who
answered, who booked, which chase is due. The model writes two things only: the short
follow-up (`chase` task) and a label for a guest's reply (`gate` task).

Shared by tools/run.py, tools/demo.py and the tests, so all three run the same code.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import chase_engine as ce  # noqa: E402
import handoff as ho  # noqa: E402
import mailreader as mr  # noqa: E402
import quotes as qx  # noqa: E402
from core.adapters import get_pms  # noqa: E402
from core.config import ConfigError, Settings  # noqa: E402
from core.llm import LLMPendingInteractive, LLMSchemaError, complete  # noqa: E402
from core.log import get_logger  # noqa: E402
from core.store import Item, Store  # noqa: E402
from core.templates import build_prompt  # noqa: E402

log = get_logger("followup")
SCHEMAS = REPO_ROOT / "prompts" / "schemas"
CANCELLED = ("cancelled", "canceled", "no_show", "no-show", "noshow", "void")
CREATED_KEYS = ("created_at", "createdAt", "booked_at", "created", "booking_date",
                "reservationCreated", "dateCreated")


def schema(name: str) -> dict:
    return json.loads((SCHEMAS / f"{name}.json").read_text(encoding="utf-8"))


def validate_agent_config(settings: Settings) -> None:
    """One readable line per problem (ConfigError). Guest-facing sends are locked to `draft`."""
    action = str(settings.agent_get("actions.chase", "draft")).lower()
    if action != "draft":
        raise ConfigError(
            f"config/agent.yaml actions.chase is '{action}': guest-facing emails are locked "
            "to 'draft' in this version (a person approves every follow-up). Set it to 'draft'.")
    try:
        ce.FollowUpConfig.from_settings(settings)
        ce.zone(settings.hotel.timezone)
    except ValueError as exc:
        raise ConfigError(str(exc)) from None


# --------------------------------------------------------------------------
# the context one pass shares
# --------------------------------------------------------------------------
@dataclass
class Context:
    settings: Settings
    store: Store
    now: datetime
    provider: str | None = None
    intake: str = "imap"
    cfg: ce.FollowUpConfig = None  # type: ignore[assignment]
    tz: Any = None
    readers: list = field(default_factory=list)
    own: list = field(default_factory=list)
    dnc: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    _pms: Any = None
    _res_cache: dict = field(default_factory=dict)
    file_chases: dict = field(default_factory=dict)

    @classmethod
    def create(cls, settings: Settings, store: Store, *, now: datetime | None = None,
               provider: str | None = None, intake: str = "imap") -> "Context":
        validate_agent_config(settings)
        if now is None:
            demo_now = settings.agent_get("follow_up.demo_now", "") if settings.demo else ""
            now = ce.to_dt(str(demo_now)) or datetime.now(timezone.utc)
        readers = mr.build_mailboxes(settings)
        ctx = cls(settings=settings, store=store, now=now, provider=provider, intake=intake,
                  cfg=ce.FollowUpConfig.from_settings(settings),
                  tz=ce.zone(settings.hotel.timezone), readers=readers,
                  own=mr.own_addresses(settings, readers),
                  dnc=qx.load_do_not_contact(settings))
        ctx.stats = {"processed": 0, "drafted": 0, "sent": 0, "needs_human": 0, "stopped": 0,
                     "replies": 0, "skipped": 0, "late": 0}
        qx.ensure_schema(store)
        return ctx

    @property
    def dry(self) -> bool:
        return bool(self.settings.dry_run)

    @property
    def pms(self) -> Any:
        if self._pms is None:
            self._pms = get_pms(self.settings)
        return self._pms

    def writes_quote_file(self, quote_id: str) -> bool:
        """Quote files are written only for quotes that came from the shared folder."""
        return (not self.dry and ho.shared_folder_present()
                and qx.quote_source(self.store, quote_id) == "handoff")

    def note(self, text: str) -> None:
        self.notes.append(text)
        log.info(text)

    def reader_for(self, address: str) -> mr.MailboxReader:
        for r in self.readers:
            if r.address and r.address == (address or "").lower():
                return r
        return self.readers[0]


# --------------------------------------------------------------------------
# 1. collect quotes
# --------------------------------------------------------------------------
def collect_quotes(ctx: Context, limit: int = 200) -> list[ce.Quote]:
    """Upsert every quote from the right source and return the ones still worth looking at."""
    if ctx.intake == "handoff":
        raw = [{**qx.quote_from_dict(q), "source": "handoff"} for q in ho.read_quotes(None)]
    else:
        path = Path(ctx.settings.root) / "data" / "imports" / "open_quotes.csv"
        sample = Path(ctx.settings.root) / "fixtures" / "imports" / "open_quotes.csv"
        if not path.exists() and ctx.settings.systems.email.adapter == "mock" and sample.exists():
            path = sample  # sample data on mock adapters: items are tagged [SAMPLE] by core
        raw, problems = qx.read_csv_quotes(path)
        for line in problems:
            ctx.note(f"quotes: {line}")
        if ctx.settings.agent_get("follow_up.scan_sent_folder", False):
            known = {r["quote_id"] for r in raw}
            folder = str(ctx.settings.agent_get("follow_up.sent_folder", "Sent"))
            raw += [r for r in mr.sent_folder_quotes(ctx.readers, folder) if r["quote_id"] not in known]
    chases_in_files = {}
    if ctx.intake == "handoff":
        chases_in_files = {str(f.get("quote_id")): f.get("chases") or [] for f in ho.read_quotes(None)}
    out = []
    for q in raw[:limit]:
        if ctx.dry:
            out.append(_peek(ctx, q))
        else:
            out.append(qx.upsert_quote(ctx.store, q, q.get("source", ctx.intake)))
            qx.import_file_chases(ctx.store, q["quote_id"], chases_in_files.get(q["quote_id"], []))
        ctx.file_chases[q["quote_id"]] = chases_in_files.get(q["quote_id"], [])
    return out


def _peek(ctx: Context, q: dict) -> ce.Quote:
    """Dry-run twin of upsert_quote: build the Quote, apply a locally stopped status, write nothing."""
    local = qx.get_quote(ctx.store, q["quote_id"])
    quote = qx.row_to_quote({**{k: q.get(k) for k in q}, "room_types": q.get("room_types", ""),
                             "agent": q.get("agent", ""), "shadow": q.get("shadow", 0)})
    if local is not None and local.status != "open":
        quote.status = local.status
    return quote


def eligible(ctx: Context, quote: ce.Quote) -> str:
    """Why a quote is left alone without being stopped. "" means it is eligible."""
    if quote.status != "open":
        return ""
    if quote.shadow and ctx.settings.mode == "live":
        return "the quote was never sent (it was written in shadow mode)"
    return ""


# --------------------------------------------------------------------------
# 2. stopping a quote
# --------------------------------------------------------------------------
def apply_stop(ctx: Context, quote: ce.Quote, result: ce.StopResult) -> None:
    """Record why a quote is no longer chased, here and (handoff mode) in the quote file."""
    ctx.stats["stopped"] += 1
    ctx.note(f"{quote.quote_id}: stop ({result.status}): {result.reason}")
    if ctx.dry:
        return
    if quote.status == "open" or quote.status != result.status:
        qx.set_status(ctx.store, quote.quote_id, result.status, result.reason, at=ho.iso(ctx.now))
    quote.status = result.status
    write_quote_status(ctx, quote.quote_id, result.status)


def write_quote_status(ctx: Context, quote_id: str, status: str | None = None) -> None:
    """Write `status` and `chases` (and the new `updated_at`) into the quote file. Nothing else."""
    if not ctx.writes_quote_file(quote_id):
        return
    fields: dict = {"chases": qx.chase_entries(ctx.store, quote_id)}
    if status:
        fields["status"] = status
    try:
        ho.update_quote(quote_id, **fields)
    except ValueError as exc:  # a malformed id in a hand-made file: report, never crash the pass
        ctx.note(f"{quote_id}: quote file not updated ({exc})")


def heal_quote_files(ctx: Context, quotes: list[ce.Quote]) -> None:
    """A file that still says `open` while this agent stopped the quote gets the status written back."""
    if ctx.dry or not ho.shared_folder_present():
        return
    for q in quotes:
        local = qx.get_quote(ctx.store, q.quote_id)
        if (local is not None and local.status != "open"
                and qx.quote_source(ctx.store, q.quote_id) == "handoff"):
            current = next((x for x in ho.read_quotes(None) if x.get("quote_id") == q.quote_id), None)
            if current is not None and current.get("status") == "open":
                write_quote_status(ctx, q.quote_id, local.status)


# --------------------------------------------------------------------------
# 3. replies
# --------------------------------------------------------------------------
def scan_replies(ctx: Context, quotes: list[ce.Quote]) -> dict[str, str]:
    """Read the mailboxes (read-only), file each guest answer, return `{quote_id: new status}`."""
    if not ctx.settings.agent_get("follow_up.scan_replies", True):
        return {}
    open_quotes = [q for q in quotes if q.status == "open"]
    if not open_quotes or not ctx.readers:
        return {}
    inbound = mr.collect_inbound(
        ctx.readers, open_quotes, limit=int(ctx.settings.agent_get("limit", 200)),
        thread_lookup=bool(ctx.settings.agent_get("follow_up.thread_lookup", True)))
    changed: dict[str, str] = {}
    waiting: LLMPendingInteractive | None = None
    for inb, matched in mr.guest_answers(inbound, open_quotes, ctx.own):
        try:
            changed.update(handle_reply(ctx, inb, matched))
        except LLMPendingInteractive as pause:   # park every prompt, then stop once
            waiting = waiting or pause
    if waiting is not None:
        raise waiting
    return changed


def _gate(ctx: Context, inb: mr.Inbound, quote: ce.Quote) -> dict:
    item = {"quote": {"quote_id": quote.quote_id, "summary": quote.summary,
                      "check_in": quote.check_in, "check_out": quote.check_out},
            "email": {"from": inb.from_email, "subject": inb.subject,
                      "body": inb.body_text[:2000], "received_at": inb.received_at}}
    prompt = build_prompt("gate", settings=ctx.settings, item=item, fixture_id=inb.fixture_id)
    result = complete("gate", prompt, schema("gate"), settings=ctx.settings,
                      provider=ctx.provider, store=ctx.store, fixture_id=inb.fixture_id,
                      effort="low")
    return result.data or {}


def handle_reply(ctx: Context, inb: mr.Inbound, matched: list[ce.Quote]) -> dict[str, str]:
    """A guest answered. Stop chasing; read a clear "no" or "stop writing to me" when it is plain.

    Order matters (contract 12.7): the gate runs first, and only after it resolves is the
    email claimed, so a gate that pends on the `interactive` provider leaves no claim behind.
    """
    if ctx.store.already_processed("email", [inb.dedup_key]):
        # Filed on an earlier pass. A quote that is somehow still open gets the same verdict.
        earlier = ctx.store.get_by_external("email", inb.dedup_key)
        status = str(((earlier.payload if earlier else {}) or {}).get("result_status", "replied"))
        for quote in matched:
            apply_stop(ctx, quote, ce.StopResult(status, "the guest replied (filed earlier)"))
        return {q.quote_id: status for q in matched}
    ctx.stats["replies"] += 1
    primary = matched[0]
    if ctx.dry:
        ctx.note(f"would file a reply from {inb.from_email} on {', '.join(q.quote_id for q in matched)}")
        return {q.quote_id: "replied" for q in matched}
    try:
        gate = _gate(ctx, inb, primary)
        gate_error = ""
    except LLMSchemaError as exc:
        gate, gate_error = {}, str(exc).splitlines()[0]
    intent = str(gate.get("intent", "replied"))
    confident = bool(gate.get("is_mine")) and float(gate.get("confidence", 0)) >= ctx.cfg.gate_confidence
    status, reason = "replied", "the guest replied"
    if confident and intent == "declined":
        status, reason = "declined", "the guest said no"
    elif confident and intent == "stop_contact":
        status, reason = "closed", "the guest asked not to be contacted"
        qx.suppress(ctx.store, inb.from_email, reason)
    owned = ho.claim_email(inb.dedup_key, ho.SLUG)
    item_id = ""
    needs_person = False
    if owned:
        needs_person = bool(gate.get("needs_person")) or bool(gate_error)
        item = ctx.store.upsert_item(
            "email", inb.dedup_key, kind="reply", intent=intent,
            confidence=float(gate.get("confidence", 0) or 0),
            payload={"from": inb.from_email, "subject": inb.subject,
                     "quote_ids": [q.quote_id for q in matched], "source": inb.source,
                     "received_at": inb.received_at, "body_preview": inb.body_text[:400],
                     "gate": gate, "gate_error": gate_error, "result_status": status})
        ctx.store.transition(item.id, "needs_human" if needs_person else "skipped", "agent",
                             {"reason": "a person should read this reply" if needs_person
                              else f"quote marked {status}"})
        item_id = item.id
    else:
        ctx.note(f"{inb.dedup_key}: claimed by {ho.LAST_CLAIM_OWNER}, quote still marked {status}")
    changed = {}
    for quote in matched:
        apply_stop(ctx, quote, ce.StopResult(status, reason))
        changed[quote.quote_id] = status
    ctx.note(f"reply from {inb.from_email}: filed as {status}" + (" (item queued for a person)" if item_id and needs_person else ""))
    return changed


def refresh(ctx: Context, quotes: list[ce.Quote]) -> list[ce.Quote]:
    """Re-read each quote from the table, so a status set a moment ago is seen."""
    if ctx.dry:
        return quotes
    return [qx.get_quote(ctx.store, q.quote_id) or q for q in quotes]


def process_handoff_files(ctx: Context) -> int:
    """Claim anything in `queue/follow_up/` (the router writes none in v1) and file it as a reply."""
    handled = 0
    for handoff in ho.claim_next(ho.AGENT_CODE):
        inb = mr.inbound_from_handoff(handoff)
        open_quotes = qx.list_quotes(ctx.store, "open")
        matched, _ = mr.match_quotes(inb, open_quotes)
        if not matched:
            ho.return_to_router(handoff, "no open quote matches this email")
            continue
        if ctx.dry:
            continue
        changed = handle_reply(ctx, inb, matched)
        item = ctx.store.get_by_external("email", inb.dedup_key)
        summary = "; ".join(f"quote {k} marked {v}" for k, v in changed.items()) or "already filed"
        ho.finish(handoff, {"outcome": "needs_human" if item and item.review_status == "needs_human"
                            else "skipped", "item_id": item.id if item else "",
                            "review_status": item.review_status if item else "",
                            "summary": summary, "quote_id": matched[0].quote_id})
        handled += 1
    return handled


# --------------------------------------------------------------------------
# 4. the PMS checks
# --------------------------------------------------------------------------
def _reservations_on(ctx: Context, day: str) -> list:
    if day not in ctx._res_cache:
        ctx._res_cache[day] = ctx.pms.list_reservations(day, day)
    return ctx._res_cache[day]


def has_booked(ctx: Context, quote: ce.Quote) -> str:
    """The id of a reservation that means the guest booked, or "".

    Same check-in date, not cancelled, and the guest's email or last name matches. When the
    PMS gives a creation time and it is earlier than the quote, the booking is older than
    the quote and does not count. No creation time means the match counts.
    """
    if not quote.check_in:
        return ""
    sent = ce.to_dt(quote.sent_at)
    last = quote.last_name.lower()
    for res in _reservations_on(ctx, quote.check_in):
        if res.check_in != quote.check_in or str(res.status).lower() in CANCELLED:
            continue
        same_email = bool(quote.guest_email) and res.guest.email.lower() == quote.guest_email.lower()
        same_name = bool(last) and res.guest.last_name.lower() == last
        if not (same_email or same_name):
            continue
        created = next((ce.to_dt(str(res.extra[k])) for k in CREATED_KEYS if res.extra.get(k)), None)
        if created is not None and sent is not None and created < sent:
            continue
        return str(res.id or res.external_ref or "reservation")
    return ""


def check_availability(ctx: Context, quote: ce.Quote) -> tuple[bool | None, str]:
    if not ctx.settings.agent_get("follow_up.check_availability", False):
        return None, "availability check is off"
    try:
        rows = ctx.pms.get_availability(quote.check_in, quote.check_out)
        # get_availability returns only rows with rooms free; ask for rates to see sold-out nights too
        rows = list(rows)
    except Exception as exc:  # noqa: BLE001 - a missing rates file must not stop the chase
        return None, f"availability not checked ({str(exc).splitlines()[0][:80]})"
    return ce.availability_ok(quote, rows)


# --------------------------------------------------------------------------
# 5. due chases
# --------------------------------------------------------------------------
def sweep(ctx: Context, quotes: list[ce.Quote], answered: dict[str, str] | None = None) -> None:
    """Stop checks, then draft whichever chase is due, for every open quote."""
    answered = answered or {}
    waiting: LLMPendingInteractive | None = None
    for quote in quotes:
        if quote.status != "open":
            continue
        skip_reason = eligible(ctx, quote)
        if skip_reason:
            ctx.stats["skipped"] += 1
            ctx.note(f"{quote.quote_id}: left alone, {skip_reason}")
            continue
        ctx.stats["processed"] += 1
        rows = chase_rows_for(ctx, quote.quote_id)
        booked_ref = ""
        if quote.quote_id not in answered:
            booked_ref = has_booked(ctx, quote)
        dnc = qx.matches_dnc(quote.guest_email, ctx.dnc) or qx.is_suppressed(ctx.store, quote.guest_email)
        stop = ce.stop_check(quote, ctx.now, ctx.cfg, ctx.tz, rows,
                             replied=quote.quote_id in answered, booked=bool(booked_ref),
                             do_not_contact=dnc)
        if stop is not None:
            apply_stop(ctx, quote, stop)
            continue
        plan = ce.plan_chases(quote, ctx.now, ctx.cfg, ctx.tz, rows)
        ctx.note(f"{quote.quote_id}: {plan.why}")
        if not plan.draft_n:
            continue
        for n, reason in plan.skip:
            if not ctx.dry:
                qx.insert_chase(ctx.store, quote.quote_id, n, skipped_reason=reason, at=ho.iso(ctx.now),
                                due_at=plan.due_at.isoformat() if plan.due_at else "")
            ctx.note(f"{quote.quote_id}: chase {n} skipped: {reason}")
        if ctx.dry:
            ctx.note(f"{quote.quote_id}: would draft chase {plan.draft_n}")
            continue
        try:
            draft_chase(ctx, quote, plan)
        except LLMPendingInteractive as pause:   # park every prompt, then stop once
            waiting = waiting or pause
            continue
        write_quote_status(ctx, quote.quote_id)
    if waiting is not None:
        raise waiting


def chase_rows_for(ctx: Context, quote_id: str) -> dict[int, ce.ChaseRow]:
    """Chase rows from the database, plus (dry run only) the ones a quote file already lists."""
    rows = qx.chase_rows(ctx.store, quote_id)
    if ctx.dry:
        for n, row in qx.file_chase_rows(ctx.file_chases.get(quote_id, [])).items():
            rows.setdefault(n, row)
    return rows


def _language_problem(ctx: Context, quote: ce.Quote) -> tuple[str, str]:
    """`(language to write in, problem)`. A guest language the team cannot read goes to a person."""
    langs = ctx.settings.hotel.languages
    wanted = (quote.language or "").lower()
    if not wanted or wanted in langs:
        return wanted or ctx.settings.hotel.default_language, ""
    return (ctx.settings.hotel.default_language,
            f"guest wrote in {wanted}, not in hotel.languages")


def draft_chase(ctx: Context, quote: ce.Quote, plan: ce.ChasePlan) -> Item | None:
    """Write chase `plan.draft_n` and queue it. The unique key (quote_id, n) makes a repeat impossible."""
    n = plan.draft_n
    if n in qx.chase_rows(ctx.store, quote.quote_id):
        return None
    ok, availability_note = check_availability(ctx, quote)
    language, language_problem = _language_problem(ctx, quote)
    item_view = {"quote_id": quote.quote_id, "guest_first_name": quote.first_name,
                 "language": language, "summary": quote.summary, "check_in": quote.check_in,
                 "check_out": quote.check_out,
                 "total": ce.money(quote.total, quote.currency or ctx.settings.hotel.currency)
                 if quote.total else "", "valid_until": quote.valid_until[:10],
                 "availability_note": availability_note}
    fixture_id = f"{quote.quote_id}-{n}"
    prompt = build_prompt("chase", settings=ctx.settings, item=item_view, fixture_id=fixture_id,
                          n=n, instructions=ce.chase_instructions(n, quote, ok))
    # An interactive pause (LLMPendingInteractive) propagates to run.py: nothing is stored yet.
    result = complete("chase", prompt, schema("chase"), settings=ctx.settings,
                      provider=ctx.provider, store=ctx.store, fixture_id=fixture_id, effort="low")
    data = result.data or {}
    body = str(data.get("body_md", "")).strip()
    reasons = ce.draft_problems(body, quote, ctx.cfg)
    if language_problem:
        reasons.append(language_problem)
    if ok is False:
        reasons.append("quoted room type is now sold out")
    if float(data.get("confidence", 0)) < 0.5:
        reasons.append("the model is not sure of this draft")
    draft = {"subject": ce.subject_for(quote), "body": body, "to": quote.guest_email,
             "in_reply_to": quote.sent_message_id, "mailbox": quote.mailbox_address,
             "language": language, "quote_id": quote.quote_id, "n": n}
    item = ctx.store.upsert_item(
        "chase", f"{quote.quote_id}:{n}", kind="chase", intent=f"chase_{n}",
        confidence=float(data.get("confidence", 0) or 0),
        payload={"subject": draft["subject"], "quote_id": quote.quote_id, "n": n,
                 "guest": quote.guest_name, "summary": quote.summary,
                 "needs_human_reasons": reasons, "late": plan.late,
                 "due_at": plan.due_at.isoformat() if plan.due_at else ""})
    ctx.store.set_fields(item.id, draft=draft)
    status = "needs_human" if reasons else "pending_review"
    item = ctx.store.transition(item.id, status, "agent",
                                {"quote_id": quote.quote_id, "n": n, "late": plan.late,
                                 "reasons": reasons})
    qx.insert_chase(ctx.store, quote.quote_id, n, item_id=item.id, late=plan.late,
                    at=ho.iso(ctx.now), due_at=plan.due_at.isoformat() if plan.due_at else "")
    ctx.stats["drafted"] += 1
    ctx.stats["late"] += 1 if plan.late else 0
    ctx.stats["needs_human"] += 1 if reasons else 0
    ctx.note(f"{quote.quote_id}: chase {n} drafted ({status})" + (f", {'; '.join(reasons)}" if reasons else ""))
    return item


# --------------------------------------------------------------------------
# 6. the live send (only after a person approved)
# --------------------------------------------------------------------------
def fresh_stop(ctx: Context, quote: ce.Quote) -> ce.StopResult | None:
    """Every stop check again, right before a send, with a fresh read of the mailbox."""
    answered = scan_replies(ctx, [quote]) if quote.status == "open" else {}
    current = qx.get_quote(ctx.store, quote.quote_id) or quote
    if current.status != "open":
        return ce.StopResult(current.status, f"the quote is {current.status}")
    booked = bool(has_booked(ctx, current))
    dnc = qx.matches_dnc(current.guest_email, ctx.dnc) or qx.is_suppressed(ctx.store, current.guest_email)
    return ce.stop_check(current, ctx.now, ctx.cfg, ctx.tz, qx.chase_rows(ctx.store, quote.quote_id),
                         replied=quote.quote_id in answered, booked=booked, do_not_contact=dnc)


def send_approved(ctx: Context) -> int:
    """Send approved chases. Live mode only; shadow mode records approvals and sends nothing."""
    if not ctx.settings.is_live:
        return 0
    sent = 0
    candidates = ctx.store.list_items(status=["approved", "edited"], kind="chase", limit=50)
    for item in candidates:
        link = qx.chase_for_item(ctx.store, item.id)
        quote = qx.get_quote(ctx.store, link[0]) if link else None
        if quote is None:
            continue
        stop = fresh_stop(ctx, quote)
        if stop is not None:
            ctx.store.transition(item.id, "rejected", "agent",
                                 {"reason": "guest replied before the chase went out"
                                  if stop.status == "replied" else f"stopped: {stop.reason}"})
            current = qx.get_quote(ctx.store, quote.quote_id)
            if current is not None and current.status == "open":
                apply_stop(ctx, current, stop)
    for item in ctx.store.claim_for_send(limit=20):
        link = qx.chase_for_item(ctx.store, item.id)
        quote = qx.get_quote(ctx.store, link[0]) if link else None
        if quote is None or quote.status != "open":
            ctx.store.transition(item.id, "approved", "agent", {"held": "quote changed while claiming"})
            continue
        draft = item.draft or {}
        try:
            reader = ctx.reader_for(draft.get("mailbox", ""))
            result = reader.adapter.send(draft["to"], draft["subject"], draft["body"],
                                         reply_to_message_id=draft.get("in_reply_to") or None,
                                         item=item)
        except Exception as exc:  # noqa: BLE001 - one bad send never stops the batch
            from core.review import WriteBlocked
            if isinstance(exc, WriteBlocked):
                ctx.store.transition(item.id, "approved", "agent", {"blocked": str(exc)[:200]})
            else:
                ctx.store.mark_send_failed(item.id, str(exc))
                ctx.note(f"{quote.quote_id}: send failed ({str(exc).splitlines()[0][:100]})")
            continue
        message_id = str(result.get("message_id") or "")
        ctx.store.mark_sent(item.id, message_id)
        qx.stamp_chase(ctx.store, link[0], link[1], "sent_at", ho.iso(ctx.now))
        write_quote_status(ctx, quote.quote_id)
        ho.register_thread(message_id, ho.AGENT_CODE, item.id, quote.quote_id)
        ctx.stats["sent"] += 1
        sent += 1
        ctx.note(f"{quote.quote_id}: chase {link[1]} sent")
    return sent
