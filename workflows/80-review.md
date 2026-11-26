# Workflow: the emails that need a person

Objective: work through the list the router built for your team. The router never replies to
anyone, so there is no draft to approve here. A person answers these emails in the mailbox.

Nothing here sends anything. `mode: shadow` blocks the only email the router could send (the
staff digest), and `reroute` only writes an internal file.

## Steps

1. **See the list.**
   ```bash
   make review
   ```
   Each line has a short id, the mailbox, the subject and the reason in plain words
   (for example "complaint about a member of staff", "not sure what this is", "inbox-ota-ai is
   not running").

2. **Read one.**
   ```bash
   python3 tools/review.py show <id>
   ```
   Summarise it for the hotel in plain language: who wrote, what they want, why the router
   kept it for a person. Do not paste the raw file at them.

3. **Decide.**
   - A person answered it in the mailbox:
     ```bash
     python3 tools/review.py handled <id>
     ```
     The digest stops listing it. The email stays in the mailbox as the team left it.
   - It should have gone to an agent after all:
     ```bash
     python3 tools/review.py reroute <id> enquiry
     ```
     Agent codes: `enquiry`, `groups`, `events`, `changes`, `ota`, `concierge`, `invoices`. The
     router refuses an agent that is not running unless you add `--force`.

4. **Learn from the pattern.** If the same kind of email keeps landing here, change a rule:
   add a sender to `knowledge/suppliers.csv`, an OTA domain to `ota.sender_domains`, a keyword
   to `needs_person` in `config/agent.yaml`. Rules are cheaper and more predictable than a
   model call.

## Rules

- Never mark mail as read, move it or reply on the team's behalf.
- Complaints, legal threats, safety issues and anything the router was unsure about stay with a
  person. Do not reroute those to an agent to "get a draft".
- `python3 tools/review.py stale` exists so every repo in the family has the same commands. The
  router has no shadow-era send queue, so it changes nothing here.
