# 20 - Standalone mode: list your quotes in a CSV file

**Objective.** Use The Nudger when you have no Inbox Engine router. Your team (or an
export from your quoting tool) keeps one file of open quotes.

**File.** `data/imports/open_quotes.csv`, one row per quote, UTF-8, with this header:

```
quote_id,guest_email,guest_name,language,mailbox_address,sent_message_id,subject,sent_at,valid_until,check_in,check_out,total,currency,summary
```

| Column | Meaning |
|---|---|
| `quote_id` | Any unique text. Put it in the quote email subject as `[Q-...]` so a reply can be matched. |
| `guest_email`, `guest_name` | Who got the quote. |
| `language` | `en`, `es` ... A language not in `hotel.languages` goes to a person. |
| `mailbox_address` | The mailbox the quote was sent from. |
| `sent_message_id` | The `Message-ID` header of the quote email, with the `<` `>`. It lets the agent thread the follow-up and match replies. |
| `subject` | The quote email subject. The follow-up is `Re: <subject>`. |
| `sent_at`, `valid_until` | ISO time, for example `2026-06-02T14:10:00Z`. `valid_until` can be empty. |
| `check_in`, `check_out` | `YYYY-MM-DD`. Used for the booked check and the stay-passed stop. |
| `total`, `currency` | The quoted total. A chase may repeat it but never change it. |
| `summary` | A few words: `1 room for 3 nights`. |

Optional columns: `status` (`open`, `closed` ...) and `room_types` (ids split by `;`, for
the availability check). A sample file is `fixtures/imports/open_quotes.csv`.

## Steps

1. Copy the sample to try it: `cp fixtures/imports/open_quotes.csv data/imports/open_quotes.csv`.
2. Run `make doctor`. The `quotes` line says how many rows are readable.
3. Run `python3 tools/run.py --once --dry-run --now 2026-06-04T15:00:00Z`. The `--now` flag
   pretends it is that time, so the sample quotes are due. Expected: lines such as
   `would draft chase 1`.
4. Replace the sample with your real quotes. Add a row each time your team sends a quote.
   The agent never edits this file. It keeps each quote's state in `data/agent.db`.
5. To stop chasing one quote: `python3 tools/review.py close <quote_id> --reason "..."`.

## Edge cases

- A row with no `quote_id`, no `guest_email` or an unreadable `sent_at` is reported by
  `make doctor` and skipped. The other rows still run.
- Removing a row does not stop its chases. Close the quote with `review.py close`.
- With `follow_up.scan_sent_folder: true` the agent also reads the `Sent` folder for subjects
  with a `[Q-...]` token. It only sees Sent mail the mailbox shows as unread, so treat the
  CSV file as the reliable source.
