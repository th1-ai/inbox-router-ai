# Workflow: route the inbox

Objective: read every new email in every mailbox, decide where it goes, write the handoff
file, and tell the team what needs a person. Run it every 2 minutes on a schedule, or by hand.

## Inputs

- `config/agent.yaml`: `mailboxes:`, `router:`, `ota:`, `groups:`, `needs_person:`, `handoff:`
- `knowledge/suppliers.csv` and `knowledge/vip.csv`
- the shared folder (`handoff.dir`), which holds the agent heartbeats, `threads/` and `quotes/`

## Steps

1. **Look before you run.**
   ```bash
   make doctor
   make run ARGS="--dry-run"
   ```
   The dry run prints a table: mailbox, destination, subject, why. A `*` after the
   destination means "an agent drafts, a person decides". Nothing is written.

2. **Run one pass.**
   ```bash
   make run
   ```
   The last line says how many emails were processed, routed to agents, sent to a person and
   ignored. Exit code 3 is not an error: with `llm.provider: interactive` the router is waiting
   for you to answer a parked question (step 3).

3. **Answer a parked question (interactive provider only).** Read the prompt file named in the
   message (`data/pending/classify-<id>.prompt.md`). Write your answer as JSON to the
   `.answer.json` path, matching `data/pending/*.schema.json`. Nothing else in the file. Then
   run `make run` again. You are only sorting: never draft a reply. If you are not sure, give
   a low `confidence`. The router will send a low-confidence email to a person.

4. **Check the result.**
   ```bash
   make handoff-status
   make review
   ```
   `make handoff-status` counts the files in each folder per agent. `make review` lists the
   emails waiting for a person, with the reason.

5. **Read the log when a decision looks wrong.** Every decision is one line in
   `data/logs/<date>.jsonl`, for example
   `3f9a... reservations llm:rate_availability 0.91 -> enquiry (needs_person: no)`.

## What the router decides

- **Ignored:** automatic replies, bounces, bulk mail, our own mail, newsletters. No file.
- **Rule routes:** an OTA sender, a reply in a thread we sent, a `[Q-ENQ-...]` quote token, a
  supplier bill.
- **A person (`human/`):** a legal threat, a safety problem, a complaint about staff, press, a
  data request, a card dispute, a death or medical emergency, confidence below 0.60, an intent
  with no agent (complaint, job application, general question), or an agent that is not running.
- **An agent, with `needs_person: true`:** confidence 0.60 to 0.80, a language the team does not
  read, a VIP, a refund or exception, a colleague already in the thread.

## Edge cases

- **An agent shows as "not running".** Its heartbeat is older than `handoff.agent_stale_minutes`.
  The mail goes to a person on purpose. Start that agent and the next emails flow.
- **A mailbox fails to log in.** The other mailboxes still run, the failing one is named on
  stderr, and the exit code is 1. `make doctor` says which variable is missing.
- **A wrong route.** Send it on with `python3 tools/review.py reroute <id> <agent>`, and add a
  rule or a list entry so it does not repeat (`config/agent.yaml`, `knowledge/*.csv`).
- **Never** mark mail as read, move it or reply from here. The router has no such feature.
