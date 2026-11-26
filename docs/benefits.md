# The business case

## What problem this solves

A quote goes out. The guest gets busy. Nobody on the team has the time to track which
quotes are still waiting, so most of them are never chased. Most unanswered quotes are not
a no: the guest got busy. A polite nudge at the right moment brings back bookings that
would otherwise be lost.

## What you get

Every open quote is chased on day 2 and day 5, with each chase ready for your team's
approval, and there is a clear list of quotes won, lost and expired (`make report`,
`python3 tools/review.py quotes`).

The agent does the tracking and the first draft. A person still decides what is sent, so
the tone stays yours and the price never changes.

## What to measure

| Measure | Where | Why |
|---|---|---|
| Quotes that turn into bookings | `make report`: quotes `booked` out of quotes sent | The number this agent exists to move. Compare the weeks before and after, on the same kind of quote. |
| Answered or booked after chase 1 / chase 2 | `make report`: "Answered or booked after chase..." | Shows whether the day 2 and the day 5 notes earn their place. |
| Median days from quote to answer | `make report` | A short number means the guest answers fast without being chased. |
| Edit rate | `make report`: Review line | How often a person had to rewrite a draft. Lower means the prompt and `knowledge/` fit your voice. |
| Quotes lost without an answer | `make report`: `expired` | The quotes nobody answered in time. |
| Cost | `make report`: Spend | Zero on `interactive` and `claude-code`. Real tokens only on the `anthropic` provider. |

The brief for this agent names an illustrative gain in "quotes that turn into bookings". It
is an example, not a promise. Your own numbers decide. Run two to four weeks in shadow mode
first, so you know your baseline before the agent sends anything.

## Honest caveats

- A booked guest only counts as "won" when the PMS shows the reservation (same check-in date,
  same email or last name). A booking made by phone under another name is not seen.
- A reply that the team already opened, and that does not reply to the quote email, can be
  missed (see `docs/integrations.md`). Keep an eye on the first weeks.
- Two follow-ups per quote is the limit. The agent will not chase a third time.
- The agent does not change prices, offer discounts or add pressure. If you want an offer in a
  follow-up, a person writes it.
- Answers that arrive by phone or at the desk are not visible. Close those quotes with
  `python3 tools/review.py close <quote_id> --reason "..."`.
