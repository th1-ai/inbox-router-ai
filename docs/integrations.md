# Connecting your systems

The Inbox Router needs very little: a mailbox it can read, a folder it can write to, and
(optionally) a way to reach a model. Every connector is one of three things, and the tables
say which. We will not tell you an integration exists when it does not.

| Badge | Means |
|---|---|
| **built** | Written against the real API and tested against it. |
| **universal** | Works with any system through a common protocol: IMAP/SMTP, CSV, a folder. |
| **stub** | Interface only. Calling it raises a clear error with a recipe for adding it. |

Check what works on your machine at any time:

```bash
make doctor
```

## What this agent uses

| System | Adapter | Status | Used for |
|---|---|---|---|
| Email | `imap` (IMAP read, SMTP send) | **universal** | reads every mailbox read-only; sends only the staff digest |
| Email | `mock` | universal | sample emails for `make demo` and the tests |
| Email | `gmail` | built | one mailbox only, optional (Gmail OAuth) |
| Handoff folder | local files, `tools/handoff.py` | **universal** | the shared `inbox-handoff/1` folder |
| Sheets | `csv` | universal | optional route export, `make report ARGS="--export"` |
| PMS | none | not used | the router never reads or writes your PMS |
| Messaging | none | not used | the router never sends a chat message |

IMAP and SMTP work with any mail provider. A PMS CSV export is the universal route for the
agents that read your reservations. Everything else in this family that is not named in this
table is a stub: the interface exists, nothing is implemented.

## Email

<a id="email"></a>

`systems.email.adapter: imap` in `config/hotel.yaml`. The router reads several mailboxes. Each
mailbox is an entry of `mailboxes:` in `config/agent.yaml` and has an `env_prefix` that says
where its login lives in `.env`:

| `env_prefix` | Variables it reads |
|---|---|
| `""` (empty) | `EMAIL_ADDRESS`, `EMAIL_PASSWORD`, `IMAP_HOST`, `IMAP_PORT`, `SMTP_HOST`, `SMTP_PORT` |
| `"SALES_"` | `SALES_EMAIL_ADDRESS`, `SALES_EMAIL_PASSWORD`, `SALES_IMAP_HOST`, `SALES_IMAP_PORT`, `SALES_SMTP_HOST` |

A prefixed mailbox never falls back to the plain variables. Use an **app password** for each
mailbox (Google, Microsoft and Fastmail all issue them). Two-factor stays on and you can
revoke the password without touching the account.

What the router does with a mailbox, exactly:

- It opens the mailbox **read-only** and fetches unread messages. It never sets a flag, never
  moves a message, never adds a label and never deletes anything.
- It keeps the headers `Message-ID`, `In-Reply-To`, `References`, `Auto-Submitted`,
  `List-Id`, `List-Unsubscribe`, `Precedence`, `X-Autoreply` and `X-Autorespond`.
- It saves attachments (up to 15 MB each, `EMAIL_ATTACHMENT_MAX_BYTES`) under
  `attachments/<dedup_key>/` in the handoff folder, with a checksum. Files are never opened
  or run. A bigger file is listed with an empty path.
- It redacts card numbers and IBANs before anything is stored, logged, shown to a model or
  written to a handoff file.
- The only email it can send is the staff digest, through the `send_digest` guard.

Test it: `make doctor` has one `mailbox <name>` row per entry. Each row logs in through the same
adapter the run loop uses.

**`gmail`.** Works for a single mailbox. Google Cloud Console: enable the Gmail API, create an
OAuth client of type **Desktop app**, save the JSON as `credentials.json`, then run
`make doctor`. A browser opens once and writes `token.json`. Use `imap` when you have several
mailboxes.

## The handoff folder

A normal folder, by default `../inbox-handoff` (next to this repo). Create it with
`make handoff-init`. `workflows/30-handoff-folder.md` explains every sub-folder. No server, no
database, no network. Test it: `make handoff-status`.

## Sheets

`systems.sheets.adapter: csv` writes `data/exports/routes-<date>.csv` when you run
`python3 tools/report.py --export`. The export is a write, so shadow mode blocks it; use
`python3 tools/report.py --csv` to print the same rows. `google` (built) works the same way into
a shared spreadsheet; see `core/adapters/sheets_google.py`.

## Implement your own

<a id="implement-your-own"></a>

The interface is small on purpose, and your Claude Code session can do this with
you in an afternoon. Open `claude` in this folder and paste:

> Read `docs/integrations.md#implement-your-own` and `core/adapters/base.py`.
> I need a PMS adapter for **<your system>**. Its API docs are at **<url>** and
> I have credentials in `.env` as `<VAR names>`. Copy `core/adapters/pms_csv.py`
> as the shape, implement `ping`, `capabilities` and the read methods first,
> register it in `core/adapters/__init__.py`, and stop before the write methods
> so I can check the reads with `make doctor`.

### The five steps

**1. Copy the closest existing adapter.**
`core/adapters/pms_csv.py` for a PMS, `email_imap.py` for a mailbox,
`messaging_webhook.py` for a chat channel. They are short and heavily commented.

**2. Implement `ping()` and `capabilities()` first.**

```python
def ping(self) -> HealthCheck:
    """Never raises. Returns ok=False with a fix_hint a hotel can act on."""

def capabilities(self) -> set[str]:
    """The method names that actually do something on this adapter."""
```

`make doctor` reads both. Getting them right first means the rest of the work has
a feedback loop.

**3. Implement the reads.** Map the vendor's fields onto the dataclasses in
`core/adapters/base.py` (`Reservation`, `Guest`, `RoomType`, `RateRow`,
`EmailMessage`, `ChatMessage`). Put anything you do not map into `.extra` rather
than dropping it. Dates are ISO `YYYY-MM-DD`. Money is a float in the hotel's
currency.

**4. Implement the writes, each with the guard.**

```python
from core.adapters.base import guarded_write

@guarded_write("pms_write")
def add_note(self, reservation_id: str, text: str) -> dict:
    ...
```

The decorator is not optional. Without it your adapter can write while the agent
is in shadow mode, which defeats the entire safety model. The action name should
be one of the values in `review.require_approval_for`.

**5. Register it.** One line in `core/adapters/__init__.py`:

```python
REGISTRY["pms"]["yoursystem"] = "core.adapters.pms_yoursystem:YourSystemPMS"
```

Then set `systems.pms.adapter: yoursystem` in `config/hotel.yaml` and run
`make doctor`.

### Rules that matter

- **`ping()` never raises.** It returns `HealthCheck(ok=False, ...)` with a hint.
  A broken adapter must still produce a readable doctor table.
- **Every write is decorated.** No exceptions.
- **Rate limits belong in the adapter.** Use `core/adapters/_http.py:RateLimiter`.
  Retry 429 and 5xx with backoff; never retry a 4xx.
- **Never log a credential.** `core/log.py` masks anything whose key looks like a
  secret, but do not rely on it.
- **Redact on ingestion.** Any guest-written text goes through
  `core.redact.redact()` before it is stored or shown to a model.
- **Write a test.** Copy `tests/test_core_adapters_mock_csv.py`. It should run
  with no network: feed your parser a fixture, check the dataclass that comes out.

### `core/` is shared

`core/` is identical in all 28 agents in this family. If you change something in
`core/`, keep it generic - a hotel-specific tweak belongs in `tools/` or in your
own adapter file, not in the shared runtime.
