# Inbox Follow-up AI - "The Nudger"

Keeps track of every quote your team sends (rooms, groups, events) and, if the guest has not answered, drafts a short, friendly follow-up on day 2 and a last one on day 5.

Part of the Inbox Engine pack: one router and eight agents that share one handoff folder. This agent also runs on its own, with no router.

## What it does

Keeps track of every quote your team sends (rooms, groups, events) and, if the guest has not answered, drafts a short, friendly follow-up on day 2 and a last one on day 5. It stops the moment the guest replies, books or says no, and closes the quote when it expires.

## What it won't do

Sends no more than two follow-ups per quote and never sends without your team's OK. Never changes the price or adds a discount to win the booking. Never writes to someone who replied, booked or asked not to be contacted.

## Why it matters

Most unanswered quotes are not a no; the guest got busy. A polite nudge at the right moment brings back bookings that would otherwise be lost, and nobody on the team has time to track them.

## What to expect

Every open quote chased on day 2 and day 5, with each chase ready for approval, and a clear list of quotes won, lost and expired.

The text above is the promise of this agent, word for word. This repo does not promise more than that, and does not promise less. The benefit you will see is the one you measure yourself (see "Measuring the benefit" below).

## Who it's for

Hotels that send quotes by email and lose track of them: a front office that quotes rooms,
a sales desk that quotes group blocks, an events team that quotes a dinner and a few rooms.
In most hotels the quote goes out, the guest gets busy, and nobody has the time to check
which quotes are still waiting. The Nudger does the tracking and the first draft. A person
still reads, edits and approves every follow-up.

It fits you best if:

- Your team sends quotes by email from a shared mailbox (any provider that offers IMAP and SMTP).
- You can export your reservations as a CSV file, or your PMS has a connector (the agent only reads
  reservations, to see who booked).
- Someone on the team can spend a few minutes a day on a review queue.
- You are happy to start in shadow mode, where nothing is ever sent.

It fits you less if you quote only by phone or on paper (there is nothing for it to track), or if
every quote already lives in a CRM that chases for you.

You do not need the router. If you have the other agents of the Inbox Engine pack, they write the quotes
into a shared folder and The Nudger reads them from there. If you do not, you list your open quotes in one
CSV file (`workflows/20-quotes-csv.md`).

## How it works

```mermaid
flowchart TD
    A[Open quotes: shared folder, or the CSV file] --> B[Read the mailbox, read-only]
    B --> C{Did the guest answer?}
    C -- yes --> D[Stop the quote: replied, declined or closed]
    C -- no --> E{Booked, do-not-contact, expired,<br/>stay date passed?}
    E -- yes --> D
    E -- no --> F{Chase due?<br/>day 2 or day 5, 10:00 local}
    F -- no --> G[Wait]
    F -- yes --> H[Draft 2-4 sentences, threaded as a reply]
    H --> I[Review queue: your team approves, edits or rejects]
    I -- live mode, approved --> J[Check the mailbox once more, then send]
```

**One pass** (`tools/run.py`, helped by `tools/chase_engine.py`):

1. Read the open quotes. In the shared folder they are files; standalone they are rows in a CSV file.
2. Read the mailbox. The agent never marks mail as read, never moves it and never deletes it.
3. Stop what must stop, in a fixed order: the quote is no longer open, the guest replied, the guest
   booked (the PMS shows a reservation), the guest is on the do-not-contact list, the quote expired,
   or the stay date passed.
4. Find the chase that is due: day 2 and day 5 after the quote was sent, at 10:00 in the hotel's timezone.
   Chase 2 waits until chase 1 was approved, and never falls on the same day.
5. A model writes two to four sentences. Code then checks the draft: a discount word, a pressure word or a
   number that is not the quote total sends it to a person first.
6. The draft waits in the review queue. Your team approves, edits or rejects it.

**The modes.**

| Mode | What happens |
|---|---|
| `shadow` (the default) | The agent drafts and queues. Approving, editing or rejecting is recorded. Nothing is sent. |
| `live` | A follow-up your team approved is sent from the quote's mailbox, as a reply in the guest's thread. |

