# Workflow: first-run setup

Objective: take a fresh clone to "the router sorts the sample inbox, and every check you can
pass without credentials passes". You are the hotel's Claude Code session. Talk to the person
in plain words. They run a hotel; they are not a developer.

## Steps

1. **Install and run the demo.**
   ```bash
   make setup
   make demo
   ```
   The demo uses sample emails, the `mock` model and its own folder `data/demo-handoff/`. It
   ends with `DEMO OK`. If it does not, read `workflows/99-troubleshooting.md` before going on.

2. **Fill in the property.** Open `config/hotel.yaml` and set the hotel name, time zone,
   currency, the languages the team can read (`languages:`, first one is the default) and the
   `contacts.escalation_email`. The router uses `languages` to decide when a guest wrote in a
   language your team cannot read. `make doctor` fails on the placeholder name until you do.

3. **List the mailboxes.** Open `config/agent.yaml` and edit `mailboxes:`. One entry per
   address the team reads: `name`, `address`, `env_prefix` and `default_agents` (a hint for
   the sorter). Ask which mailboxes exist. Do not guess. See step 5 for the passwords.

4. **Supplier and VIP lists.**
   ```bash
   cp knowledge/suppliers.example.csv knowledge/suppliers.csv
   cp knowledge/vip.example.csv knowledge/vip.csv
   ```
   `suppliers.csv` has the columns `name,domain,email`. Mail from a listed supplier goes to
   the invoices agent without a model call. `vip.csv` has `name,email,note`. A VIP sender
   always has a person look at the draft. Ask the hotel for the first lines of each.

5. **Connect the mailboxes (only when the hotel is ready).** Set `systems.email.adapter: imap`
   in `config/hotel.yaml`. In `.env`, give each mailbox its own variables. A mailbox with
   `env_prefix: "SALES_"` reads `SALES_EMAIL_ADDRESS`, `SALES_EMAIL_PASSWORD` and
   `SALES_IMAP_HOST`. An empty prefix reads the plain `EMAIL_ADDRESS`, `EMAIL_PASSWORD` and
   `IMAP_HOST`. Use an app password for each. Never print a password, never paste one into a
   config file. The router only reads mail: it never marks it as read, moves it or deletes it.

6. **Pick how the model is reached.** `llm.provider: interactive` (default) parks each
   question for you to answer. `claude-code` uses the hotel's own Claude Code login and fits a
   schedule on a Mac or small server. `anthropic` uses an API key and fits volume. Say plainly
   that automated use of a personal subscription follows Anthropic's usage policy and rate
   limits, and that an API key is the route for production volume.

7. **Create the shared folder.**
   ```bash
   make handoff-init
   ```
   It creates `../inbox-handoff` next to this repo (or `handoff.dir`) and writes `CONTRACT`.
   While `systems.email.adapter` is still `mock` it creates `data/sample-handoff/` instead, so
   sample mail never reaches the real folder. The other eight Inbox Engine repos, cloned beside
   this one, find the real folder with their default settings. `workflows/30-handoff-folder.md` explains the layout.

8. **Check.**
   ```bash
   make doctor
   ```
   Fix every `FAIL`. A `warn` for agents that are not running is expected until those repos
   are set up. Then do one dry run:
   ```bash
   make run ARGS="--dry-run"
   ```
   This prints where every unread email would go and why, and writes nothing.

9. **Stay in shadow mode.** Tell the hotel what shadow means here: the router already writes
   handoff files (that is internal), but it sends nothing to anyone. Go live only through
   `workflows/90-go-live.md`.

## When something is missing

- No mailbox details yet: finish steps 1 and 2, keep the `mock` mailbox, and tell the hotel
  what you need.
- The hotel wants fewer or more mailboxes: edit `mailboxes:` and run `make doctor`.
