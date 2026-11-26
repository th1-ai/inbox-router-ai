"""tools/inbox_mail.py - several mailboxes, read-only, through the core adapters.

The core adapters do the reading (IMAP with attachments, the kept headers and a
credentials prefix per mailbox: see ARCHITECTURE.md section 5). This module only
adds what the Inbox Engine pack needs on top:

* `mailboxes()` reads the `mailboxes:` list of config/agent.yaml.
* `fetch_mailbox()` returns normalised messages. Every message carries the kept
  headers on `msg.extra["headers"]` and `msg.in_reply_to`, whichever adapter
  produced it. The `mock` adapter reads one fixture folder per mailbox
  (`fixtures/emails/<name>/`) and turns a fixture's `attachments` into real
  attachment objects, so the demo exercises the same code as a real mailbox.
* `send_digest()` is the router's one send: an internal staff email through the
  `send_digest` guard. It is blocked in `mode: shadow`.

Nothing here marks, moves, labels or deletes mail.
"""

from __future__ import annotations

import base64
import hashlib
import sys
from datetime import datetime, timezone
from email.message import EmailMessage as MimeMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters.base import (KEPT_HEADERS, AdapterConfig, AdapterError, Attachment,  # noqa: E402
                                EmailMessage, HealthCheck, guarded_write)
from core.adapters.email_imap import ImapEmail  # noqa: E402
from core.adapters.email_mock import MockEmail  # noqa: E402
from core.config import ConfigError, Settings, repo_root, sub_data_dir  # noqa: E402


def mailboxes(settings: Settings) -> list[dict]:
    """The configured mailboxes: `{name, address, env_prefix, default_agents}`."""
    raw = settings.agent_get("mailboxes", []) or []
    out: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict) or not entry.get("name") or not entry.get("address"):
            raise ConfigError("every entry under mailboxes: in config/agent.yaml needs a "
                              "name and an address")
        out.append({"name": str(entry["name"]), "address": str(entry["address"]).strip().lower(),
                    "env_prefix": str(entry.get("env_prefix") or ""),
                    "default_agents": list(entry.get("default_agents") or [])})
    if not out:
        raise ConfigError("config/agent.yaml has no mailboxes: list. Copy it from "
                          "config/agent.example.yaml.")
    names = [m["name"] for m in out]
    if len(set(names)) != len(names):
        raise ConfigError("mailbox names in config/agent.yaml must be unique")
    return out


def own_addresses(settings: Settings) -> set[str]:
    """Every address that counts as the hotel's own mail (stops reply loops)."""
    own = {m["address"] for m in mailboxes(settings)}
    if settings.hotel.email:
        own.add(settings.hotel.email.strip().lower())
    own |= {str(a).strip().lower() for a in settings.agent_get("needs_person.staff_addresses", []) or []}
    return own


# --------------------------------------------------------------------------
# reading
# --------------------------------------------------------------------------
def adapter_for(settings: Settings, mb: dict) -> Any:
    """The read-only adapter for one mailbox."""
    kind = settings.systems.email.adapter
    if kind == "mock":
        folder = repo_root() / "fixtures" / "emails" / mb["name"]
        return MockEmail(settings, AdapterConfig(adapter="mock",
                                                 options={"fixtures_dir": str(folder)}))
    if kind == "imap":
        return ImapEmail.for_mailbox(settings, env_prefix=mb["env_prefix"], name=mb["name"],
                                     address=mb["address"])
    if kind == "gmail":
        from core.adapters import get_email
        return get_email(settings)
    raise AdapterError(f"systems.email.adapter '{kind}' is not supported here. Use mock, imap or gmail.")