**What runs when.** `make schedule ARGS="--all"` prints these lines for your machine.

| Job | Command | Cadence |
|---|---|---|
| `sweep` | `python3 tools/run.py --once` | every hour, on the hour |
| `main` | `python3 tools/run.py --once --replies-only` | every 10 minutes |

More detail, with the design decisions: `docs/how-it-works.md`.

## What you need

| You need | Why | Time |
|---|---|---|
| A computer with Python 3.11 or newer | The agent is a small set of Python scripts. | 5 min |
| A Claude Code subscription, or your own Anthropic API key | The model writes the follow-up and labels a reply. | 5 min |
| A mailbox with IMAP and SMTP (an app password) | To see who answered, and to send an approved follow-up. | 10 min |
| Your open quotes: the shared folder of the Inbox Engine, or one CSV file | The list the agent tracks. | 10 min |
| A reservations export (CSV) from your PMS | To see who already booked. | 10 min |
| 10 minutes a day for the review queue | A person approves every follow-up. | daily |

You can try everything first with none of this. Start at "Quick start".

## Quick start (5 minutes, no credentials)

```bash
git clone <this repo> inbox-follow-up-ai
cd inbox-follow-up-ai
make setup
make demo
```

The demo uses an invented hotel, The Marlow House, five sample quotes, a sample mailbox and a sample
PMS. It freezes the clock at 2026-06-04 15:00 UTC so the answer is the same every time. It never
sends anything. You should see:

```text
Inbox Follow-up AI demo - 5 sample quotes from The Marlow House, clock frozen at 2026-06-04 15:00 UTC

intake: handoff (router seen 5 min ago)
[info ] Q-ENQ-20260601-0004: stop (replied): the guest replied
[info ] reply from priya.nair@example.com: filed as replied
[info ] Q-ENQ-20260520-0001: stop (expired): valid until 2026-05-27 has passed (+24 h grace)
[info ] Q-ENQ-20260602-0007: chase 1 due since 2026-06-04 14:00 UTC
[info ] Q-ENQ-20260602-0007: chase 1 drafted (pending_review)
[info ] Q-EVT-20260528-0002: stop (booked): the guest booked (reservation found)
[info ] Q-GRP-20260530-0003: chase 2 due since 2026-06-04 14:00 UTC, chase 1 approved
[info ] Q-GRP-20260530-0003: chase 2 drafted (pending_review)

  Q-ENQ-20260520-0001  expired  Grace Okafor     chases: chase 1, chase 2   <- valid until 2026-05-27 has passed (+24 h grace)
  Q-EVT-20260528-0002  booked   Tom Alvarez      chases: chase 1   <- the guest booked (reservation found)
  Q-GRP-20260530-0003  open     Marcus Ellery    chases: chase 1, chase 2
  Q-ENQ-20260601-0004  replied  Priya Nair       chases: none yet   <- the guest replied
  Q-ENQ-20260602-0007  open     Dana Whitfield   chases: chase 1

  queued for your team (pending_review): Re: Group block for 17-20 July [Q-GRP-20260530-0003]
    Hi Marcus,
  queued for your team (pending_review): Re: Your quote for 26-29 June [Q-ENQ-20260602-0007]
    Hi Dana,

Nothing was sent: mode is shadow, and the demo never calls send().
Next: `make review` to see the drafts, or read workflows/10-sweep.md.

DEMO OK — 4 items processed, 2 drafted, 0 sent (shadow)
```

Read it as five stories:

- **Dana** got a quote 2 days ago and has not answered (an out-of-office reply from her does not count). Chase 1 is drafted.
- **Marcus** got a group quote 5 days ago, and chase 1 was approved earlier. Chase 2 is drafted.
- **Priya** replied. The quote is stopped, and nobody chases her.
- **Tom** booked: the PMS shows a reservation for the same dates. The quote is stopped.
- **Grace** never answered, and the quote expired. No more chases.

