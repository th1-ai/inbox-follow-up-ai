# Connecting your systems

Every connector in this repo is one of three things, and the table says which.
We will not tell you an integration exists when it does not.

| Badge | Means |
|---|---|
| **built** | Written against the real API and tested against it. |
| **universal** | Works with any system through a common protocol: IMAP/SMTP, CSV, a webhook. |
| **stub** | Interface only. Calling it raises a clear error with a recipe for adding it. |

Check what is actually working on your machine at any time:

```bash
make doctor
```

## Status for this agent

Inbox Follow-up AI needs four things: your quotes, your mailbox (to see who answered),
your PMS (to see who booked) and a model. Everything else is not used.

| System | Adapter | Status | Used for |
|---|---|---|---|
| Quotes | shared folder `inbox-handoff/` | universal (local files) | `quotes/*.json` from the quote-writing agents |
| Quotes | `data/imports/open_quotes.csv` | universal | standalone hotels, see `workflows/20-quotes-csv.md` |
| Email | `imap` (IMAP read + SMTP send) | **universal**: works with any provider | read-only reply check; the send in live mode |
| Email | `gmail` | stub for this agent | core carries the adapter; it has not been exercised with this agent |
| Email | `mock` | universal | `make demo` and the tests |
| PMS | `csv` (`reservations.csv`, optional `rates.csv`) | **universal**: works with any PMS | booked check, optional availability check |
| PMS | `cloudbeds`, `cli` | stub for this agent | core carries them; not exercised with this agent |
| PMS | `mock` | universal | `make demo` and the tests |
| Messaging, sheets, POS, accounting, payments, ... | any | stub or unused | not used by this agent |

Check what works on your machine at any time:

```bash
make doctor
```

### Quotes - the shared folder

`intake.mode: auto` (default) uses the folder `handoff.dir` when `<dir>/CONTRACT` reads `inbox-handoff/1`
and the router heartbeat is younger than `handoff.router_stale_minutes`. Otherwise it reads the CSV file.
Set `intake.mode: handoff` to read only the folder, or `imap` to read only the CSV file.
The agent writes only `status`, `chases` and `updated_at` into a quote file.

### Email - `systems.email.adapter`

The agent never marks mail as read, never moves it and never deletes it (it reads with `BODY.PEEK`, in a read-only
select). It reads the inbox for answers, and sends only an approved chase in live mode, from the mailbox the quote came from.

**`imap`.** In `.env`:

```
EMAIL_ADDRESS=reservations@example.com
EMAIL_PASSWORD=            # an APP password, never your login password
IMAP_HOST=imap.example.com
SMTP_HOST=smtp.example.com
SMTP_PORT=587              # 587 STARTTLS, 465 implicit TLS
```

Several mailboxes: list them under `mailboxes:` in `config/agent.yaml`. A mailbox with `env_prefix: "SALES_"`
reads `SALES_EMAIL_PASSWORD`, `SALES_IMAP_HOST`, `SALES_SMTP_HOST` and so on, and never falls back to the plain
variables. An empty prefix uses the plain ones. `make doctor` pings every mailbox.

Google, Microsoft and Fastmail all issue app-specific passwords. Two-factor stays on, and you can revoke the
password without touching the account.

**`gmail`** (stub for this agent: untested here, so try it in shadow mode first). Google Cloud Console: enable the Gmail API, create an OAuth client of type **Desktop app**, save the
JSON to `credentials.json`, run `make doctor` once. Scopes: `gmail.readonly`, `gmail.send`, `gmail.modify`.

### PMS - `systems.pms.adapter`

**`csv`.** Drop an export in `data/imports/reservations.csv`:
`id, status, check_in, check_out, room_type_id, guest_email, guest_first_name, guest_last_name, created_at`
(`created_at` is optional; with it, a booking made before the quote does not count as booked). The optional
`rates.csv` (`date, room_type_id, price, currency, available, closed`) feeds the availability check.
Headers are matched loosely. The agent never writes to your PMS.

