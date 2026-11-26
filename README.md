# Inbox Router AI - "The Switchboard"

Reads every email that lands in your hotel's mailboxes, works out what each one is about, and asks one question: does this need a person? If not, it hands the email to the right agent (enquiries, groups, events, changes, OTA notices, concierge requests or supplier invoices). If yes, it puts it in front of your team with the reason written down. Every morning your team sees what came in, where it went and what waits for their OK.

## What it does

Reads every email that lands in your hotel's mailboxes, works out what each one is about, and asks one question: does this need a person? If not, it hands the email to the right agent (enquiries, groups, events, changes, OTA notices, concierge requests or supplier invoices). If yes, it puts it in front of your team with the reason written down. Every morning your team sees what came in, where it went and what waits for their OK.

## What it won't do

Does not reply to anyone itself. Never marks an email as read, moves it or deletes it, so your mailbox stays exactly as your team left it. Complaints, legal threats, safety issues and anything it is unsure about go to a person, not an agent.

## Why it matters

A hotel inbox mixes rate questions, OTA notices, wedding enquiries and supplier bills in one stream, and the team sorts it by hand before they can answer anything. Sorting is the part nobody needs to do.

## What to expect

Every email sorted within minutes of arrival, a clear list of what needs a person and why, and a weekly count of how much was handled before a person was needed.

The text above is the promise written for this agent. This repo does not promise more than that, and does not promise less. The router sorts. The eight agents of the Inbox Engine pack draft. People decide.

## Who it's for

Hotels and small groups where one or several shared mailboxes (reservations, sales, events,
info) receive every kind of email, and where a person reads each one first just to decide who
should answer it. It suits a hotel of any size, and it is built for the sample property in this
repo: a 120-room hotel with 4 mailboxes and a few thousand emails a week.

It replaces one job: "read the inbox, work out what each email is, and pass it to the right
person". It does not replace the answering. The answering stays with your team, helped by the
agents in the pack, and only after a person approves.

It also works for a hotel that has one mailbox only. List one entry under `mailboxes:` and the
rest of the setup is the same.

## How it works

The router runs a short loop every 2 minutes. Most of the loop is plain rules. The model is
asked only about the emails no rule recognised, and it is asked to sort, never to write.

```mermaid
flowchart TD
    A[Every 2 minutes] --> B[Read unread mail of every mailbox, read-only]
    B --> C{Already seen?}
    C -- yes --> Z[Skip]
    C -- no --> D{Auto-reply, our own mail, newsletter?}
    D -- yes --> E[Ignore: no file]
    D -- no --> F{A rule matches?}
    F -- "OTA sender, thread we sent, quote token, supplier bill" --> H
    F -- no --> G[One model call: what is this?]
    G --> H{Does it need a person?}
    H -- "legal, safety, press, complaint, unsure, agent not running" --> I[human/ file with the reasons]
    H -- no --> J[queue/agent/ file, flagged when a person must decide]
    I --> K[Digest every morning]
    J --> K
```

**The order of a decision**

1. **Prefilter.** Automatic replies, bounces, bulk mail, your own mail and newsletters are
   ignored. Booking-site notices are never ignored.
2. **Rules.** First match wins: a booking-site sender, a reply in a thread an agent started, a
   quote reference such as `[Q-ENQ-20260602-0007]`, a supplier bill, a person-only word.
3. **The model.** One question: which of 29 intents is this, and how sure are you?
4. **Does it need a person?** Plain rules over the answer. Legal words, safety, press, data
   requests, card disputes and staff complaints always go to a person. Below 0.60 confidence goes
   to a person. From 0.60 to 0.80 the agent drafts and a person decides. Five rooms or ten
   guests goes to the group desk. An agent that is not running never receives mail.

**Modes**

| Mode | What happens |
|---|---|
| `shadow` (default) | The router reads, sorts and writes handoff files. It builds the digest and saves it. It sends nothing. |
| `live` | The same, and the staff digest is emailed to your own team. The router still never writes to a guest. |

**What runs when**