The drafts are for your team. Open them with `make review`, and follow `workflows/80-review.md`.
To run the same checks as the tests, use `make test`. To see what is configured, use `make doctor`
(on a fresh clone it shows a FAIL for the sample hotel name until you put in your own).

## Set up with Claude Code

Open Claude Code in this folder (`claude`), and paste one prompt per phase. Claude reads `CLAUDE.md`
and the workflow file named in the prompt, and does the typing. You answer its questions about your hotel.

**Phase 1. Install and try the demo** (`workflows/00-setup.md`, steps 1 and 2)

> Read CLAUDE.md and workflows/00-setup.md. Run make setup and make demo. Explain in plain words what
> the five sample quotes show, and which of them got a follow-up.

**Phase 2. Describe the hotel** (`workflows/00-setup.md`, steps 3 to 6)

> Follow workflows/00-setup.md steps 3 to 6. Ask me, one question at a time, for my hotel's name,
> timezone, currency and languages, the mailbox my team sends quotes from, and how long we hold a quote.
> Fill in config/hotel.yaml, config/agent.yaml and the knowledge files. Do not touch mode: shadow.

**Phase 3. Point it at your quotes** (`workflows/20-quotes-csv.md`, or the shared folder)

> We have no router. Read workflows/20-quotes-csv.md and help me list our open quotes in
> data/imports/open_quotes.csv. Start with the quotes we sent in the last 10 days.

or, with the Inbox Engine pack:

> Our quote-writing agents use the shared folder. Set handoff.dir in config/agent.yaml to its path, then run
> make doctor and tell me how many open quotes it sees.

**Phase 4. Connect the mailbox and the PMS** (`docs/integrations.md`)

> Read docs/integrations.md. Help me connect our mailbox (IMAP and SMTP, an app password in .env) and our
> reservations CSV export. Run make doctor and fix every FAIL line. Never print the password.

**Phase 5. First real pass, nothing sent** (`workflows/10-sweep.md`)

> Run python3 tools/run.py --once --dry-run, then make run. If you need to answer a parked prompt, do it,
> following CLAUDE.md. Then show me the drafts with make review, one at a time, in plain language.

**Phase 6. Work the review queue for two weeks** (`workflows/80-review.md`)

> Follow workflows/80-review.md. Show me each follow-up as the guest would read it. I will tell you to
> approve, edit or reject. After each week run make report and tell me the edit rate.

**Phase 7. Go live, when you are ready** (`workflows/90-go-live.md`)

> Work through workflows/90-go-live.md with me. Check every item, tell me what is not ready, and wait for my
> clear yes before you change mode.

If something breaks, paste the message into Claude Code and say "follow workflows/99-troubleshooting.md".

## Connect your systems

This agent needs four things. `make doctor` checks each one. Details, variables and tests are in
`docs/integrations.md`.

| System | What this agent uses | Status | What it is for |
|---|---|---|---|
| Email, IMAP + SMTP | any provider with IMAP and SMTP | **universal** (works with any provider) | read-only check for a guest answer; the send in live mode |
| PMS, CSV | `data/imports/reservations.csv` (and optional `data/imports/rates.csv`) | **universal** (works with any PMS) | see who already booked |
| Quotes | the shared handoff folder, or `data/imports/open_quotes.csv` | universal (local files) | the list of open quotes |
| Model | `mock`, `interactive`, `claude-code`, `anthropic` | built into the shared core | the follow-up text and the reply label |
| Everything else (a Gmail API connector, a PMS API, WhatsApp, a CRM...) | not used by this agent | **stub** | the shared core carries some of these adapters, but this agent has not been tested with them. Treat them as stubs. |

**Mailbox.** Put the details in `.env` (never in a config file or a chat):

```text
EMAIL_ADDRESS=reservations@example.com
EMAIL_PASSWORD=            # an app password, not your login password
IMAP_HOST=imap.example.com
SMTP_HOST=smtp.example.com
```