**A limit you should know.** The shared mail code lists only mail the mailbox shows as unread, plus a thread
search on the `References` header. So a guest answer is found when it is still unread, or when it carries the
quote email's `Message-ID` in `References` (every normal reply does). An answer that the team already opened,
and that has neither, can be missed until the quote status changes. Two ways to be safe: keep replies unread
until a pass has run, or close the quote with `python3 tools/review.py close <quote_id>`. In shared-folder mode
the router also sets a quote to `replied` when it sees an answer. The same limit applies to
`follow_up.scan_sent_folder`: only unread Sent mail is seen, so the CSV file is the reliable source.

### Everything else

`pos`, `accounting`, `reviews`, `calendar`, `payments`, `procurement` and `locks`
are **stubs**: the interface exists, nothing is implemented. Calling one raises an
error that tells you exactly this. If your agent needs one, use the recipe below.

## Implement your own

<a id="implement-your-own"></a>

The interface is small on purpose, and your Claude Code session can do this with
you in an afternoon. Open `claude` in this folder and paste:

> Read `docs/integrations.md#implement-your-own` and `core/adapters/base.py`.
> I need a PMS adapter for **<your system>**. Its API docs are at **<url>** and
> I have credentials in `.env` as `<VAR names>`. Copy `core/adapters/pms_csv.py`
> as the shape, implement `ping`, `capabilities` and the read methods first,
> register it in `core/adapters/__init__.py`, and stop before the write methods
> so I can check the reads with `make doctor`.

### The five steps

**1. Copy the closest existing adapter.**
`core/adapters/pms_csv.py` for a PMS, `email_imap.py` for a mailbox,
`messaging_webhook.py` for a chat channel. They are short and heavily commented.

**2. Implement `ping()` and `capabilities()` first.**

```python
def ping(self) -> HealthCheck:
    """Never raises. Returns ok=False with a fix_hint a hotel can act on."""

def capabilities(self) -> set[str]:
    """The method names that actually do something on this adapter."""
```

`make doctor` reads both. Getting them right first means the rest of the work has
a feedback loop.

**3. Implement the reads.** Map the vendor's fields onto the dataclasses in
`core/adapters/base.py` (`Reservation`, `Guest`, `RoomType`, `RateRow`,
`EmailMessage`, `ChatMessage`). Put anything you do not map into `.extra` rather
than dropping it. Dates are ISO `YYYY-MM-DD`. Money is a float in the hotel's
currency.

**4. Implement the writes, each with the guard.**

```python
from core.adapters.base import guarded_write

@guarded_write("pms_write")
def add_note(self, reservation_id: str, text: str) -> dict:
    ...
```

The decorator is not optional. Without it your adapter can write while the agent
is in shadow mode, which defeats the entire safety model. The action name should
be one of the values in `review.require_approval_for`.

**5. Register it.** One line in `core/adapters/__init__.py`:

```python
REGISTRY["pms"]["yoursystem"] = "core.adapters.pms_yoursystem:YourSystemPMS"
```

Then set `systems.pms.adapter: yoursystem` in `config/hotel.yaml` and run
`make doctor`.

### Rules that matter

- **`ping()` never raises.** It returns `HealthCheck(ok=False, ...)` with a hint.
  A broken adapter must still produce a readable doctor table.
- **Every write is decorated.** No exceptions.
- **Rate limits belong in the adapter.** Use `core/adapters/_http.py:RateLimiter`.
  Retry 429 and 5xx with backoff; never retry a 4xx.
- **Never log a credential.** `core/log.py` masks anything whose key looks like a
  secret, but do not rely on it.
- **Redact on ingestion.** Any guest-written text goes through
  `core.redact.redact()` before it is stored or shown to a model.
- **Write a test.** Copy `tests/test_core_adapters_mock_csv.py`. It should run
  with no network: feed your parser a fixture, check the dataclass that comes out.

### `core/` is shared

`core/` is identical in all 28 agents in this family. If you change something in
`core/`, keep it generic - a hotel-specific tweak belongs in `tools/` or in your
own adapter file, not in the shared runtime.