| Job | Command | Cadence (from `config/agent.yaml`) |
|---|---|---|
| `route` | `python3 tools/run.py --once` | every 2 minutes |
| `reap` | `python3 tools/run.py --reap-only` | every 5 minutes |
| `digest` | `python3 tools/digest.py --kind morning` | daily at `router.digest_hour` (8) |
| `digest_afternoon` | `python3 tools/digest.py --kind afternoon` | daily at 14:00 (optional) |

`reap` is housekeeping: it puts back files an agent claimed but never finished, sends stale
files to a person, re-routes files an agent returned, and deletes old done files.

**The shared folder.** The router and the eight agents hand emails to each other as small files
in one folder. No server, no database. The contract is called inbox-handoff/1. This repo holds the
router side and the shared code in `tools/handoff.py`. `workflows/30-handoff-folder.md` explains
every sub-folder, and `docs/how-it-works.md` has the full design and the decisions taken.

```
inbox-handoff/
  CONTRACT                      one line: inbox-handoff/1
  router.heartbeat.json         the router: "I ran at this time"
  agents/<code>.heartbeat.json  each agent: "I ran at this time"
  claims/<dedup_key>.json       who owns one email (exactly one owner)
  threads/<thread_key>.json     a message an agent sent, and which agent
  queue/<code>/<id>.json        waiting for an agent (the router writes)
  claimed/<code>/<id>.json      an agent took it
  done/<code>/<date>/<id>.json  an agent finished it, with the result
  returned/<id>.json            an agent said "not mine": the router re-routes it
  human/<id>.json               a person must handle it in the mailbox
  quotes/<quote_id>.json        a quote a person approved for a guest
  attachments/<dedup_key>/...   attachment files, saved once
```

## What you need

A checklist. Only the first two items are needed to try it.

- [ ] A computer with Python 3.11 or newer (`python3 --version`).
- [ ] This repo, cloned or downloaded. Nothing else for the demo: no account, no key.
- [ ] To run it on your own mail: the address, an **app password** and the IMAP host of each
      mailbox the team reads. An app password is a separate password your mail provider
      issues for one program. Google, Microsoft and Fastmail all have them.
- [ ] A way to reach a model: your own Claude Code session (nothing extra to buy), the
      `claude` command on your own login, or your own Anthropic API key.
- [ ] A list of your suppliers (name and email domain) and your VIP guests. Optional but useful.
- [ ] The other eight Inbox Engine repos, if you want the agents too. Optional.

Time: the demo takes 5 minutes. Connecting 4 mailboxes takes about an hour, most of it spent
creating app passwords. A careful first week of checking the lists takes a few minutes a day.

## Quick start (5 minutes, no credentials)

```bash
git clone <this repo> inbox-router-ai
cd inbox-router-ai
make setup
make demo
```

`make setup` creates a virtual environment, installs one small library and copies the example
config files. `make demo` sorts 26 sample emails in 4 mailboxes of an invented hotel, The
Marlow House. It uses the `mock` model and its own folder, so it needs no credentials and
touches nothing real.

