# Sub-agents

The Inbox Router has no sub-agents and no coach layer. It is one agent with one job: sort the
inbox and decide whether a person is needed.

## The eight agents it feeds

The router is the front door of the Inbox Engine pack. Each agent is its own repo. Clone them
next to this one and they find the same handoff folder (`workflows/30-handoff-folder.md`).

| Code | Repo | Gets |
|---|---|---|
| `enquiry` | `inbox-enquiry-ai` | rate and availability questions, new booking requests |
| `groups` | `inbox-groups-ai` | groups, corporate rates, 5 or more rooms or 10 or more guests |
| `events` | `inbox-events-ai` | weddings, meetings, other events |
| `changes` | `inbox-changes-ai` | date change, cancellation, late check-out, early check-in, room or name change |
| `ota` | `inbox-ota-ai` | notices from booking sites |
| `concierge` | `inbox-concierge-ai` | pre-arrival requests, transfers, tables, special occasions, provider replies |
| `follow_up` | `inbox-follow-up-ai` | nothing from the router in v1; it reads the approved quotes in `quotes/` |
| `invoices` | `inbox-invoices-ai` | supplier invoices, statements, payment reminders |

Each agent also works on its own: it can read its mailbox itself and run its own gate. The
router is optional. Together they share the `inbox-handoff/1` contract and one rule: nothing
reaches a guest, a supplier or a provider without a person's OK.
