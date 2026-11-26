# The business case

## The problem

A hotel inbox mixes rate questions, OTA notices, wedding enquiries and supplier bills in one
stream. Before anyone can answer anything, somebody on the team reads each email and decides
what it is and who should handle it. That sorting is real work, it happens every day, and it
adds nothing for the guest.

## What the router changes

- **Every email is sorted within minutes of arrival.** The router runs every 2 minutes. It
  needs no person to read the email first.
- **Emails that need a person are on one list, with the reason.** A complaint about a member of
  staff, a legal word, a card dispute, a message in a language the team does not read, or
  something the router could not place: each is on the list with one plain sentence that says
  why.
- **Everything else goes to the agent that handles it.** Enquiries, groups, events, changes,
  OTA notices, concierge requests and supplier invoices each have their own agent in the
  Inbox Engine pack. The router hands the email over; the agent drafts; a person approves.
- **A morning digest.** The team sees what came in, where it went and what waits for their OK.
- **Nothing changes in the mailbox.** No flags, no folders, no deletions. The team keeps working
  in the mailbox exactly as before.

## What to measure

`make report` (`python3 tools/report.py`) reads the router's own records and the agents'
results. It shows:

| Number | Meaning |
|---|---|
| Emails in | every email the router saw in the period |
| Enquiries answered | enquiry agent results with outcome `drafted` or `sent` |
| Drafts to approve | agent drafts still waiting for the team |
| Escalations | emails sent to a person, plus agent results that need a person |
| Handled before a person was needed | emails an agent finished without a person, as a share of the emails that were not ignored |
| Per mailbox, per destination | where the mail comes from and where it goes |
| Median minutes to a result | from arrival to the agent's result |

Measure the sorting time yourself too. Ask the person who used to sort the inbox to note the
minutes for one week before you start and one week after. The router's numbers tell you how
much mail was handled; only your own stopwatch tells you how much time it saved.

## Honest caveats

- The report counts an email as handled only when the agent wrote its result. Until you run
  the agents, the number stays low or empty. The router alone sorts; it does not draft.
- Sample data is labelled. While the `mock` mailbox is on, the report says so.
- The router is only as good as its rules and lists. `knowledge/suppliers.csv` and
  `knowledge/vip.csv` start empty on purpose. Fill them in in the first week.
- The model sorts only the mail no rule recognised. A low-confidence answer goes to a person,
  so the router prefers asking a person to guessing.
- Illustrative figures for time saved depend on your volume and on how long sorting takes
  today. Measure them with `tools/report.py` and a stopwatch.