def normalise(msg: EmailMessage) -> EmailMessage:
    """Fill the headers, `in_reply_to` and attachments whichever adapter read the mail."""
    extra = dict(msg.extra or {})
    headers = {h: "" for h in KEPT_HEADERS}
    headers.update({str(k): str(v or "") for k, v in (extra.get("headers") or {}).items()})
    headers["Message-ID"] = headers["Message-ID"] or msg.message_id_header or ""
    in_reply_to = msg.in_reply_to or headers["In-Reply-To"] or str(extra.get("in_reply_to") or "")
    references = msg.references or headers["References"] or str(extra.get("references") or "")
    headers["In-Reply-To"], headers["References"] = in_reply_to, references
    extra["headers"] = headers
    msg.extra, msg.in_reply_to, msg.references = extra, in_reply_to, references
    if not msg.attachments and isinstance(extra.get("attachments"), list):
        msg.attachments = [_fixture_attachment(a) for a in extra["attachments"]
                           if isinstance(a, dict)]
    return msg


def _fixture_attachment(raw: dict) -> Attachment:
    """A fixture attachment: `text` or `content_b64` becomes the file bytes."""
    if raw.get("content_b64"):
        data = base64.b64decode(raw["content_b64"])
    else:
        data = str(raw.get("text") or "").encode("utf-8")
    return Attachment(filename=str(raw.get("filename") or "attachment"),
                      content_type=str(raw.get("content_type") or "application/octet-stream"),
                      size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), data=data)


def fetch_mailbox(settings: Settings, mb: dict, *, limit: int = 200,
                  since: str | None = None) -> list[EmailMessage]:
    """Unread mail of one mailbox, read-only, newest `limit` messages, normalised."""
    adapter = adapter_for(settings, mb)
    messages = adapter.fetch_unread(since=since, limit=limit)
    return [normalise(m) for m in messages]


def ping_mailbox(settings: Settings, mb: dict) -> HealthCheck:
    """The adapter's own health check for one mailbox (what `make doctor` shows)."""
    try:
        return adapter_for(settings, mb).ping()
    except AdapterError as exc:
        return HealthCheck(False, "email", str(exc).splitlines()[0][:160], "See docs/integrations.md")


# --------------------------------------------------------------------------
# the one send: the staff digest
# --------------------------------------------------------------------------
class _MockSender(MockEmail):
    @guarded_write("send_digest")
    def send_internal(self, to: str, subject: str, body: str) -> dict:
        """Append to `data/exports/sent_email.jsonl`. Nothing leaves the machine."""
        import json
        record = {"sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "to": [to], "subject": subject, "body": body, "internal": True}
        with sub_data_dir("exports").joinpath("sent_email.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return {"ok": True, "message_id": "mock-digest"}


class _ImapSender(ImapEmail):
    @guarded_write("send_digest")
    def send_internal(self, to: str, subject: str, body: str) -> dict:
        """Plain internal email over the mailbox's SMTP login. No guest signature."""
        msg = MimeMessage()
        msg["From"] = formataddr((self.from_name, self.address))
        msg["To"] = to
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain=self.address.split("@")[-1] or "example.com")
        msg.set_content(body)
        server = self._smtp()
        try:
            server.send_message(msg, to_addrs=[to])
        finally:
            server.quit()
        return {"ok": True, "message_id": msg["Message-ID"]}


def send_digest(settings: Settings, to: str, subject: str, body: str) -> dict:
    """Send the staff digest through the `send_digest` guard (raises `WriteBlocked`)."""
    first = mailboxes(settings)[0]
    kind = settings.systems.email.adapter
    if kind == "mock":
        return _MockSender(settings, AdapterConfig(adapter="mock")).send_internal(to, subject, body)
    if kind == "imap":
        base = ImapEmail.for_mailbox(settings, env_prefix=first["env_prefix"],
                                     name=first["name"], address=first["address"])
        sender = _ImapSender(settings, base.config, env_prefix=first["env_prefix"])
        return sender.send_internal(to, subject, body)
    raise AdapterError(f"the digest cannot be sent with systems.email.adapter '{kind}'. "
                       "Use imap, or leave digest.send false and read data/exports/.")