What you should see (shortened; the digest date is today's date):

```text
Inbox Router demo - sample emails in 4 mailboxes (fixtures/emails/), handoff folder data/demo-handoff/

mailbox      goes to    email                                         why
reservations enquiry    Rates for 3 nights in June                    rate_availability 0.93
reservations enquiry    Weekend rate question                         rate_availability 0.90
reservations changes    Change our dates, booking MH-48213            date_change 0.92
reservations changes    Late check-out on Sunday?                     late_checkout 0.89
reservations ota        Booking.com: reservation 4417720031 was canc  rule ota_sender
reservations ota        Expedia guest disputes a charge for reservat  rule ota_sender
reservations enquiry*   Zimmerpreise im August                        guest wrote in German, not in hotel.languages
reservations enquiry    Re: Your quote for 12-15 June [Q-ENQ-2026060  rule quote_token
reservations groups     Re: Group rate proposal for the Eze family r  rule thread_match
reservations ignore     Out of office: Re: Your quote                 automatic mail (auto-reply, bounce or bulk)
reservations human      Complaint about the front desk                complaint about a member of staff
sales        groups     Group stay for 24 people in May               group_booking 0.94
sales        groups     Corporate rate for 40 nights a year           corporate_rate 0.90
sales        invoices   Invoice INV-2041 for May linen service        rule supplier_bill
sales        groups     Rooms for a wedding party                     5+ rooms: group desk
sales        ignore     This week in hotel tech                       newsletter
events       events     Wedding enquiry, 120 guests, September        event_wedding 0.95
events       events     Two meeting rooms in March                    event_meeting 0.92
info         concierge  Airport transfer on Friday                    transfer 0.93
info         concierge  Dinner table for 6 on arrival night           table_booking 0.92
info         concierge* Our anniversary stay                          sender is on the VIP list
info         human      Question                                      not sure what this is
info         enquiry*   Staying with you in July                      confidence 0.72 is below 0.80
info         human      Application: night receptionist               job application: a person answers this one
info         ignore     Copy: reply sent to Dana Whitfield            our own mail
info         changes*   Cancel my booking and refund please           a refund or an exception to the policy is mentioned
(* = an agent drafts, a person decides)

reaper: queued: re-routed to changes: [demo stand-in] this looks like a change request
stand-in agents finished 20 files (demo only, no drafts) and returned 1.

Files in the handoff folder (folder: count per agent)
  queue    -
  claimed  -
  done     changes 4, concierge 3, enquiry 4, events 2, groups 4, invoices 1, ota 2
  returned -
  human    human 3

The Marlow House: inbox digest, 2026-11-26 (morning)

...


Nothing was sent, marked as read, moved or deleted: mode is shadow, and the router never replies.
Next: `make review` for the items that need a person, or read workflows/10-route.md.

DEMO OK - 26 emails processed: 20 routed to agents, 3 to a person, 3 ignored, 0 drafted, 0 sent (shadow)
```

How to read the table:

- The column "goes to" is an agent code (`enquiry`, `groups`, `events`, `changes`, `ota`,
  `concierge`, `invoices`), `human` (a person) or `ignore` (no file at all).
- A `*` after the destination means "an agent drafts, a person decides".
- The "why" column is the rule that matched, or the model's intent and confidence, or the
  plain-words reason a person is needed.
- The demo includes stand-in agents. They claim and finish some files so you can see the digest
  and the report. They write no drafts and they are labelled "demo stand-in" everywhere.
  One of them returns a file so you can watch the router re-route it.

Next: look at the files, then the list for a person.

```bash
make handoff-status
make review
make report
```

The demo uses the folder `data/demo-handoff/` and its own database. It never touches a shared
folder, so you can run it as often as you like.

## Set up with Claude Code

Open Claude Code in this folder (`claude`) and paste one prompt per phase. Your Claude session
reads `CLAUDE.md` first and follows the workflow named in each prompt.

**Phase 1: install and see it work**

> Follow `workflows/00-setup.md` steps 1 and 2. Run `make setup` and `make demo`, then explain
> in plain words what the table shows. I run a hotel, I am not a developer.

**Phase 2: describe the hotel and the mailboxes**

> Follow `workflows/00-setup.md` steps 2 to 4. Ask me for the hotel name, time zone, currency,
> the languages my team reads, the mailboxes my team reads (address and what each usually
> receives), my main suppliers and my VIP guests. Fill in `config/hotel.yaml`,
> `config/agent.yaml`, `knowledge/suppliers.csv` and `knowledge/vip.csv`. Do not guess any
> value. Do not ask me to paste a password into the chat.

**Phase 3: connect the mailboxes**

> Follow `workflows/00-setup.md` step 5. Tell me how to create an app password for my mail
> provider. I will type each password into `.env` myself. Then run `make doctor` and explain
> every line that is not `ok`.

**Phase 4: a dry run on real mail**

> Follow `workflows/10-route.md` steps 1 and 2. Run `make run ARGS="--dry-run"` and walk me
> through the table: where would each email go, and why? Tell me which routes look wrong to
> you and which rule or list would fix them.

**Phase 5: let it run**

> Follow `workflows/10-route.md`, then `workflows/20-digest.md`. Run `make run`, show me
> `make review`, and print the digest. Then run `make schedule ARGS="--all"` and explain the
> lines for my kind of computer. Do not install anything without asking me.

**Phase 6: the other agents (optional)**

> Follow `workflows/30-handoff-folder.md`. Create the shared folder with `make handoff-init`
> and explain how to clone the eight other Inbox Engine repos next to this one.

**Phase 7: go live (only when you are ready)**

> Follow `workflows/90-go-live.md`. Check every item with me and tell me honestly which ones
> are not true yet. Do not change `mode` until I say so.

If `llm.provider` is `interactive` (the default), the router parks each question for your
Claude session instead of calling a model. `make run` then stops with exit code 3. That is not an
error: your Claude session reads `data/pending/<id>.prompt.md`, writes `<id>.answer.json`, and
you run the same command again. It costs nothing extra and you see how the router thinks.

## Connect your systems

The router needs one thing: a mailbox it can read. Details and exact variable names are in
`docs/integrations.md`. Check everything with `make doctor`.

| Connector | Status | Notes |
|---|---|---|
| Email, `imap` | **universal** | IMAP read, SMTP send. Works with any provider. Several mailboxes. |
| Email, `mock` | universal | the sample emails of `make demo` |
| Email, `gmail` | built | one mailbox only, optional |
| Handoff folder | **universal** | local files, no network |
| Sheets, `csv` | universal | optional export of the routes |
| PMS | not used | the router never reads or writes your PMS |
| Messaging | not used | the router never sends a chat message |

### Email, several mailboxes

Set `systems.email.adapter: imap` in `config/hotel.yaml`. List the mailboxes in
`config/agent.yaml`:

```yaml
mailboxes:
  - {name: reservations, address: reservations@example.com, env_prefix: ""}
  - {name: sales, address: sales@example.com, env_prefix: "SALES_"}
```

Each mailbox reads its own login from `.env`. An empty prefix reads the plain variables. A
prefix such as `SALES_` reads `SALES_EMAIL_ADDRESS`, `SALES_EMAIL_PASSWORD`, `SALES_IMAP_HOST`
and so on, and never falls back to the plain ones.

```bash
EMAIL_ADDRESS=reservations@example.com
EMAIL_PASSWORD=your-app-password-here
IMAP_HOST=imap.example.com
SALES_EMAIL_ADDRESS=sales@example.com
SALES_EMAIL_PASSWORD=your-app-password-for-sales
SALES_IMAP_HOST=imap.example.com
```

Test it with `make doctor`. Each mailbox has one row that logs in through the same code the run
loop uses.

What the router does to a mailbox: it opens it read-only and reads unread mail. It never sets
a flag, never moves a message, never adds a label and never deletes anything. It keeps the
headers it needs (`Message-ID`, `In-Reply-To`, `References`, `Auto-Submitted`, `List-Unsubscribe`
and a few more) and saves attachments up to 15 MB each, without ever opening them.

### Supplier and VIP lists

```bash
cp knowledge/suppliers.example.csv knowledge/suppliers.csv
cp knowledge/vip.example.csv knowledge/vip.csv
```

`knowledge/suppliers.csv` (columns `name,domain,email`): mail from a listed supplier goes to the invoices agent
without a model call. `knowledge/vip.csv` (columns `name,email,note`): a VIP guest's email always has a person
look at the draft.

### The model

| `llm.provider` | How it works | Needs |
|---|---|---|
| `interactive` | parks each question for your Claude Code session (default) | your open Claude Code session |
| `claude-code` | runs the `claude` command on your own login | Claude Code installed and logged in |
| `anthropic` | calls the API | your own `ANTHROPIC_API_KEY` |
| `mock` | canned answers from `fixtures/expected/` | nothing (demo and tests) |

## Run it

```bash
make run                         # one pass over every mailbox
make run ARGS="--dry-run"        # print where each email would go, write nothing
make run ARGS="--limit 20"       # at most 20 emails per mailbox
make run ARGS="--reap-only"      # only the housekeeping
make watch                       # keep running every 2 minutes
make review                      # the emails that need a person
make digest                      # the digest now
make handoff-status              # files per folder, which agents are running
make report                      # how much was handled before a person was needed
```

The last line of `make run` says what happened, for example:

```text
26 emails processed: 20 routed to agents, 3 to a person, 3 ignored, 0 drafted, 0 sent (shadow)
```

Running it a second time processes nothing new: every email is one item with one key.

### The list for a person

`make review` lists every email the router kept for a team member, with the reason. Read one
with `python3 tools/review.py show <id>`. When a person has dealt with it in the mailbox, run
`python3 tools/review.py handled <id>`. If it should have gone to an agent, run
`python3 tools/review.py reroute <id> <agent>`. The router has no draft to approve because it
never writes one.

### The morning digest

`make digest` builds the digest. The schedule runs it every morning at `router.digest_hour`,
and optionally again at 14:00. It lists what came in, where it went, what needs a person and
which drafts wait for the team's OK. It is always saved to `data/exports/digest-<date>.md`. It is
emailed to `contacts.escalation_email` only in live mode with `digest.send: true`.

### Scheduling

`make schedule ARGS="--all"` prints one snippet per job, with absolute paths, from the
`schedule:` block of `config/agent.yaml`. Paste it where its first line says.

```bash
make schedule ARGS="--all"                      # cron, for Linux or a Mac that stays awake
make schedule ARGS="--all --target launchd"     # macOS
make schedule ARGS="--all --target systemd"     # Linux with systemd
```

Start with passes you run by hand. Add the schedule after a few days of watching the dry run.

### Subscription or API, honestly

`interactive` and `claude-code` use your Claude Code subscription. That is the cheapest way to
start. A personal subscription is meant for interactive use, and Anthropic's usage policy and
rate limits apply to automated use of it. A few scheduled passes a day are a normal way to work.
A busy inbox every 2 minutes, around the clock, may meet rate limits. For production volume,
use `anthropic` with your own API key. Because rules handle most email, the model sees only the
emails no rule recognised, with effort `low`.

## Go live

For this agent, going live changes one thing: the staff digest is emailed to your own team.
The router never emails a guest, a supplier or a provider, in any mode. Handoff files are
written in shadow mode already, so the agents can run in shadow while the router feeds them.

Before you flip `mode: live`, check (the full list is in `workflows/90-go-live.md`):

- [ ] `make doctor` has no `FAIL`.
- [ ] Real mailboxes are connected and each `mailbox` row is `ok`.
- [ ] At least 3 days of real passes, and the team read the digest every morning.
- [ ] You checked the routes on a real sample (`make run ARGS="--dry-run"`).
- [ ] `contacts.escalation_email` is your team's own address.
- [ ] You ran `python3 tools/review.py stale` once (a no-op here, but the same step in every repo).
- [ ] You read `docs/safety.md`.

Then set `digest.send: true` in `config/agent.yaml` and `mode: live` in `config/hotel.yaml`.
Keep `send_email` in `review.require_approval_for`: the other agents depend on it.

The kill switch: `mode: shadow` in `config/hotel.yaml`, or `AGENT_MODE=shadow` in `.env`. The
next digest is saved and not emailed.

## Guardrails and safety

Full detail in `docs/safety.md`. The short version.

**What it will not do.**

- Reply to anyone. The router has no code that writes to a guest, a supplier or a provider.
- Mark an email as read, move it, label it or delete it. Your mailbox stays as your team left it.
- Send anything while `mode: shadow`. The one email it could send is the staff digest, and the
  write guard blocks it in shadow mode.
- Accept a config that lets an agent send to a guest. `autonomy: send` is refused with one line.
- Guess quietly. A low-confidence answer is never routed silently: 0.60 to 0.80 goes to an agent
  with a person deciding, below 0.60 goes to a person.

**What always goes to a person**, whatever the model says (`needs_person.human_only` in
`config/agent.yaml`):

- a legal threat or a lawyer
- an injury or a safety problem
- a complaint about a member of staff
- a press or media enquiry
- a data-protection request
- a chargeback or card dispute
- a death or a medical emergency
- an intent no agent handles: complaint, feedback, job application, sales pitch, general question

One exception is on purpose: an email from a booking-site sender (OTA) goes to the OTA agent
even when it mentions a dispute. The OTA agent flags it for your front office.

**Rules beat the model, and a missing agent never swallows mail.** The model cannot override a
person-only trigger. If an agent's heartbeat is older than `handoff.agent_stale_minutes`, the
email goes to a person with the reason "inbox-<agent>-ai is not running".

**Data handling.** Everything lives on your own machine: `data/agent.db`, `data/logs/`,
`data/exports/` and the handoff folder. There is no cloud service behind this repo and no
telemetry. Card numbers and IBANs are redacted on ingestion (`core/redact.py`) before anything
is stored, logged, shown to a model or written to a handoff file. With `llm.provider:
anthropic` or `claude-code`, the model sees the first 4,000 characters of the email body and the
sender, subject and attachment names. With `mock` or `interactive`, nothing leaves your machine.
`privacy.retention_days` limits how long items stay in the database, and `handoff.retention_days`
how long done files, claims and attachments stay in the folder.

**AI disclosure (EU AI Act, Article 50).** The router writes nothing a guest reads. The agents
that draft replies add a short line to the guest's email through the signature file in their own
`knowledge/` folder, for example: "This reply was prepared with AI assistance and reviewed by our team. Reply to this
message any time to reach a person directly." Keep the escape hatch in the sentence.

**Your mailboxes.** Passwords live in `.env` and nowhere else. Use an app password per mailbox.
You can revoke it at any time without touching the account.

## Sub-agents in this repo

None. The Inbox Router is a single agent and has no coach layer. It feeds eight agents that live
in their own repos and read the same handoff folder. See `docs/sub-agents.md` for the table.

| Agent code | Repo | Gets |
|---|---|---|
| `enquiry` | inbox-enquiry-ai | rate and availability questions, new booking requests |
| `groups` | inbox-groups-ai | groups, corporate rates, 5 or more rooms or 10 or more guests |
| `events` | inbox-events-ai | weddings, meetings, other events |
| `changes` | inbox-changes-ai | date change, cancellation, late check-out, early check-in, room or name change |
| `ota` | inbox-ota-ai | notices from booking sites |
| `concierge` | inbox-concierge-ai | pre-arrival requests, transfers, tables, special occasions, provider replies |
| `follow_up` | inbox-follow-up-ai | nothing from the router in v1; it reads approved quotes |
| `invoices` | inbox-invoices-ai | supplier invoices, statements, payment reminders |

## Customising

Almost everything is a plain-text file you can edit.

| To change | Edit | Then |
|---|---|---|
| which mailboxes are read | `mailboxes:` in `config/agent.yaml` | `make doctor` |
| which senders are booking sites | `ota.sender_domains` | `make run ARGS="--dry-run"` |
| which words always go to a person | `needs_person.human_only` | `make run ARGS="--dry-run"` |
| what counts as a refund request | `needs_person.with_draft.refund_policy` | same |
| the size of a group | `groups.min_rooms`, `groups.min_guests` | same |
| how sure the sorter must be | `router.min_confidence`, `router.floor_confidence` | same |
| where an intent goes | `agent_map:` in `config/agent.yaml` | `make doctor` |
| suppliers and VIP guests | `knowledge/suppliers.csv`, `knowledge/vip.csv` | next pass |
| what the sorter is told | `prompts/classify.md` | `make run ARGS="--dry-run"` |
| when jobs run | `schedule:` | `make schedule ARGS="--all"` |
| which hours the digest runs | `router.digest_hour`, `router.digest_second_at` | `make schedule ARGS="--all"` |

A hotel that runs the front desk agent can send general questions there by setting
`general_question: front_desk` under `agent_map:`, once that repo reads the handoff folder.
Today it does not, and `make doctor` refuses an agent code that does not exist.

**Adding a language.** The router needs no translation. It only needs to know which languages
your team reads: put them in `hotel.languages` in `config/hotel.yaml`. An email in any other
language goes to the right agent with a person deciding.

**Adding a rule.** Rules live in `tools/router.py`. Ask your Claude session: "Read
`tools/router.py` and `docs/how-it-works.md`. Add a rule that sends emails from
<sender> to <agent>, with a test in `tests/test_router_decisions.py`." Run `make test`.

## Troubleshooting and FAQ

Full table: `workflows/99-troubleshooting.md`. The common ones:

**`make run` stops with exit code 3.** Not an error. `llm.provider: interactive` parked a question
for your Claude session. Answer the prompt file it names, then run the same command again.

**Every email goes to a person with "not running".** No agent has a fresh heartbeat. That is
the safe behaviour. Start the agents (`make handoff-status` shows which are missing), or work
with the router alone and treat the list as your sorted inbox.

**A mailbox says `set SALES_IMAP_HOST`.** A prefixed mailbox reads only its own variables.
Add the `SALES_` variables to `.env`.

**`make doctor` exits 1 on a fresh clone.** Expected. It fails on the placeholder hotel name
until you edit `config/hotel.yaml`.

**Does it read my old mail?** On the first pass of a mailbox it looks back 3 days
(`router.first_run_days`) and only unread mail. After that it asks for mail since the last date
it saw. Every email is one item with one key, so nothing is processed twice.

**Does it change my mailbox?** No. It opens the mailbox read-only. There is no code for flags,
moves, labels or deletes.

**Why did an email go to a person?** `python3 tools/review.py show <id>` prints the reasons in
plain words. Every decision is also one line in `data/logs/<date>.jsonl`.

**An email was sent to two of my addresses.** It is routed once. The second copy is skipped, so
no agent drafts twice.

**Can I run it without the other agents?** Yes. Mail for an agent that is not running goes to a
person. The list from `make review` and the digest work on their own.

**Can an agent run without the router?** Yes. Each agent in the pack can read its own mailbox
and run its own check. The router is optional.

## Measuring the benefit

`make report` shows, from the router's own records and the agents' results:

- emails in, enquiries answered, drafts to approve, escalations (the four tiles of the dashboard)
- the share of emails handled before a person was needed, counted only once an agent has
  written its result
- the split per mailbox and per destination
- the median minutes from arrival to the agent's result
- the number of model calls and tokens

```bash
make report
python3 tools/report.py --days 30
python3 tools/report.py --json
python3 tools/report.py --csv
```

While the `mock` mailbox is on, the report says "computed from the shipped sample fixtures,
not your property". `docs/benefits.md` explains each number and the caveats. To measure the
time saved, ask the person who sorted the inbox to note the minutes for one week before and one
week after. The report tells you how much mail was handled. Only a stopwatch tells you how much
time it saved.

## About

Built by [TH1](https://th1.ai) - we build and run AI agents for independent hotels. This repo is
free to use, modify and self-host under the MIT licence (see `LICENSE`).

### Other agents in the pack

This repo is part of the Inbox Engine pack: 1 router and 8 agents that share one handoff folder
(contract inbox-handoff/1, implemented in `tools/handoff.py`). Each repo also works on its own.

| Repo | Job |
|---|---|
| [inbox-enquiry-ai](https://github.com/th1-ai/inbox-enquiry-ai) | answers rate and availability emails with a priced quote draft |
| [inbox-groups-ai](https://github.com/th1-ai/inbox-groups-ai) | turns group and corporate requests into priced group quotes |
| [inbox-events-ai](https://github.com/th1-ai/inbox-events-ai) | drafts wedding and meeting proposals |
| [inbox-changes-ai](https://github.com/th1-ai/inbox-changes-ai) | date changes, cancellations and small booking edits, policy checked first |
| [inbox-ota-ai](https://github.com/th1-ai/inbox-ota-ai) | matches Booking.com and Expedia notification emails to the PMS |
| [inbox-concierge-ai](https://github.com/th1-ai/inbox-concierge-ai) | pre-arrival requests: transfers, tables, special occasions |
| [inbox-follow-up-ai](https://github.com/th1-ai/inbox-follow-up-ai) | follows up quotes nobody answered, on day 2 and day 5 |
| [inbox-invoices-ai](https://github.com/th1-ai/inbox-invoices-ai) | routes supplier bills to accounts |

**How they connect.** Clone the repos side by side in one parent folder, so that
inbox-router-ai, inbox-enquiry-ai and the others sit next to each other. They all default to the
same shared folder, inbox-handoff next to them (`handoff.dir` in `config/agent.yaml`), which the
router creates with its own handoff-init step. The router writes work there and each agent takes its
own share. When the router is not running, an agent falls back to its own intake (`intake.mode: auto`).

Want it run for you, tuned to your property, with someone accountable for the result?
[Talk to TH1](https://th1.ai).

**Changelog**

- v1.0 - initial release: the router, the handoff contract, 4 mailboxes, the morning digest, the
  report, and the sample inbox of The Marlow House.
