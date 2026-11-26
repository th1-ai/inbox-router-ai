# Workflow: shadow to live

Objective: decide with the hotel whether the router should email its digest to the team, and
make the change safely. This is the hotel's decision. Do not raise it before the checklist is
true.

What "live" means for this agent: the router has one email it can send, the staff digest to
`contacts.escalation_email`. It never emails a guest, a supplier or a provider, in any mode.
Handoff files are written in shadow mode already. Going live does not change what the router
sorts or where it sends it.

## Checklist

- [ ] `make doctor` shows no `FAIL`. The `mode` warning is expected until you flip it.
- [ ] Real mailboxes are connected (`systems.email.adapter: imap`) and each `mailbox ...` row
      in `make doctor` is `ok`. Live on the `mock` mailbox would only touch sample data.
- [ ] At least 3 days of real passes ran, and the team looked at the `make review` list and the
      digest every morning.
- [ ] The routing looks right on a sample the hotel checked: complaints, legal words and unsure
      emails went to a person; OTA notices, quotes and supplier bills went where they belong.
- [ ] `contacts.escalation_email` is the team's own address, not a guest address.
- [ ] The agents you rely on write a heartbeat (`make handoff-status`).
- [ ] `python3 tools/review.py stale` was run once. For this agent it only confirms there is
      no shadow-era send queue.
- [ ] The hotel read `docs/safety.md`.

## Making the change

1. In `config/agent.yaml`, set:
   ```yaml
   digest:
     send: true
   ```
2. In `config/hotel.yaml`, set `mode: live`.
3. `review.require_approval_for` keeps `send_email`. The digest uses its own action
   (`send_digest`), which is an internal send. Do not remove `send_email` from that list: the
   other agents in the pack depend on it.
4. Run `make doctor`, then `make digest`. The command prints the digest and says "Emailed to
   your team". Ask the team to confirm they received it.
5. Tell the hotel plainly: the morning digest now arrives in the team's inbox. Nothing else
   changed. The router still replies to nobody and still leaves every mailbox untouched.

## Going back

Set `mode: shadow` in `config/hotel.yaml` (or `AGENT_MODE=shadow` in `.env` for one run). The
next digest is saved to `data/exports/` and not emailed. Handoff files keep flowing.
