---
name: inbox-router-ai
description: Run the Inbox Router ("The Switchboard"): sort the hotel inbox, hand emails to the right agent or to a person, and show what needs a person. Use when the user asks to run the router, route the inbox, see what needs a person, build the morning digest, or check how many emails were handled. Trigger phrases: "/inbox-router-ai", "route the inbox", "what needs a person", "morning digest", "who is not running".
---

# inbox-router-ai

Runs the Inbox Router and works the list of emails that need a person. Everything happens from the repo
root; every command below exists and works.

## Before anything else

Read `README.md` if you have not this session, and `workflows/10-*.md` for the
main loop. If the user has never run this agent, start at `workflows/00-setup.md`
instead and walk them through it.

## The loop

**1. Check the agent is healthy.**

```bash
make doctor
```

Any `FAIL` line has a fix hint. Fix it before going further. `WARN` lines are
worth mentioning but do not stop the run.

**2. Run one pass.**

```bash
make run                        # one pass over new work
make run ARGS="--limit 5"       # just the first five items
make run ARGS="--dry-run"       # compute everything, write nothing
```

If `llm.provider` is `interactive`, the run will stop with exit code 3 and park
prompts in `data/pending/`. That is expected. Read each `*.prompt.md`, write your
answer as JSON to the matching `*.answer.json` following the schema exactly, then
run the same command again.

**3. Show what needs a person.**

```bash
make review
python3 tools/review.py show <id>
```

Summarise it in plain language: who wrote in, why the router kept it for a person. The router
never drafts a reply, so there is nothing to approve. Do not paste raw JSON at them.

**4. Act on their decision.**

```bash
python3 tools/review.py handled <id>          # a person dealt with it in the mailbox
python3 tools/review.py reroute <id> <agent>  # it should have gone to an agent
```

**5. Digest, folder and report.**

```bash
make digest            # what came in, where it went, what waits
make handoff-status    # files per folder, which agents are running
make report            # how much was handled before a person was needed
```

## Rules

- **Never reply to anyone and never touch the mailboxes** (no read flag, no move, no delete).
  The only send is the staff digest, and shadow mode blocks it. Never work around a block.
- **Going live is the hotel's decision.** Only raise it after
  `workflows/90-go-live.md` has been worked through.
- **Confirm before anything irreversible** — a guest email, a PMS write, a
  payment — even when it is approved.
- **Never print or paste a credential.**
- If a run fails, read the whole error, fix the cause, re-run, and note what you
  learned in `workflows/99-troubleshooting.md`.