Set `systems.email.adapter: imap` in `config/hotel.yaml`. Several mailboxes (for example a sales box) are
listed under `mailboxes:` in `config/agent.yaml`, each with its own prefix such as `SALES_`, and each reads
`SALES_EMAIL_PASSWORD`, `SALES_IMAP_HOST` and so on.

**PMS.** Set `systems.pms.adapter: csv`. Export reservations from your PMS to `data/imports/reservations.csv`
with at least `id, status, check_in, check_out, guest_email, guest_first_name, guest_last_name`. An optional
`created_at` column lets the agent ignore a booking that is older than the quote.

**Quotes.** Either the shared folder (`handoff.dir`) or the CSV file. `make doctor` prints which one it uses.

**One limit to know.** The shared mail code lists only mail that the mailbox shows as unread, plus a search
of a thread by its `References` header. A guest answer is found when it is unread, or when it replies to the
quote email (every normal reply does). An answer the team already opened, with a changed subject and no
thread, can be missed. Keep replies unread until a pass has run, or close the quote with
`python3 tools/review.py close <quote_id>`.

## Run it

```bash
make run                                   # one pass: read, stop, draft
make run ARGS="--dry-run"                  # list what would happen; no model call, nothing written
make run ARGS="--now 2026-06-04T15:00:00Z --provider mock"   # rehearse the sample quotes
make review                                # what waits for a person
make report                                # counts, answers, edit rate, spend
make watch                                 # keep running on a loop until you stop it
```

**The review queue.**

```bash
python3 tools/review.py list
python3 tools/review.py show <id>
python3 tools/review.py approve <id>
python3 tools/review.py edit <id> --body-file my-version.txt
python3 tools/review.py reject <id> --reason "guest called to book" --close-quote
python3 tools/review.py close <quote_id> --reason "..."
python3 tools/review.py quotes
```

Approving in shadow mode records the decision and sends nothing. Approving fills `approved_at`, so that the
next chase can follow (not on the same day).

**Standalone, with a CSV file.** The sample file shows the columns:

```bash
cp fixtures/imports/open_quotes.csv data/imports/open_quotes.csv
make run ARGS="--now 2026-06-04T15:00:00Z --provider mock"
make review
```

**Scheduling.** Print ready-made lines for cron, launchd or systemd:

```bash
make schedule ARGS="--all"                       # cron, one line per job
make schedule ARGS="--all --target launchd"      # a Mac
make schedule ARGS="--all --target systemd"      # a Linux server
```

The jobs and their cadence come from the `schedule:` block of `config/agent.yaml` (`sweep` every hour,
`main` every 10 minutes). Start scheduling only after you have watched a few passes by hand.

**Which model route.** `llm.provider` in `config/hotel.yaml`:

| Provider | What it uses | Cost |
|---|---|---|
| `interactive` (default) | Your open Claude Code session answers each parked prompt. | none extra |
| `claude-code` | The `claude` command on your own Claude Code login, from a schedule. | your subscription |
| `anthropic` | The Anthropic API with your own key. | per token, billed to you |
| `mock` | Canned answers from `fixtures/expected/`. | none |

An honest note: a scheduled run on a personal Claude subscription is subject to Anthropic's usage policy
and rate limits. For production volume, use the `anthropic` provider with your own API key. The agent calls the
model for each due chase and for each guest answer it finds, so volume is small: a few calls per quote.
When the `interactive` provider is waiting for you, the run stops with exit code 3. That is not an error.
Answer the file in `data/pending/` and run the same command again. Nothing is drafted twice.

## Go live

Live mode does not let the agent send on its own. It lets a follow-up that **your team approved** leave
the building. The agent refuses `send` for these emails, in every mode.

The checklist is in `workflows/90-go-live.md`. In short, all of these must be true first:

1. A person read at least 10 real drafts, and fewer than 3 in 10 needed a rewrite.
2. `make doctor` shows no FAIL. The mailbox, the PMS check and the prompts are `ok`.
3. No `[SAMPLE]` marker is left in `make review`: the adapters are your own.
4. `knowledge/signature.md` exists, is edited, and holds the AI disclosure line.
5. `knowledge/do-not-contact.csv` lists every guest you must never write to.
6. A quote whose guest booked shows `stop (booked)`. A test reply shows `stop (replied)`.

Then:

```bash
python3 tools/review.py stale          # clears the queue approved in shadow mode: it was never sent
# set mode: live in config/hotel.yaml
make doctor
make run ARGS="--dry-run"
```

Quotes that were written while the router was in shadow mode (marked `shadow` in the quote file) are left
alone once you are live, because the guest never received them. To go back, set `mode: shadow`: every send stops
at once.

## Guardrails & safety

The full list is in `docs/safety.md`. The short version:

- **Two follow-ups at most per quote.** The database cannot store a third.
- **Never without your team's OK.** In `config/agent.yaml`, `actions.chase` must be `draft`. A value of `send`
  stops every tool with one readable line.
- **Never the price.** No discount, no new number, no perk. A draft with an amount other than the quote total, or with a
  word such as "discount", "last chance" or "only one room left", is sent to a person first (`needs_human`).
- **Never to someone who answered.** A reply, a booking, a clear "no", an address on the do-not-contact list: all stop
  the quote. The stop is checked again, with a fresh read of the mailbox, right before an approved chase is sent.
- **Read-only mailbox.** The agent never marks mail as read, moves it or deletes it.
- **Writes nothing else into a quote file** than `status`, `chases` and `updated_at`.
- **Reads your PMS, never writes to it.**
- **Your languages only.** The follow-up is in the guest's language when it is one of `hotel.languages`. If it is not, the
  draft is in your default language and goes to a person with the reason.
- **Card numbers** in an email are masked before anything is stored or sent to a model (`core/redact.py`).
- **EU AI Act, Article 50.** Say that a guest is reading AI-assisted text. The mail adapter adds
  `knowledge/signature.md` to every email. Put one clear sentence in it, for example: "This email was prepared with AI
  assistance and reviewed by our team before it was sent. Reply to this message any time to reach a person directly."
  `workflows/90-go-live.md` checks the file.
- **Data stays with you.** The database and the logs are in `data/` on your machine. With `llm.provider: anthropic` or
  `claude-code`, the follow-up prompt (first name, dates, total, summary) or a guest reply (shortened) goes to Anthropic.

## Sub-agents in this repo

None. The Nudger is a single agent with one loop. It has no coach layer. It works beside the other eight agents of the
Inbox Engine pack, and on its own.

## Customising

| You want to change | Edit |
|---|---|
| The days, the hour, weekends | `follow_up.days`, `follow_up.send_hour`, `follow_up.skip_weekends` in `config/agent.yaml` |
| How long a quote lives | `follow_up.grace_hours`, `follow_up.expire_after_days` |
| The words a draft may never use | `follow_up.banned_words` (add words; do not remove them to pass a draft) |
| The tone and length of a follow-up | `prompts/chase.md` (the System part). Keep the rules about price and pressure. |
| What the model knows about your quotes | `knowledge/property.md` and `knowledge/faq.md` |
| The sign-off and the AI line | `knowledge/signature.md` |
| Guests you must never write to | `knowledge/do-not-contact.csv` (an address, or `@domain`) |
| How the agent reads a reply | `prompts/gate.md`, `intake.gate_confidence` |
| More mailboxes | `mailboxes:` in `config/agent.yaml`, one `env_prefix` each |
| Another language | Add it to `hotel.languages` in `config/hotel.yaml`, then check a draft in that language |
| The room check before a chase | `follow_up.check_availability: true` (needs `data/imports/rates.csv` and `room_types` on the quote) |

After a change, run `make test` and `make run ARGS="--dry-run"`. Every prompt has a JSON schema in
`prompts/schemas/`, and the code validates the answer against it.

## Troubleshooting & FAQ

