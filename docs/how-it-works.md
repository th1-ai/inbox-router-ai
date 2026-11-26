# How the Inbox Router works

The Inbox Router (nickname "The Switchboard") reads every email that lands in your hotel's
mailboxes, decides what each one is about, and decides one more thing: does this need a
person? If not, it writes a small file for the right agent. If so, it writes a file for your
team with the reason in plain words. It never replies, never marks mail as read, never moves
or deletes anything.

The router is the front door of the Inbox Engine pack: one router and eight agents that share
one folder. The folder contract is called `inbox-handoff/1` and is described at the end of
this page and in `workflows/30-handoff-folder.md`.

## The loop

```mermaid
flowchart TD
    A[make run: one pass] --> B[Write router heartbeat, create folder]
    B --> C[Reaper: claim timeouts, queue TTL, returned files, retention]
    C --> D[Fetch unread mail of every mailbox, read-only]
    D --> E{Already an item?}
    E -- yes --> Z[Skip]
    E -- no --> F{Prefilter: auto mail, our own mail, newsletter?}
    F -- yes --> G[ignore: item skipped, no file]
    F -- no --> H{Rules in order: OTA sender, thread we sent, quote token, supplier bill, person-only words}
    H -- a rule matched --> J
    H -- none --> I[classify: the one model call]
    I --> J{Does this need a person?}
    J -- person-only trigger or unsure --> K[human/ file with the reasons]
    J -- agent is not running --> K
    J -- otherwise --> L[queue/agent/ file, needs_person true if a trigger fired]
    K --> M[Record: item, routes row, cursor]
    L --> M
    M --> N[Digest each morning: what came in, where it went, what waits]
```

## What runs when

| Job | Command | Cadence | Provider |
|---|---|---|---|
| `route` | `python3 tools/run.py --once` | every 2 minutes | `llm.provider` (only for mail no rule matched) |
| `reap` | `python3 tools/run.py --reap-only` | every 5 minutes | none |
| `digest` | `python3 tools/digest.py --kind morning` | daily at `router.digest_hour` | none |
| `digest_afternoon` | `python3 tools/digest.py --kind afternoon` | daily at 14:00 (optional) | none |

`make schedule ARGS="--all"` prints one snippet per job, read from `schedule:` in
`config/agent.yaml`. Rules decide everything they can. The model only sorts mail that no
rule recognised, and it never writes a word a guest will read.

## The order of a decision

1. **Prefilter.** An automatic reply, a bounce, a bulk or list message, our own mail and a
   newsletter become `ignore` (the item is `skipped`, no file is written). Mail from an OTA
   sender domain is never ignored: OTA notices are machine mail on purpose.
2. **Rules, first match wins** (`decided_by: rule`, confidence 1.0):
   OTA sender, then a reply in a thread we sent (`threads/`), then a `[Q-ENQ-...]` quote token
   (`quotes/`), then a supplier bill (`knowledge/suppliers.csv`, or a PDF or XML plus an
   invoice word), then a person-only trigger.
3. **The model** (`prompts/classify.md`, effort `low`) for everything left.
4. **Does this need a person?** Rules over the model's answer, in this order:
   person-only triggers (the model never overrides them), confidence below 0.60 (a person),
   the intent map, the size re-route (5 rooms or 10 guests goes to `groups`), then the
   triggers that keep an agent but add `needs_person`: confidence 0.60 to 0.80, a language
   not in `hotel.languages`, a VIP sender, a refund or policy exception, a colleague already
   in the thread. Last, the agent's heartbeat: an agent that is not running never swallows mail.

Every decision is one log line, for example:

```
3f9a2c1b7d4e8a90 reservations rule:ota_sender -> ota
c8e2e3b1814046f0 sales llm:rate_availability 0.90 -> groups (needs_person: no) [5+ rooms: group desk]
```

## Modes

| Mode | What the router does |
|---|---|
| `shadow` (default) | Reads, decides, writes handoff files, builds the digest and saves it to `data/exports/`. The only email it could ever send, the staff digest, is blocked. |
| `live` | The same, plus the digest is emailed to your own team when `digest.send: true`. |

Handoff files are internal state, not sends, so they are written in shadow mode too. That is
what lets the other eight agents run in shadow while the router feeds them.

## Data

| Where | What |
|---|---|
| `items` (core) | one row per email, `kind = email`, keyed by the `dedup_key`. `new` then `dispatched` (queued to an agent), `needs_human` (a person) or `skipped` (ignored). `needs_human` becomes `approved` when a person marks it handled. |
| `routes` | one row per handoff file: item, `handoff_id`, hop, agent, intent, confidence, `needs_person`, reasons, `decided_by`, rule. Unique on `handoff_id`. |
| `digests` | one row per `(date, kind)`. A second run on the same day does nothing. |
| `kv` | `cursor:<mailbox name>` = date of the newest mail seen. |
| `data/exports/digest-<date>.md` | the digest, always saved |
| handoff folder | `CONTRACT`, `router.heartbeat.json`, `agents/`, `claims/`, `threads/`, `queue/`, `claimed/`, `done/`, `returned/`, `human/`, `quotes/`, `attachments/` |

