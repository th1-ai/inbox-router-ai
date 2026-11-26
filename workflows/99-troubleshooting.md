# Workflow: when something breaks

Read the whole message first. The tools in this repo print one readable line and a hint.
Fix the cause, run it again, then add what you learned to this file.

| Symptom | Cause | Fix |
|---|---|---|
| `make run` exits 3 and prints "waiting for an answer" | `llm.provider: interactive` parked a question | Read the `.prompt.md`, write the `.answer.json`, run again (`workflows/10-route.md` step 3) |
| `mailbox sales: email_imap: set SALES_IMAP_HOST ...` | the prefixed variables are missing | Add the `SALES_` variables to `.env`; a prefixed mailbox never uses the plain ones |
| `IMAP login failed` in `make doctor` | wrong host, address or password | Use an app password, check the host and port; test with the provider's webmail |
| Every email goes to a person with "inbox-... is not running" | the agents have no fresh heartbeat | Start the agents; check `make handoff-status`; or lengthen `handoff.agent_stale_minutes` |
| `handoff folder ... speaks 'inbox-handoff/2'` | repos on different contract versions | Update all nine repos to the same version |
| `config error: ... line 3, column 7` | bad YAML indentation | Two spaces, no tabs; compare with `config/agent.example.yaml` |
| `autonomy: send is refused` | a config tried to let an agent send to a guest | Remove it. Every guest email in the pack stays a draft |
| `agent_map: 'complaint: front_desk' is not valid` | an unknown agent code | Use one of the codes in `workflows/30-handoff-folder.md`, `human` or `ignore` |
| The doctor row `email adapter` shows 0 sample messages | it reads `fixtures/inbound`, which holds no mail | Ignore it; the `mailbox ...` rows are the real check |
| The digest was not emailed | `digest.send` is false, or `mode` is `shadow` | See `workflows/20-digest.md` step 3; the saved file is the digest |
| An email is missing | it was ignored (auto-reply, newsletter, our own mail) or is older than `first_run_days` | `make run ARGS="--dry-run"` shows `ignore` rows with the reason |
| The same email appears once, not twice | a mail sent to two of your addresses is routed once, the second copy is skipped | Nothing to fix; the log says which mailbox saw it first |
| `make doctor` exits 1 on a fresh clone | the placeholder hotel name | Expected; fill in `config/hotel.yaml` |
| Files in `claimed/` do not move | an agent crashed after claiming | The router puts them back after `claim_timeout_minutes`; run `make run ARGS="--reap-only"` to do it now |

## Useful commands

```bash
make doctor
make handoff-status
make run ARGS="--dry-run"
make run ARGS="--reap-only"
python3 tools/review.py show <id>
```

Logs: `data/logs/<date>.jsonl` (one line per decision, with the run id).
