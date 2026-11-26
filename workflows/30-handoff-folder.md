# Workflow: the shared handoff folder

Objective: explain the shared folder to the hotel, create it, and get the other eight Inbox
Engine repos reading it. The folder is how the router and the agents pass emails without a
server, a database or a network.

## What it is

A normal folder of small JSON files. The contract is called `inbox-handoff/1` and is written
in the file `CONTRACT`. Every Inbox Engine repo has the same `tools/handoff.py`.

```
inbox-handoff/
  CONTRACT                          one line: inbox-handoff/1
  router.heartbeat.json             the router writes it on every pass
  agents/<code>.heartbeat.json      each agent writes its own on every pass
  tmp/                              files being written; readers ignore it
  claims/<dedup_key>.json           who owns one email (one owner only)
  threads/<thread_key>.json         a message we sent, and which agent sent it
  queue/<code>/<handoff_id>.json    waiting for an agent (the router writes)
  claimed/<code>/...                an agent took it
  done/<code>/<date>/...            an agent finished it (the result is inside)
  returned/<handoff_id>.json        an agent said "not mine"; the router re-routes it
  human/<handoff_id>.json           a person must handle it in the mailbox
  quotes/<quote_id>.json            a quote approved for a guest (the follow-up agent reads it)
  attachments/<dedup_key>/<file>    attachment bytes, saved once
```

Agent codes: `enquiry`, `groups`, `events`, `changes`, `ota`, `concierge`, `follow_up`,
`invoices`. Two more names have no repo: `human` (a person) and `ignore` (no file at all).

## Steps

1. **Create it.** From this repo:
   ```bash
   make handoff-init
   ```
   The default is `handoff.dir: ../inbox-handoff`, a folder next to this repo. The router also
   creates it on its first real pass. While the mailbox is still `mock` (sample data) the command
   creates `data/sample-handoff/` instead: connect the real mailboxes first, then run it again.

2. **Clone the other repos beside this one.** Put them in the same parent folder:
   `inbox-enquiry-ai`, `inbox-groups-ai`, `inbox-events-ai`, `inbox-changes-ai`,
   `inbox-ota-ai`, `inbox-concierge-ai`, `inbox-follow-up-ai` and `inbox-invoices-ai`. Each has
   the same default `handoff.dir: ../inbox-handoff`, so they all find the same folder. If you
   keep the folder somewhere else, set `handoff.dir` to the same absolute path in all nine.

3. **Check who is running.**
   ```bash
   make handoff-status
   ```
   It shows the files per folder per agent and when each heartbeat was last written. An agent
   is "running" when its heartbeat is younger than `handoff.agent_stale_minutes` (60). The
   router sends mail only to running agents. Everything else goes to a person.

4. **One writer per folder.** The router writes `queue/`, `human/` and its heartbeat. An agent
   writes `claimed/`, `done/`, `returned/` and its heartbeat. Do not edit these files by hand
   while the agents run. To send an email to a different agent, use
   `python3 tools/review.py reroute <id> <agent>`.

## Rules you can rely on

- Every write is atomic. A reader never sees half a file.
- An agent takes a file by renaming it, so two agents never both get it.
- An agent that is stuck is noticed: after `claim_timeout_minutes` (30) the router puts the file
  back in the queue, and after 3 failed tries it goes to a person.
- A file nobody claims within `ttl_hours` (4) goes to a person.
- Done files and claims are deleted after `retention_days` (30).
- A file with another `contract` value is never touched. The folder name and the contract
  version move together: update all nine repos at once.

## Edge cases

- **The folder is on a different machine.** Use a shared disk or a synced folder that keeps
  `rename` atomic. A sync tool that copies files while they change can show half-written files
  only if it ignores the `tmp/` rule. When in doubt, keep all nine repos on one machine.
- **An agent repo says `handoff folder ../inbox-handoff not found`.** Run `make handoff-init`
  here, or set `intake.mode: imap` in that repo so it reads its own mailbox.
- **Sample data.** `make demo` uses `data/demo-handoff/`. A real pass that still reads the
  `mock` mailbox uses `data/sample-handoff/`. Neither touches the shared folder.
