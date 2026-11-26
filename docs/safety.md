# Guardrails and safety

The Inbox Router reads your hotel's mailboxes. It never replies to anyone, and it never marks
an email as read, moves it or deletes it. Everything below is built in, not optional. This
page explains what it does and what is left for you to decide.

## The two modes

| Mode | What happens |
|---|---|
| `shadow` (default) | The router reads, sorts and writes handoff files (internal state, not sends). It builds the digest and saves it to `data/exports/`. It **never** sends an email, because the one it could send, the staff digest, is blocked. |
| `live` | The same, plus the digest is emailed to your own team when `digest.send: true`. The router still never writes to a guest, a supplier or a provider. |

`mode` lives in `config/hotel.yaml`. It is a global kill switch: flipping it back
to `shadow` stops the digest email on the next run, with no other change.
`config/agent.yaml` can be stricter than `hotel.yaml`, never looser.

Two more brakes:

- `make run ARGS="--dry-run"` prints where every email would go and writes no item,
  no handoff file, no claim and no cursor, even in live mode. It still adds one
  `runs` row (flagged `dry_run`) and the log lines. Use it when you change a rule.
- `review.require_approval_for` in `config/hotel.yaml` lists the actions that
  need a human even in live mode. The defaults are `send_email`, `send_message`,
  `pms_write`, `payment`, `publish`. Shortening that list is how you hand the
  agent more rope, one action at a time.

Every outbound action in the codebase goes through one function,
`core/review.py:assert_write_allowed`. There is no second path.

## What reaches a person, and why

The router sorts. It never answers anyone. Every email it is not sure about, and every email
that carries a risk, goes to a person with the reason written down.

Always a person, never an agent (`needs_person.human_only` in `config/agent.yaml`):

- a legal threat or a lawyer
- an injury or a safety problem
- a complaint about a member of staff
- a press or media enquiry
- a data-protection request (access, erasure)
- a chargeback or card dispute
- a death or a medical emergency
- anything the sorter is less than 0.60 sure about ("not sure what this is")
- an intent that has no agent in this pack: complaint, feedback, job application, sales pitch,
  general question, other

An agent drafts, but a person decides (`needs_person: true`, the agent's item lands as
"needs a person"): confidence from 0.60 to 0.80, a guest who wrote in a language your team
does not read, a sender on your VIP list, a refund or an exception to a policy, a colleague
already in the thread.

Rules beat the model. The model can never override a person-only trigger, and a missing agent
never swallows mail: if an agent has no fresh heartbeat, the email goes to a person.

```bash
make review                              # what is waiting for a person
python3 tools/review.py show <id>        # the email and the reasons
python3 tools/review.py handled <id>     # a person dealt with it in the mailbox
python3 tools/review.py reroute <id> <agent>
```

## What the agent will not do

- Reply to anyone. The router has no way to write to a guest, a supplier or a provider.
- Mark an email as read, move it, label it or delete it. The mailbox stays as your team left it.
- Send anything while `mode: shadow`. The one email it could send, the staff digest, is blocked.
- Accept a config that lets an agent in the pack send to a guest: `autonomy: send` is refused
  with one readable line.
- Take a payment, issue a refund, or move money. Payment adapters are read-only
  by design.
- Invent a fact that is not in `knowledge/` or in the data it was given. When it
  is not sure, it queues the item as `needs_human` instead of guessing.
- Argue. Complaints, refund requests, legal or medical topics, and anything that
  reads as distressed go straight to a person.

## Data handling

**What leaves your machine.** With `llm.provider: anthropic` or `claude-code`,
the prompt goes to Anthropic. That prompt contains the guest message and the
relevant property facts. With `llm.provider: mock` or `interactive`, nothing
leaves the machine at all.

**What is stored, and where.** Everything lives in `data/` inside this folder:
`agent.db` (SQLite), `logs/*.jsonl`, `exports/`. `data/` is gitignored. There is
no cloud service behind this repo and no telemetry.

**Card numbers are redacted on the way in.** Every inbound message passes through
`core/redact.py` before it is stored, logged or put into a prompt. A payment card
number is replaced with `[CARD REDACTED ****1234]`, and labelled CVC and expiry
values in the same message go with it. Detection requires a real card prefix and
a valid Luhn checksum, so booking references and door codes survive. IBANs are
masked the same way. Nothing you can do in config turns this off.

**Retention.** `privacy.retention_days` (default 365) is how long processed items
stay in the database. Deleting `data/agent.db` deletes everything the agent knows.

## GDPR, in practice

If you are in the EU or handle EU guests' data, the short version:

- **You are the controller.** This software runs on your machine, under your
  control, on your data. TH1 does not receive it.
- **Your model provider is a processor.** If you use the `anthropic` or
  `claude-code` provider, Anthropic processes guest data on your behalf. Check
  their data processing terms and record them in your processing register.
- **Purpose and minimisation.** The agent sees the message and the property facts
  it needs. Do not put staff phone numbers, card data or full guest histories in
  `knowledge/`.
- **Right to erasure.** A guest asking to be deleted means removing their rows
  from `data/agent.db` and any exported CSVs. Ask your Claude session:
  *"Delete every item in data/agent.db whose payload mentions this email address,
  and tell me how many rows you removed."*
- **Retention.** Set `privacy.retention_days` to what your own policy says, not
  to the default.

This is a practical summary, not legal advice.

## Telling guests they are talking to AI

The EU AI Act (Article 50) requires that a person is told when they are
interacting with an AI system, unless it is obvious. Whether it applies to you
depends on where you and your guests are, but it is good practice everywhere and
guests react well to it.

Add a line like this to the signature of any message the agent sends
(`knowledge/signature.md`):

> This reply was prepared with AI assistance and reviewed by our team. Reply to
> this message any time to reach a person directly.

The router sends no guest message, so this line matters for the agents that draft replies
(the other eight repos of the pack). If you run one of them in live mode, say so plainly:

> This reply was written by our AI assistant. If you would rather speak to a
> person, just say so and we will take over.

Keep the escape hatch in the sentence. A guest who wants a human should never
have to work out how to get one.

## Subscription or API: an honest note

Two ways to pay for the reasoning:

**Your Claude Code subscription** (`llm.provider: claude-code` or `interactive`).
Flat monthly cost, no per-message billing. This is genuinely the cheapest way to
run a small hotel's agent.

The caveat, plainly: a personal Pro or Max subscription is intended for
interactive use, and Anthropic's usage policy and rate limits apply to automated
use of it. A handful of scheduled runs a day is a normal way to work. Pointing
a busy inbox at it around the clock is not, and you will hit rate limits at the
worst moment. Read the terms and decide for yourself.

**The Anthropic API** (`llm.provider: anthropic`). Pay per token, no ambiguity
about automated use, proper rate limits, and usage you can attribute. This is
the right answer for production volume. `make report` shows the number of model
calls and the tokens used; your provider's dashboard shows the price.

Start on the subscription while you are learning what the agent does. Move to the
API when it becomes part of how the hotel runs.

## If something goes wrong

1. `mode: shadow` in `config/hotel.yaml`, or `AGENT_MODE=shadow` in `.env`. Every
   outbound action stops on the next pass.
2. Remove the schedule (`crontab -e`, `launchctl unload`, or
   `systemctl disable --now <slug>.timer`).
3. `make doctor` to see what the agent thinks its state is.
4. `data/logs/*.jsonl` has every decision, with the run id, in order.
