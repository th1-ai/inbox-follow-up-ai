"""tools/mailreader.py - read-only mailbox access for reply detection.

This module never writes to a mailbox: no mark-as-read, no move, no delete. It uses
only what core gives it (`fetch_unread`, `fetch_thread`, `ImapEmail.for_mailbox`),
turns each message into an `Inbound`, and says which open quote (if any) the
message belongs to.

An email counts as a guest answer when it is not machine mail (section 12.8
prefilter) and one of these holds:

1. its `In-Reply-To` / `References` header holds the quote's `sent_message_id`;
2. its subject or body holds the `[quote_id]` token;
3. it comes from the quote's `guest_email`, received after the quote was sent.

Rules 1 and 2 name one quote. Rule 3 names every open quote of that guest.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from chase_engine import Quote, to_dt
from handoff import dedup_key, prefilter

QUOTE_TOKEN = re.compile(r"\[(Q-[A-Z]{3}-\d{8}-\d{4})\]")


@dataclass
class Inbound:
    """One guest email, however it arrived (IMAP scan or handoff file)."""

    dedup_key: str
    mailbox_address: str
    message_id: str = ""
    in_reply_to: str = ""
    references: str = ""
    from_email: str = ""
    from_name: str = ""
    subject: str = ""
    body_text: str = ""
    received_at: str = ""
    headers: dict = field(default_factory=dict)
    source: str = "imap"

    @property
    def fixture_id(self) -> str:
        """Stable id for mock answers and interactive prompts: the Message-ID local part."""
        local = self.message_id.strip().strip("<>").split("@", 1)[0]
        return re.sub(r"[^A-Za-z0-9_-]+", "-", local) or self.dedup_key

    def as_msg(self) -> dict:
        """The dict shape `handoff.prefilter` reads."""
        return {"from_email": self.from_email, "subject": self.subject,
                "extra": {"headers": self.headers}}


@dataclass
class MailboxReader:
    name: str
    address: str
    adapter: Any


def _strip(value: str) -> str:
    return str(value or "").strip().strip("<>").lower()


def inbound_from_message(msg: Any, mailbox_address: str, source: str = "imap") -> Inbound:
    extra = getattr(msg, "extra", None) or {}
    headers = dict(extra.get("headers") or {})
    return Inbound(
        dedup_key=dedup_key(msg, mailbox_address), mailbox_address=mailbox_address.lower(),
        message_id=str(msg.message_id_header or ""),
        in_reply_to=str(getattr(msg, "in_reply_to", "") or extra.get("in_reply_to") or ""),
        references=str(msg.references or ""), from_email=str(msg.from_email or "").lower(),
        from_name=str(msg.from_name or ""), subject=str(msg.subject or ""),
        body_text=str(msg.body_text or ""), received_at=str(msg.received_at or ""),
        headers=headers, source=source)


def inbound_from_handoff(handoff: Any) -> Inbound:
    email = handoff.email
    mailbox = handoff.mailbox
    return Inbound(
        dedup_key=handoff.dedup_key, mailbox_address=str(mailbox.get("address", "")).lower(),
        message_id=str(email.get("message_id_header", "")),
        in_reply_to=str(email.get("in_reply_to", "")),
        references=str(email.get("references", "")),
        from_email=str(email.get("from_email", "")).lower(),
        from_name=str(email.get("from_name", "")), subject=str(email.get("subject", "")),
        body_text=str(email.get("body_text", "")), received_at=str(email.get("received_at", "")),
        headers={"Auto-Submitted": "auto-replied"} if email.get("auto_submitted") else {},
        source="handoff")


def build_mailboxes(settings: Any) -> list[MailboxReader]:
    """One reader per mailbox in `agent.yaml: mailboxes:`. With a non-IMAP adapter, one reader."""
    from core.adapters import get_email
    cfg = settings.systems.email
    listed = settings.agent_get("mailboxes", []) or []
    default_addr = str(cfg.get("mailbox", "") or settings.hotel.email or "").lower()
    if cfg.adapter == "imap" and listed:
        from core.adapters.email_imap import ImapEmail
        readers = []
        for entry in listed:
            address = str(entry.get("address", "")).lower()
            readers.append(MailboxReader(
                name=str(entry.get("name", address)), address=address,
                adapter=ImapEmail.for_mailbox(settings, env_prefix=str(entry.get("env_prefix", "")),
                                              name=str(entry.get("name", "")), address=address)))
        return readers
    adapter = get_email(settings)
    return [MailboxReader(name="default", address=str(getattr(adapter, "address", "") or default_addr).lower() or default_addr,
                          adapter=adapter)]


def own_addresses(settings: Any, readers: list[MailboxReader]) -> list[str]:
    found = {r.address for r in readers if r.address}
    for extra in (settings.hotel.email, settings.systems.email.get("mailbox", "")):
        if extra:
            found.add(str(extra).lower())
    for entry in settings.agent_get("mailboxes", []) or []:
        if entry.get("address"):
            found.add(str(entry["address"]).lower())
    return sorted(found)


def collect_inbound(readers: list[MailboxReader], quotes: list[Quote], *,
                    limit: int = 200, thread_lookup: bool = True) -> list[Inbound]:
    """Fetch candidate guest mail from every mailbox, read-only. De-duplicated by dedup_key."""
    seen: dict[str, Inbound] = {}
    sent_days = [d for d in (to_dt(q.sent_at) for q in quotes) if d is not None]
    since = min(sent_days).strftime("%Y-%m-%d") if sent_days else None
    for reader in readers:
        messages = list(reader.adapter.fetch_unread(since=since, limit=limit))
        if thread_lookup:
            for q in quotes:
                if q.sent_message_id:
                    messages += list(reader.adapter.fetch_thread(q.sent_message_id))
        for msg in messages:
            inb = inbound_from_message(msg, reader.address)
            seen.setdefault(inb.dedup_key, inb)
    return list(seen.values())


def match_quotes(inb: Inbound, quotes: list[Quote]) -> tuple[list[Quote], bool]:
    """Which open quotes this email answers. Returns `(quotes, matched_by_thread_or_token)`."""
    refs = " ".join([inb.in_reply_to, inb.references]).lower()
    token_ids = set(QUOTE_TOKEN.findall(inb.subject + "\n" + inb.body_text))
    specific = []
    for q in quotes:
        by_ref = bool(q.sent_message_id) and _strip(q.sent_message_id) in refs
        if by_ref or q.quote_id in token_ids:
            specific.append(q)
    if specific:
        return specific, True
    got_at = to_dt(inb.received_at)
    out = []
    for q in quotes:
        if not q.guest_email or inb.from_email != q.guest_email.lower():
            continue
        sent = to_dt(q.sent_at)
        if got_at is not None and sent is not None and got_at < sent:
            continue
        out.append(q)
    return out, False


def guest_answers(inbound: list[Inbound], quotes: list[Quote], own: list[str]
                  ) -> list[tuple[Inbound, list[Quote]]]:
    """Pair each human email with the open quotes it answers. Machine and own mail are dropped."""
    out = []
    for inb in inbound:
        matched, strong = match_quotes(inb, quotes)
        if not matched:
            continue
        if prefilter(inb.as_msg(), own, (), thread_match=strong):
            continue
        out.append((inb, matched))
    return out


def sent_folder_quotes(readers: list[MailboxReader], folder: str, limit: int = 200) -> list[dict]:
    """Standalone only: build quote rows from Sent mail whose subject holds a `[Q-...]` token.

    Core reads only what the mailbox marks unread, so this sees Sent mail the mailbox
    shows as unread. It is off by default; open_quotes.csv is the reliable source.
    """
    from quotes import quote_from_dict
    rows: list[dict] = []
    for reader in readers:
        for msg in reader.adapter.fetch_unread(folder=folder, limit=limit):
            m = QUOTE_TOKEN.search(str(msg.subject or ""))
            recipients = [a.lower() for a in msg.to if a and a.lower() != reader.address]
            if not m or not recipients:
                continue
            rows.append({**quote_from_dict({
                "quote_id": m.group(1), "guest_email": recipients[0],
                "mailbox_address": reader.address, "sent_message_id": msg.message_id_header,
                "subject": msg.subject, "sent_at": msg.received_at,
                "summary": "found in the Sent folder"}), "source": "sent-folder"})
    return rows
