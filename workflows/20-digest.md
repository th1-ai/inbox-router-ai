# Workflow: the morning digest

Objective: every morning the team sees what came in, where it went and what waits for them.
Run it from the schedule (`digest`, at `router.digest_hour`; optionally `digest_afternoon` at
14:00) or by hand.

## Steps

1. **Build it.**
   ```bash
   make digest
   ```
   It prints the digest and saves it to `data/exports/digest-<date>.md`. A second run on the
   same day and kind does nothing ("already exists"). The afternoon digest is
   `make digest ARGS="--kind afternoon"`.

2. **Read the three lists.**
   - **Needs a person:** emails in `human/` that nobody marked handled, with the reason.
   - **Drafts waiting for your OK:** per agent, from the agents' `done/` files. It lists only
     drafts the team has not yet approved, edited, rejected or sent.
   - **Agents not running:** agents without a fresh heartbeat.

3. **Email it (optional).** The digest goes to `contacts.escalation_email` only when
   `digest.send: true` in `config/agent.yaml` and `mode: live`. In shadow mode the send is
   blocked by the guard, and the saved file is the digest. Say so to the hotel; do not work
   around it.

4. **Preview without saving.** `make digest ARGS="--dry-run"`.

## Edge cases

- The digest says "Needs a person (0)" and "Drafts waiting (0)" on a quiet day: that is right.
- A draft the team already handled still shows up: the agent updates its `done` file when the
  team approves or sends. Until the agent runs again, the old state stays.
- To mark an email handled: `python3 tools/review.py handled <id>`.
