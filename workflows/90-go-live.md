# 90 - Go live

**Objective.** Move from shadow mode (drafts only, nothing sent) to live mode (a chase a
person approved is really sent). This is the owner's decision. You prepare it and ask.

In live mode the agent still never sends without approval. `actions.chase` stays `draft`,
and the agent refuses `send`. Live only means that an approved chase leaves the building.

## Checklist (all must be true)

1. **Reviewed drafts.** At least 10 real chase drafts were read by a person. Count them with
   `make report` (the Review line).
2. **Edit rate.** Fewer than 30 percent of the drafts needed a rewrite. If more, change
   `prompts/chase.md` or `knowledge/property.md` first.
3. **Doctor is clean.** `make doctor` shows no FAIL. The mailbox, the booked check (PMS) and
   the prompts rows are `ok`.
4. **Sample data is gone.** No `[SAMPLE]` marker in `make review`. `systems.pms.adapter` and
   `systems.email.adapter` are not `mock`.
5. **The signature is real.** `knowledge/signature.md` exists, is edited, and holds the AI
   disclosure line. The owner read it.
6. **Do-not-contact is filled.** `knowledge/do-not-contact.csv` lists every guest the
   hotel must never write to.
7. **The booked check works.** Pick one quote whose guest booked. `python3 tools/run.py --once
   --dry-run` shows `stop (booked)` for it.
8. **A reply stops a chase.** Send a test email from a personal address to the quote's
   mailbox, with the `[Q-...]` token in the subject. The next pass shows `stop (replied)`.
9. **Contacts set.** `contacts.escalation_email` in `config/hotel.yaml` is a real mailbox.

## The flip

1. Clear the shadow-era queue. Everything approved in shadow was recorded but never sent,
   and it is out of date:
   ```bash
   python3 tools/review.py stale
   ```
2. Say to the owner what will change: "From now on, a follow-up you approve is sent from the
   quote's mailbox as a reply in the guest's thread." Wait for a clear yes.
3. Set `mode: live` in `config/hotel.yaml`.
4. Run `make doctor`, then `python3 tools/run.py --once --dry-run`.
5. Quotes written in shadow mode (`"shadow": true`) are now left alone: the guest never
   received them.
6. Run `make run`. Approve one chase, run `make run` again, and check the sent mail in the
   mailbox's Sent folder. Check that it is in the guest's thread.

## Roll back

Set `mode: shadow` in `config/hotel.yaml`. Every send stops at once. Approvals stay recorded.
Run `python3 tools/review.py stale` before going live again.