The table of symptoms and fixes is `workflows/99-troubleshooting.md`. The most common ones:

**`make doctor` fails on "hotel identity".** The sample hotel name is still in `config/hotel.yaml`. Put in your own.

**`make run` says `0 items processed`.** There are no open quotes it can see. In standalone mode, check
`data/imports/open_quotes.csv`. `make doctor` prints the source in use.

**The run stopped with exit code 3.** The `interactive` provider is waiting for an answer in `data/pending/`. See
`CLAUDE.md`, then run the same command again.

**A guest was chased after answering.** The answer was already opened and had no thread link, or it came to a mailbox that is
not in `mailboxes:`. Close the quote (`python3 tools/review.py close <quote_id>`), and add the mailbox.

**Every sample quote shows `expired`.** The sample dates are in June 2026. Add `--now 2026-06-04T15:00:00Z`.

**Can it send on its own?** No. Not in this version, and the config refuses it.

**Does it chase an event or a group quote?** Yes, any quote file or CSV row. The wording follows the quote summary.

**What if two agents answer the same email?** Each email is claimed once in the shared folder. The first claim wins, and the
other agent skips it and says who owns it.

## Measuring the benefit

The promise is in "What to expect": every open quote chased on day 2 and day 5, with a clear list of quotes won, lost
and expired. `make report` shows it:

```bash
make report
python3 tools/review.py quotes
```

Track these, week by week, for two to four weeks in shadow mode first:

- Quotes that turn into bookings: quotes `booked` out of quotes sent. This is the number that matters.
- Answered or booked after chase 1, and after chase 2.
- Median days from the quote to the guest's answer.
- Edit rate: how often a person rewrote a draft. Lower is better.
- Quotes that expired without an answer.
- Spend: zero on `interactive` and `claude-code`, per token on `anthropic`.

Your own baseline is the only fair comparison. `docs/benefits.md` lists the caveats.

## About

Inbox Follow-up AI is built by TH1 (th1.ai), an AI partner for hotels. It is released under the MIT licence
(`LICENSE`). Want it run for you, or a custom version for your property? Visit https://th1.ai.

### Other agents in the pack

This repo is part of the Inbox Engine pack: 1 router and 8 agents that share one handoff folder
(contract inbox-handoff/1, implemented in `tools/handoff.py`). Each repo also works on its own.

| Repo | Job |
|---|---|
| [inbox-router-ai](https://github.com/th1-ai/inbox-router-ai) | reads every mailbox and hands each email to the right agent |
| [inbox-enquiry-ai](https://github.com/th1-ai/inbox-enquiry-ai) | answers rate and availability emails with a priced quote draft |
| [inbox-groups-ai](https://github.com/th1-ai/inbox-groups-ai) | turns group and corporate requests into priced group quotes |
| [inbox-events-ai](https://github.com/th1-ai/inbox-events-ai) | drafts wedding and meeting proposals |
| [inbox-changes-ai](https://github.com/th1-ai/inbox-changes-ai) | date changes, cancellations and small booking edits, policy checked first |
| [inbox-ota-ai](https://github.com/th1-ai/inbox-ota-ai) | matches Booking.com and Expedia notification emails to the PMS |
| [inbox-concierge-ai](https://github.com/th1-ai/inbox-concierge-ai) | pre-arrival requests: transfers, tables, special occasions |
| [inbox-invoices-ai](https://github.com/th1-ai/inbox-invoices-ai) | routes supplier bills to accounts |

**How they connect.** Clone the repos side by side in one parent folder, so that
inbox-router-ai, inbox-enquiry-ai and the others sit next to each other. They all default to the
same shared folder, inbox-handoff next to them (`handoff.dir` in `config/agent.yaml`), which the
router creates with its own handoff-init step. The router writes work there and each agent takes its
own share. When the router is not running, an agent falls back to its own intake (`intake.mode: auto`).

**Changelog.** 0.1.0: first release. Day 2 and day 5 follow-ups, stop checks, shared-folder and CSV modes,
shadow by default, drafts only.
