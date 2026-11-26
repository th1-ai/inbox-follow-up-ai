# 00 - First-run setup

**Objective.** Get The Nudger (Inbox Follow-up AI) running in shadow mode on this
hotel's own data, with every file in place and `make doctor` showing no FAIL line.

**Who does what.** You (the hotel's Claude) run the commands and edit files. The hotel
owner answers questions about their property and decides everything about going live.

## Inputs you need from the owner

- The property name, timezone, currency and languages (for `config/hotel.yaml`).
- Where the sent quotes come from. Ask: "Do your quotes come from the Inbox Engine
  router and its shared folder, or will we list them in a CSV file?" Pick one:
  - shared folder: set `handoff.dir` in `config/agent.yaml` (default `../inbox-handoff`);
  - CSV file: see `workflows/20-quotes-csv.md`.
- The mailbox the quotes are sent from (address, IMAP host, an app password).
- How the PMS can be read: a CSV export of reservations is enough (`reservations.csv`).

## Steps

1. **Install.** Run `make setup`. It makes the virtualenv and copies the example config
   to `config/hotel.yaml` and `config/agent.yaml`. Expected: "Setup done."
2. **Run the demo first.** Run `make demo`. Expected last line:
   `DEMO OK — 4 items processed, 2 drafted, 0 sent (shadow)`. If it fails, stop and read
   `workflows/99-troubleshooting.md`. The demo needs no credentials.
3. **Fill in `config/hotel.yaml`.** Name, `timezone`, `currency`, `languages`, the
   `systems.email` block (`adapter: imap`, the `mailbox` address) and `systems.pms`
   (`adapter: csv`). Leave `mode: shadow`. Do not change it.
4. **Fill in `config/agent.yaml`.** Check `follow_up.days` (default `[2, 5]`),
   `follow_up.send_hour` (default 10), `mailboxes:` (one entry per mailbox the team
   quotes from) and `intake.mode`. Leave `actions.chase: draft`. The agent refuses `send`.
5. **Credentials.** Put the mailbox password in `.env` (`EMAIL_PASSWORD`, `IMAP_HOST`,
   `SMTP_HOST`). A second mailbox uses a prefix, for example `SALES_EMAIL_PASSWORD`.
   Never paste a password into a config file or into the chat.
6. **Knowledge files.** Run:
   ```bash
   cp knowledge/property.example.md knowledge/property.md
   cp knowledge/signature.example.md knowledge/signature.md
   cp knowledge/do-not-contact.example.csv knowledge/do-not-contact.csv
   ```
   Edit `property.md` with the owner (how long a quote is held, how a guest confirms).
   Edit `signature.md` (the sign-off and the AI disclosure line). Put the guests the
   hotel must never write to in `do-not-contact.csv`.
7. **Choose the model route.** `llm.provider: interactive` is the default: you answer
   each parked prompt yourself, at no extra cost. See `CLAUDE.md` for how.
8. **Doctor.** Run `make doctor`. Fix every FAIL line using its hint. A WARN about shadow
   mode is expected. Re-run until there is no FAIL.
9. **First real pass, nothing sent.** Run `python3 tools/run.py --once --dry-run`. It lists
   what would happen and writes nothing. Then run `make run`. If the provider is
   `interactive` it exits with code 3 and parks prompts in `data/pending/`. Answer
   them and run again (see `CLAUDE.md`).
10. **Show the owner the queue.** Run `make review` and read one draft aloud. Then
    follow `workflows/80-review.md`.

## Done when

- `make doctor` has no FAIL line.
- `make run` finished a pass and `make review` shows real quotes' drafts, or says
  "Nothing is waiting for you" because no chase is due yet.
- The owner has seen a draft and knows that nothing is sent in shadow mode.

## Edge cases

- **No quotes show up.** In shared-folder mode check `ls ../inbox-handoff/quotes`. In
  CSV mode check `data/imports/open_quotes.csv`. `make doctor` prints the source it uses.
- **The mailbox check fails.** Almost always the password is the normal login password,
  not an app password. See `docs/integrations.md`.
- **Different timezone.** `hotel.timezone` decides when day 2 and day 5 fall, and the
  hour a chase is due. Check it first when a draft appears at a strange time.
