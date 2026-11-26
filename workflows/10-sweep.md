# 10 - The sweep: collect, stop, draft

**Objective.** For every open quote, decide whether to chase, stop or wait, and queue
the follow-up that is due for a person to approve.

**Command.** `make run` (one pass). In production the schedule runs it every hour. A
second job, `python3 tools/run.py --once --replies-only`, runs every 10 minutes.

## What one pass does (in this order)

1. **Intake.** Prints one line: `intake: handoff (router seen 3 min ago)` or
   `intake: imap (...)`. In `auto` mode the agent uses the shared folder only while the
   router is alive. The agent also writes its own heartbeat in the folder.
2. **Collect quotes.** From `quotes/*.json` (shared folder) or
   `data/imports/open_quotes.csv`. Every quote is stored in `tracked_quotes`.
3. **Handoff files.** Anything in `queue/follow_up/` is claimed and filed as a reply. The
   router writes nothing there in this version, so this step is normally empty.
4. **Read replies.** A read-only look at each mailbox. A guest email counts as an answer
   when it carries the quote's `Message-ID` in its headers, the `[Q-...]` token, or comes
   from the guest after the quote was sent. Auto-replies, newsletters and our own mail do
   not count. The `gate` prompt then says if the guest said a clear no (`declined`) or asked
   not to be written to (`stop_contact`). Anything unclear is just `replied`.
5. **Stop checks**, in this order, for each open quote: status in the quote file; reply seen;
   booked in the PMS (same check-in date, same email or last name, not made before the quote);
   do-not-contact; expired (valid until + 24 h, or 8 days after the last chase); stay date
   passed. The first match wins. The new status is written back to the quote file.
6. **Due chases.** Chase 1 on day 2, chase 2 on day 5, at `follow_up.send_hour` local time.
   Chase 2 waits until chase 1 was approved or sent, and never falls on the same day as
   chase 1. If the agent was off and both are due, only chase 2 is drafted.
7. **Draft.** The `chase` prompt writes two to four sentences. Code checks the draft: a
   pressure word or an amount that is not the quote total sends it to `needs_human`.
8. **Queue.** The draft is a review item of kind `chase`, threaded as a reply to the quote.
   In live mode, chases a person approved are sent at the end of the pass.

## Check the result

```bash
make review                              # what waits for a person
python3 tools/review.py quotes           # every quote and its state
make report                              # counts, answers, spend
```

## Edge cases

- **A chase is `needs_human`.** The `check:` text in `make review` says why: a banned word,
  an unreadable guest language, a sold-out room, or low confidence. Edit it or reject it.
- **Quotes written in shadow mode** (`"shadow": true` in the file) are rehearsed while the
  agent is in shadow mode and left alone once it is live: the guest never got that quote.
- **Exit code 3** means the `interactive` provider is waiting. Answer `data/pending/`
  and run again. The same command is safe to repeat; nothing is drafted twice.
- **`--dry-run`** lists what would happen, calls no model and writes no business rows.