## Idempotency

- An email is one item. `(source, external_id)` is `("email", dedup_key)`, and a row that left
  `new` is never processed again.
- The `dedup_key` is `sha256(lower(mailbox address) + "\n" + lower(Message-ID without < >))`,
  first 16 hex characters. Without a Message-ID it uses sender, subject, date and the first
  500 characters of the body. All nine repos compute it the same way.
- A claim file (`claims/<dedup_key>.json`, created with `O_EXCL`) stops a second owner. The
  router asking again for its own claim is fine, so a crash between the claim and the queue
  file heals on the next pass.
- Every file is written to `tmp/` first and moved into place with `os.replace`. Readers ignore
  `tmp/` and any name that does not end in `.json`.
- The cursor of a mailbox moves only after every email of that batch is recorded.
- The model answer is cached on the item (`_classify_cache`). With the `interactive` provider
  a pause leaves the item in `new`, and the retry resumes at the classifier.
- `--dry-run` writes no item, no file, no claim, no cursor and no heartbeat. It does write one
  `runs` row (flagged `dry_run`) and the log files.

## The handoff contract, in short

A handoff file is one JSON object. Its status moves like this:

```
queued  --(agent renames the file)-->  claimed  -->  done
                                              \-->  returned --(router)--> queued (hop + 1) or human
queued  --(router: expires_at passed)-----------------------------------> human
claimed --(router: older than claim_timeout_minutes)--> queued (attempts + 1); 3 attempts -> human
```

The router is the only writer of `queue/`, `human/` and the router heartbeat. An agent is the
only writer of `claimed/`, `done/` and `returned/`. `tools/handoff.py` holds both sides, and
the same file sits in all nine repos.

## Design decisions (where the spec was silent)

1. **A rule never silently hides a trigger.** When a thread, quote or supplier rule routes an
   email and the text also holds a person-only trigger (for example a lawyer), the email still
   goes to that agent, but `needs_person` is true with the reason. An OTA email is the one
   exception, because the spec says the OTA rule wins.
2. **The OTA exemption also covers the newsletter rule**, because booking sites send
   `List-Unsubscribe` headers on real notices.
3. **`spam` is ignored only at confidence 0.80 or more.** Below that it goes to a person
   ("might be spam, not sure"), so a wrong guess does not make a real email vanish.
4. **The heartbeat rule applies to rule routes too**, not only to the model's routes.
5. **"A person is already on it"** means: a reply in a thread we did not send, and a hotel
   address in `Cc` or quoted in the body ("<address> wrote"). The router does not open the
   thread.
6. **How old is a claim?** The `updated_at` of a file with `status: claimed`. A file that was
   only renamed keeps its old `updated_at`, so then the time of the rename is used.
7. **First run.** A mailbox with no cursor looks back `router.first_run_days` (3) days. After
   that it asks for mail since the newest date seen; the item rows do the exact dedup.
8. **Sample mail never reaches the shared folder.** A real pass that still reads the `mock`
   mailbox writes to `data/sample-handoff/`, and `make demo` to `data/demo-handoff/`.
   The environment variable `INBOX_HANDOFF_DIR` overrides both `handoff.dir` and this rule
   (not `make demo`). All 9 repos read it; the pack's integration test uses it.
9. **The digest is not emailed by default** (`digest.send: false`). With `true`, it goes to
   `contacts.escalation_email` through the `send_digest` guard, so shadow mode blocks it.
10. **`reroute` by a person** writes a new hop with `decided_by: human` and marks the item
    handled. It is allowed in shadow mode: a handoff file is internal state.
11. **Retention** deletes `done/` files, `claims/` and the attachments nothing else still
    holds after `retention_days`. `human/` files stay until someone deletes them.
12. **"Handled before a person was needed"** counts an email only once the agent's `done` file
    exists and its outcome is `drafted`, `sent` or `skipped`. A queued email is not counted yet.
13. **Intent values `thread_reply` and `quote_reply`** are used for rule routes, as the spec
    step 5 names them, although they are not in the model's taxonomy.
14. **Reading is read-only.** The IMAP adapter selects the mailbox read-only, which never sets
    the `\Seen` flag. The router calls no write method of a mailbox.
15. **One email sent to two of your addresses is routed once.** The `dedup_key` includes the
    mailbox, so each copy has its own key. Before routing, the router checks whether another
    mailbox already routed the same Message-ID. If so, the second copy is skipped, so no agent
    drafts twice for one guest email.
