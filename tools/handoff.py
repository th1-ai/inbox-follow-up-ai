"""tools/handoff.py - the `inbox-handoff/1` contract (specs/inbox-follow-up-ai.md, section 12).

The same module, with the same public functions, ships in all 9 repos of the Inbox
Engine pack. A shared folder is the only thing the agents have in common:

    inbox-handoff/
      CONTRACT                 one line: inbox-handoff/1
      router.heartbeat.json    written by the router
      agents/<code>.heartbeat.json
      tmp/                     staging for atomic writes
      claims/<dedup_key>.json  who owns one email (exclusive create)
      threads/<thread_key>.json  a Message-ID we sent, and which agent sent it
      queue/<code>/  claimed/<code>/  done/<code>/<date>/  returned/  human/
      quotes/<quote_id>.json   a quote approved for a guest (this agent reads these)
      attachments/<dedup_key>/<filename>

Public functions (same names in every repo):

    dedup_key(msg, mailbox_address)        resolve_intake(settings)
    write_heartbeat(code)                  claim_email(dedup_key, owner, handoff_id)
    claim_next(code)                       finish(handoff, result)
    return_to_router(handoff, reason)      register_thread(message_id, agent, item_id, quote_id)
    write_quote(quote)                     read_quotes(status="open")
    update_quote(quote_id, **fields)

Call `bind(settings)` once per tool run. Every write is atomic (tmp/ then os.replace),
every claim is exclusive (O_EXCL or rename), and nothing is written on `--dry-run`.
This agent writes only `status`, `chases` and `updated_at` into a quote file.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

CONTRACT = "inbox-handoff/1"
AGENT_CODE = "follow_up"
SLUG = "inbox-follow-up-ai"
AGENT_VERSION = "0.1.0"
#: the only keys this agent may change in a quote file (the quote's own agent owns the rest)
QUOTE_WRITE_KEYS = frozenset({"status", "chases", "updated_at"})
QUOTE_STATUSES = ("open", "replied", "booked", "declined", "expired", "closed")
MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024

_SETTINGS: Any = None
_NOW: datetime | None = None
LAST_CLAIM_OWNER = ""


class HandoffError(RuntimeError):
    """A readable, one-line problem with the shared folder."""


# --------------------------------------------------------------------------
# the `result` object (spec 12.5). This block is byte-identical in all 9 repos.
# --------------------------------------------------------------------------
RESULT_KEYS = ("outcome", "by", "item_id", "review_status", "summary", "quote_id", "at")
OUTCOMES = ("drafted", "sent", "needs_human", "skipped", "failed")


def normalize_result(result: dict | None, by: str, at: str) -> dict:
    """Every key of spec 12.5 present; `item_id` is the core.store id as a string ("" = none).

    Unknown extra keys are kept. `at` is the time of this result.
    """
    out = {"outcome": "drafted", "by": by, "item_id": "", "review_status": "",
           "summary": "", "quote_id": "", **dict(result or {})}
    out["by"] = str(out.get("by") or by)
    out["item_id"] = "" if out.get("item_id") is None else str(out["item_id"])
    out["review_status"] = str(out.get("review_status") or "")
    out["summary"] = str(out.get("summary") or "")
    out["quote_id"] = str(out.get("quote_id") or "")
    out["at"] = at
    return out


def returned_result(reason: str, by: str, at: str) -> dict:
    """The `result` of a returned file: outcome `skipped`, the reason in `summary`."""
    return normalize_result({"outcome": "skipped", "review_status": "skipped",
                             "summary": reason[:300]}, by, at)


def forced_dir(settings: Any) -> str:
    """`INBOX_HANDOFF_DIR` from the environment wins over `handoff.dir`; ignored in `make demo`."""
    if getattr(settings, "demo", False):
        return ""
    return os.environ.get("INBOX_HANDOFF_DIR", "").strip()


@dataclass
class Handoff:
    """One handoff file the agent has claimed. `data` is the whole JSON object."""

    data: dict
    path: Path
    dry: bool = False

    @property
    def handoff_id(self) -> str:
        return str(self.data.get("handoff_id", ""))

    @property
    def dedup_key(self) -> str:
        return str(self.data.get("dedup_key", ""))

    @property
    def email(self) -> dict:
        return self.data.get("email") or {}

    @property
    def route(self) -> dict:
        return self.data.get("route") or {}

    @property
    def mailbox(self) -> dict:
        return self.data.get("mailbox") or {}


# --------------------------------------------------------------------------
# binding, time, paths
# --------------------------------------------------------------------------
def bind(settings: Any, now: datetime | None = None) -> None:
    """Tell the module which Settings to use (and, in tests, what time it is)."""
    global _SETTINGS, _NOW
    _SETTINGS, _NOW = settings, now


def _settings() -> Any:
    global _SETTINGS
    if _SETTINGS is None:
        from core.config import load_settings
        _SETTINGS = load_settings()
    return _SETTINGS


def _now() -> datetime:
    return _NOW or datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime | None:
    """Parse an ISO-8601 string (with Z or an offset) to an aware UTC datetime."""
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


def _cfg(path: str, default: Any = None) -> Any:
    return _settings().agent_get(path, default)


def _dry() -> bool:
    return bool(getattr(_settings(), "dry_run", False))


def handoff_dir() -> Path:
    """The shared folder. `INBOX_HANDOFF_DIR` wins, then `handoff.dir` (relative = from the repo root)."""
    raw = os.environ.get("INBOX_HANDOFF_DIR") or str(_cfg("handoff.dir", "../inbox-handoff"))
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path(_settings().root) / path
    return path


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def contract_ok(root: Path | None = None) -> bool:
    root = root or handoff_dir()
    try:
        return (root / "CONTRACT").read_text(encoding="utf-8").strip() == CONTRACT
    except OSError:
        return False


def shared_folder_present() -> bool:
    """True when a shared folder with the right CONTRACT file exists."""
    return contract_ok()


def _atomic_write(path: Path, data: dict) -> None:
    """Write JSON to tmp/ then os.replace into place. Readers never see half a file."""
    root = handoff_dir()
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"{path.name}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _log(level: str, message: str, **fields: Any) -> None:
    try:
        from core.log import get_logger
        getattr(get_logger("handoff"), level)(message, **fields)
    except Exception:  # noqa: BLE001 - logging must never break the contract code
        pass


# --------------------------------------------------------------------------
# keys (section 12.4)
# --------------------------------------------------------------------------
def _strip_id(value: str) -> str:
    return str(value or "").strip().strip("<>").strip().lower()


def dedup_key(msg: Any, mailbox_address: str) -> str:
    """First 16 hex chars of sha256(lower(mailbox) + LF + lower(message id without < >)).

    With an empty Message-ID header: sha256(lower(from) + LF + subject + LF +
    received_at + LF + body_text[:500]).
    """
    def pick(*names: str) -> str:
        for name in names:
            value = msg.get(name) if isinstance(msg, dict) else getattr(msg, name, "")
            if value:
                return str(value)
        return ""
    message_id = _strip_id(pick("message_id_header", "message_id"))
    if message_id:
        raw = f"{str(mailbox_address or '').lower()}\n{message_id}"
    else:
        raw = "\n".join([pick("from_email").lower(), pick("subject"), pick("received_at"),
                         pick("body_text")[:500]])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def thread_key(message_id: str) -> str:
    return hashlib.sha256(_strip_id(message_id).encode("utf-8")).hexdigest()[:16]


def handoff_id_for(key: str, hop: int = 1) -> str:
    return f"ho_{key}_{hop}"


# --------------------------------------------------------------------------
# intake mode (section 12.1)
# --------------------------------------------------------------------------
def intake_decision() -> tuple[str, str]:
    """Return `(mode, note)` for this pass. `mode` is "handoff" or "imap".

    `auto` picks handoff when `<dir>/CONTRACT` reads `inbox-handoff/1` and the
    router heartbeat is younger than `handoff.router_stale_minutes`; else imap.
    An explicit `handoff` with no folder raises the one-line HandoffError.
    """
    configured = str(_cfg("intake.mode", "auto") or "auto").lower()
    if configured not in ("auto", "handoff", "imap"):
        raise HandoffError(f"intake.mode is '{configured}': use auto, handoff or imap")
    root = handoff_dir()
    shown = _cfg("handoff.dir", "../inbox-handoff")
    if configured == "imap":
        return "imap", "intake: imap (intake.mode is imap)"
    if configured == "handoff":
        if not root.is_dir():
            raise HandoffError(f"handoff folder {shown} not found: run inbox-router-ai "
                               "setup or set intake.mode: imap")
        return "handoff", "intake: handoff (intake.mode is handoff)"
    # auto
    if not contract_ok(root):
        return "imap", f"intake: imap (no {CONTRACT} folder at {shown})"
    beat = _read_json(root / "router.heartbeat.json") or {}
    seen = parse_iso(str(beat.get("at", "")))
    stale = int(_cfg("handoff.router_stale_minutes", 15) or 15)
    if seen is None:
        return "imap", "intake: imap (router has not written a heartbeat)"
    age = (_now() - seen).total_seconds() / 60
    if age > stale:
        return "imap", f"intake: imap (router last seen {int(age)} min ago, limit {stale})"
    return "handoff", f"intake: handoff (router seen {int(max(age, 0))} min ago)"


def resolve_intake(settings: Any = None) -> str:
    """`"handoff"` or `"imap"`, per the rules in intake_decision()."""
    if settings is not None:
        bind(settings, _NOW)
    return intake_decision()[0]


# --------------------------------------------------------------------------
# heartbeat, claims, threads
# --------------------------------------------------------------------------
def write_heartbeat(code: str = AGENT_CODE) -> Path | None:
    """`agents/<code>.heartbeat.json`. Skipped on --dry-run and when there is no shared folder."""
    if _dry() or not shared_folder_present():
        return None
    path = handoff_dir() / "agents" / f"{code}.heartbeat.json"
    _atomic_write(path, {"at": iso(_now()), "slug": SLUG, "version": AGENT_VERSION,
                         "mode": _settings().mode})
    return path


def claim_owner(key: str) -> str:
    """Who owns the claim on this email, or "" when nobody does."""
    data = _read_json(handoff_dir() / "claims" / f"{key}.json") if shared_folder_present() else None
    return str((data or {}).get("owner", ""))


def claim_email(dedup_key: str, owner: str, handoff_id: str = "") -> bool:  # noqa: F811
    """Take the exclusive claim on one email. False when another owner holds it.

    No shared folder means nobody to coordinate with: True, and nothing is written.
    On --dry-run nothing is created; the answer says whether the claim would succeed.
    """
    global LAST_CLAIM_OWNER
    LAST_CLAIM_OWNER = ""
    if not shared_folder_present():
        return True
    path = handoff_dir() / "claims" / f"{dedup_key}.json"
    existing = _read_json(path)
    if existing is not None:
        LAST_CLAIM_OWNER = str(existing.get("owner", ""))
        return LAST_CLAIM_OWNER == owner
    if _dry():
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"dedup_key": dedup_key, "owner": owner, "handoff_id": handoff_id,
                       "at": iso(_now())}, ensure_ascii=False, indent=2)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        LAST_CLAIM_OWNER = str((_read_json(path) or {}).get("owner", ""))
        return LAST_CLAIM_OWNER == owner
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    return True


def register_thread(message_id: str, agent: str, item_id: str, quote_id: str) -> Path | None:
    """Record a Message-ID we really sent, so the router can send replies back to us."""
    if _dry() or not shared_folder_present() or not message_id:
        return None
    path = handoff_dir() / "threads" / f"{thread_key(message_id)}.json"
    _atomic_write(path, {"message_id": message_id, "agent": agent, "item_id": item_id,
                         "quote_id": quote_id, "at": iso(_now())})
    return path


# --------------------------------------------------------------------------
# the queue: claim, finish, return (sections 12.5 and 12.6)
# --------------------------------------------------------------------------
def claim_next(code: str = AGENT_CODE, limit: int = 50) -> list[Handoff]:
    """Claim queued files by renaming them into `claimed/<code>/`. Silent when another process won."""
    if not shared_folder_present():
        return []
    root = handoff_dir()
    queue = root / "queue" / code
    if not queue.is_dir():
        return []
    out: list[Handoff] = []
    for src in sorted(queue.glob("*.json")):
        if len(out) >= limit:
            break
        data = _read_json(src)
        if data is None:
            continue
        if data.get("contract") != CONTRACT:
            _log("warn", "handoff file has another contract, left untouched",
                 file=src.name, contract=str(data.get("contract")))
            continue
        expires = parse_iso(str(data.get("expires_at", "")))
        if expires is not None and expires < _now():
            continue  # the router moves it to human/; not ours to take
        if _dry():
            out.append(Handoff(data=data, path=src, dry=True))
            continue
        dest = root / "claimed" / code / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(src, dest)
        except FileNotFoundError:
            continue  # another process took it
        data["status"] = "claimed"
        data["updated_at"] = iso(_now())
        data.setdefault("history", []).append(
            {"at": iso(_now()), "by": SLUG, "status": "claimed", "note": "claimed"})
        _atomic_write(dest, data)
        out.append(Handoff(data=data, path=dest))
    return out


def _local_date() -> str:
    try:
        from zoneinfo import ZoneInfo
        return _now().astimezone(ZoneInfo(_settings().hotel.timezone)).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001 - bad timezone name: fall back to UTC
        return _now().strftime("%Y-%m-%d")


def find_done(handoff_id: str, code: str = AGENT_CODE) -> Path | None:
    base = handoff_dir() / "done" / code
    if not base.is_dir():
        return None
    for path in sorted(base.glob(f"*/{handoff_id}.json")):
        return path
    return None


def finish(handoff: Handoff, result: dict) -> Path | None:
    """Write the done file (or rewrite it when the team decides later). Newest result wins."""
    if _dry() or handoff.dry:
        return None
    data = handoff.data
    stamp = iso(_now())
    result = normalize_result({**result, "by": SLUG}, SLUG, str(result.get("at") or stamp))
    data["result"] = result
    data["status"] = "done"
    data["updated_at"] = stamp
    data.setdefault("history", []).append(
        {"at": stamp, "by": SLUG, "status": "done",
         "note": f"{result.get('outcome', '')}: {result.get('summary', '')}"[:200]})
    existing = find_done(handoff.handoff_id)
    dest = existing or (handoff_dir() / "done" / AGENT_CODE / _local_date()
                        / f"{handoff.handoff_id}.json")
    _atomic_write(dest, data)
    if handoff.path != dest and handoff.path.exists() and "claimed" in handoff.path.parts:
        try:
            handoff.path.unlink()
        except FileNotFoundError:
            pass
    handoff.path = dest
    return dest


def return_to_router(handoff: Handoff, reason: str) -> Path | None:
    """Not mine, or cannot do: write `returned/<id>.json` for the router to re-route."""
    if _dry() or handoff.dry:
        return None
    data = handoff.data
    stamp = iso(_now())
    route = data.setdefault("route", {})
    tried = list(route.get("tried_agents") or [])
    if AGENT_CODE not in tried:
        tried.append(AGENT_CODE)
    route["tried_agents"] = tried
    data["result"] = returned_result(reason, SLUG, stamp)
    data["status"] = "returned"
    data["updated_at"] = stamp
    data.setdefault("history", []).append(
        {"at": stamp, "by": SLUG, "status": "returned", "note": reason[:200]})
    dest = handoff_dir() / "returned" / f"{handoff.handoff_id}.json"
    _atomic_write(dest, data)
    if handoff.path.exists() and "claimed" in handoff.path.parts:
        try:
            handoff.path.unlink()
        except FileNotFoundError:
            pass
    handoff.path = dest
    return dest


# --------------------------------------------------------------------------
# quotes (section 12.7)
# --------------------------------------------------------------------------
def _quote_path(quote_id: str) -> Path:
    if not re.fullmatch(r"Q-[A-Z]{3}-\d{8}-\d{4}", quote_id or ""):
        raise ValueError(f"bad quote id {quote_id!r}: expected Q-<CODE>-<YYYYMMDD>-<NNNN>")
    return handoff_dir() / "quotes" / f"{quote_id}.json"


def write_quote(quote: dict) -> Path | None:
    """Write a whole quote file. The quote-writing agents (enquiry, groups, events) use this."""
    if _dry():
        return None
    body = {"contract": CONTRACT, **quote}
    body.setdefault("status", "open")
    body.setdefault("chases", [])
    body["updated_at"] = body.get("updated_at") or iso(_now())
    path = _quote_path(str(body.get("quote_id", "")))
    _atomic_write(path, body)
    return path


def read_quotes(status: str | None = "open") -> list[dict]:
    """Every readable quote file, optionally only one `status`. Another contract is skipped with a warning."""
    folder = handoff_dir() / "quotes"
    if not folder.is_dir():
        return []
    out = []
    for path in sorted(folder.glob("*.json")):
        data = _read_json(path)
        if data is None:
            continue
        if data.get("contract") != CONTRACT:
            _log("warn", "quote file has another contract, left untouched", file=path.name)
            continue
        if status is None or data.get("status") == status:
            out.append(data)
    return out


def update_quote(quote_id: str, **fields: Any) -> dict | None:
    """Merge `status`, `chases` and `updated_at` into a quote file. Any other key raises ValueError."""
    bad = sorted(set(fields) - QUOTE_WRITE_KEYS)
    if bad:
        raise ValueError(f"{SLUG} may only write {', '.join(sorted(QUOTE_WRITE_KEYS))} "
                         f"to a quote file (refused: {', '.join(bad)})")
    if "status" in fields and fields["status"] not in QUOTE_STATUSES:
        raise ValueError(f"unknown quote status {fields['status']!r}")
    path = _quote_path(quote_id)
    data = _read_json(path)
    if data is None:
        return None
    if data.get("contract") != CONTRACT:
        _log("warn", "quote file has another contract, left untouched", file=path.name)
        return None
    if _dry():
        return {**data, **fields}
    data.update(fields)
    data["updated_at"] = fields.get("updated_at") or iso(_now())
    _atomic_write(path, data)
    return data


# --------------------------------------------------------------------------
# shared prefilter (section 12.8)
# --------------------------------------------------------------------------
_AUTO_SUBJECT = re.compile(
    r"^\s*(auto(matic)?[ -]?reply|out of office|undeliverable|delivery status notification"
    r"|mail delivery failed)", re.I)


def message_headers(msg: Any) -> dict[str, str]:
    """Lower-case header map from `msg.extra["headers"]` (empty when the adapter has none)."""
    extra = msg.get("extra") if isinstance(msg, dict) else getattr(msg, "extra", None)
    raw = (extra or {}).get("headers") if isinstance(extra, dict) else None
    return {str(k).lower(): str(v or "") for k, v in (raw or {}).items()}


def prefilter(msg: Any, own_addresses: list[str] | tuple[str, ...] = (),
              ota_domains: list[str] | tuple[str, ...] = (), thread_match: bool = False) -> str:
    """The shared prefilter. Returns "" to keep the mail, or the reason to ignore it.

    Order (12.8): auto mail, our own mail, newsletters.
    """
    def field_of(name: str) -> str:
        value = msg.get(name) if isinstance(msg, dict) else getattr(msg, name, "")
        return str(value or "")
    sender = field_of("from_email").lower()
    domain = sender.rsplit("@", 1)[-1]
    h = message_headers(msg)
    is_ota = domain in {d.lower() for d in ota_domains}
    auto = h.get("auto-submitted", "").strip().lower()
    if not is_ota:
        if auto not in ("", "no"):
            return "auto mail (Auto-Submitted)"
        if h.get("x-autoreply") or h.get("x-autorespond"):
            return "auto mail (X-Autoreply)"
        if h.get("precedence", "").strip().lower() in ("bulk", "junk", "list"):
            return "auto mail (Precedence)"
        if _AUTO_SUBJECT.search(field_of("subject")):
            return "auto mail (subject)"
    if sender and sender in {a.lower() for a in own_addresses if a}:
        return "our own mail"
    if h.get("list-unsubscribe") and not thread_match:
        return "newsletter (List-Unsubscribe)"
    return ""
