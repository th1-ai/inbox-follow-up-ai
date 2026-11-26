# How Inbox Follow-up AI works

The Nudger keeps a list of the quotes your team sent. When a guest has not answered, it
drafts a short follow-up on day 2 and a last one on day 5. Code decides everything except
the words. The model writes the two things only a language model can write: the follow-up
text, and a label for a guest's reply.

## The loop

```mermaid
flowchart TD
    A[Quotes: shared folder quotes/*.json<br/>or data/imports/open_quotes.csv] --> B[Track in tracked_quotes]
    B --> C[Read mailboxes, read-only]
    C --> D{Guest answered?<br/>not auto mail}
    D -- yes --> E[gate prompt: replied / declined / stop_contact]
    E --> F[Stop the quote, write status to the file]
    D -- no --> G[Stop checks in order:<br/>status, booked, do-not-contact, expired, stay passed]
    G -- stop --> F
    G -- keep --> H{Chase due?<br/>day 2 / day 5 at send_hour}
    H -- no --> I[Wait]
    H -- yes --> J[chase prompt writes 2-4 sentences]
    J --> K{Code check: banned word,<br/>new price, language, sold out}
    K -- clean --> L[review item: pending_review]
    K -- problem --> M[review item: needs_human]
    L --> N[A person approves / edits / rejects]
    M --> N
    N -- live mode, approved --> O[Fresh reply check, then send as a reply in the thread]
```

## Modes

| Mode | What happens |
|---|---|
| `shadow` (default) | Drafts are queued. Approving records the decision. Nothing is sent. Quote files and handoff files are still updated: they are internal state, not sends. |
| `live` | A chase a person approved is sent from the quote's mailbox, threaded. `actions.chase` stays `draft`: the agent never sends on its own. |

## What runs when

| Workflow | Command | Cadence (`config/agent.yaml: schedule:`) | Model use |
|---|---|---|---|
| `sweep` | `tools/run.py --once` | hourly, on the hour | `chase` and `gate` prompts |
| `main` | `tools/run.py --once --replies-only` | every 10 minutes | `gate` prompt only |
| review | `tools/review.py` | by a person | none |

Print ready-made scheduler lines with `make schedule ARGS="--all"`.

## Idempotency: why a re-run changes nothing

- `chases` has `UNIQUE (quote_id, n)` and `CHECK (n IN (1, 2))`. A repeat or a third chase cannot be stored.
- A reply email is stored once, as an item with `source = email` and `external_id = dedup_key`.
- A quote leaves `open` once and never comes back by itself. A file that still says `open` is healed.
- The claim on an email is taken only after the gate answered. A gate that waits on the `interactive`
  provider leaves no claim, no item and no chase row behind, so the retry starts clean.
- The chase draft is stored only after the model answered. The check "does chase n exist" is a plain
  `SELECT` before the model call.
- A send is claimed with one conditional `UPDATE` (`approved` to `sending`), and the provider message id is saved before `sent`.
- `--dry-run` calls no model and writes no business rows, no quote files, no handoff files. It may create the empty database and one `runs` row flagged `dry_run`.

## The shared folder (`inbox-handoff/1`)

This agent reads `quotes/`. It writes only `status`, `chases` and `updated_at` into a quote file (`update_quote`
refuses any other key). It writes its heartbeat to `agents/follow_up.heartbeat.json` on every pass, takes
exclusive claims on emails it files, and records a sent chase in `threads/`. The router writes nothing to
`queue/follow_up/` in this version; if a file arrives there, the agent files it as a reply, or returns it with
`returned/` when no open quote matches. Code: `tools/handoff.py`.

## Design decisions (where the spec was silent)

1. **Reply scan in every intake mode.** `intake.mode` chooses where quotes and handed-off emails come from.
   The read-only reply check runs in every mode (`follow_up.scan_replies`). It is not intake of work, and it
   is the only way to see a guest who answered by plain mail.
2. **The gate always runs for a matched reply.** It can only make the verdict stricter (`declined`,
   `stop_contact`) and only when it is at least `intake.gate_confidence` sure. A hesitant gate gives `replied`.
   Any human email from the guest stops the chase, whatever the gate says.
3. **Any human mail from a guest stops the chase** for every open quote of that guest, unless the email names
   one quote by thread or `[Q-...]` token. Then only that quote stops.
4. **Booked check.** Same check-in date, not cancelled, and the guest's email or last name matches. When the PMS
   gives a creation time and it is earlier than the quote, the booking is older and does not count.
5. **A rejected or stale chase 1 does not block chase 2.** The last note can still follow. `reject --close-quote`
   stops the whole quote.
6. **Quotes written in shadow mode** (`"shadow": true`) are chased while the agent is in shadow mode (a rehearsal)
   and left alone in live mode: the guest never received them.
7. **A send cancelled after approval** is stored as `rejected` with actor `agent` and the reason in the event. The
   core state machine does not allow `approved` to `skipped`.
8. **Chases a quote file already lists** (from an earlier install) are imported into the table, so a new install
   does not chase twice.
9. **Closing reason.** The quote file gets only `status`, `chases`, `updated_at`. The reason for a stop is kept in
   `tracked_quotes.stop_reason` and in the log.
10. **Availability check** (off by default) needs `room_types` on the quote (a list of PMS room type ids, an extra key
    the quote's agent may add, or a `room_types` CSV column) and a PMS with rates. Without them it says so and does nothing.
11. **Sample data.** With mock adapters and no `data/imports/open_quotes.csv`, `make run` reads
    `fixtures/imports/open_quotes.csv`. Core tags every item `[SAMPLE]`.

## Data model

- `tracked_quotes`: `quote_id`, `agent`, `guest_email`, `guest_name`, `language`, `mailbox_address`,
  `sent_message_id`, `subject`, `sent_at`, `valid_until`, `check_in`, `check_out`, `total`, `currency`, `summary`,
  `room_types`, `status` (`open | replied | booked | declined | expired | closed`), `stop_reason`, `shadow`, `source`.
- `chases`: `quote_id`, `n`, `due_at`, `item_id`, `drafted_at`, `approved_at`, `sent_at`, `skipped_reason`, `late`.
- `suppressed`: guests who asked not to be contacted, learned from replies.
- Core `items`: kind `chase` (a draft) and kind `reply` (a guest email the agent filed).
