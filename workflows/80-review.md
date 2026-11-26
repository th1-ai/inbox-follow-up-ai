# 80 - Work the review queue

**Objective.** A person reads every follow-up and decides: approve, edit or reject.
Nothing reaches a guest without this step.

```bash
make review                                   # what waits
python3 tools/review.py show <id>             # the full draft and its history
python3 tools/review.py approve <id>
python3 tools/review.py edit <id> --body-file my-version.txt --note "warmer"
python3 tools/review.py reject <id> --reason "guest called to book" [--close-quote]
python3 tools/review.py close <quote_id> --reason "..."     # stop all chases for a quote
python3 tools/review.py quotes                # every quote and its state
```

## How to read an item

- `chase 1 for Q-... (Dana Whitfield)` is a follow-up draft. `[late]` means it was drafted
  more than 48 hours after it was due. `[check: ...]` lists why a person must look first.
- `reply from ... on Q-...` is a guest email the agent filed. It has no draft. It appears
  only when the gate said a person should read it. Dismiss it with
  `python3 tools/review.py reject <id> --reason "read"`.

## What each decision does

- **Approve / edit.** Fills `approved_at` on the chase and in the quote file. The next chase
  can now follow (not on the same day). Your edit is stored, and it teaches nothing by
  itself: copy a lasting change into `prompts/chase.md` or `knowledge/property.md`.
- **Reject.** Discards that draft. The last note (chase 2) can still follow. Add
  `--close-quote` to stop the whole quote.
- **In shadow mode, approving sends nothing.** The approval is recorded. At go-live,
  `python3 tools/review.py stale` clears everything approved in shadow, so nothing old goes out.
- **In live mode,** `make run` (or `python3 tools/review.py send`) sends approved chases. Right
  before each send the agent reads the mailbox again. If the guest answered meanwhile, the
  send is cancelled and the item is rejected with the reason `guest replied before the chase
  went out`.

## Before you approve, read it as the guest

1. Is it two to four sentences, warm, with an easy way out?
2. Does it keep the quoted price, with no discount and no pressure?
3. Is it in a language the guest reads?
4. Does the signature (from `knowledge/signature.md`) carry the AI disclosure line?
