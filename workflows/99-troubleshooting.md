# 99 - Troubleshooting

Read the whole error first. The tools print one line and a hint. Add what you learn here.

| Symptom | Cause | Fix |
|---|---|---|
| `make doctor`: `hotel identity` FAIL | `config/hotel.yaml` still has the sample name | Put the real property details in `config/hotel.yaml`. |
| `config error: ... actions.chase is 'send'` | `config/agent.yaml` asks for auto-send | Set `actions.chase: draft`. Guest-facing sends are locked to draft. |
| `handoff folder ../inbox-handoff not found: run inbox-router-ai setup or set intake.mode: imap` | `intake.mode: handoff` and no folder | Create the folder with the router, or set `intake.mode: auto` or `imap`. |
| `intake: imap (router last seen 40 min ago ...)` | The router stopped | Check the router. In `auto` mode the agent falls back to the CSV file. |
| `quotes` WARN: `open_quotes.csv not found` | Standalone mode without a file | See `workflows/20-quotes-csv.md`. |
| Exit code 3 and a message about `data/pending/` | The `interactive` provider is waiting | Answer the parked prompt(s) as JSON, run again (see `CLAUDE.md`). |
| `integration error: email_imap: EMAIL_PASSWORD is not set` | No password in `.env` | Create an app password and put it in `.env`. A second mailbox needs `SALES_EMAIL_PASSWORD` (its own prefix). |
| `make run` shows `0 items processed` | No open quotes, or none eligible | `python3 tools/review.py quotes` and `make doctor` show the source and the states. |
| A guest was chased after answering | The reply was in a folder or an address the agent does not read | Add the mailbox to `mailboxes:`. Close the quote with `review.py close`. |
| A chase is `needs_human` with `guest wrote in fr, not in hotel.languages` | The guest language is not one the team reads | Edit the draft yourself, or add the language to `hotel.languages`. |
| A quote shows `expired` too early | `valid_until` plus `grace_hours` has passed | Check the quote file. Change `follow_up.grace_hours` if the hotel holds quotes longer. |
| Quote was approved in shadow, then nothing was sent | Shadow mode blocks every send | Expected. See `workflows/90-go-live.md`. |
| A sample run shows every quote `expired` | The sample dates are in June 2026 | Add `--now 2026-06-04T15:00:00Z` to pretend it is the sample date. |

## Useful commands

```bash
python3 tools/run.py --once --dry-run        # what would happen, nothing written
python3 tools/review.py quotes               # every quote and its state
python3 tools/review.py show <id>            # one item and its history
make report                                  # counts and spend
```

Logs: `data/logs/*.jsonl`. Every run, every stop and every human decision is a line there.
