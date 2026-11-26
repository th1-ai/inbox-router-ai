"""tools/engine.py - one routing pass: reap, fetch, decide, write the handoff, record.

Shared by tools/run.py (the real loop) and tools/demo.py (the zero-credential
walkthrough), so both run exactly the same code.

Idempotency: an email is one item, keyed by its `dedup_key`. An item that has left
`new` is never processed again, a claim file stops a second owner, and a handoff
file is written atomically under a name that only depends on the key and the hop.
Stage results are cached on the item (`_classify_cache`), so a retry after an
`interactive` pause resumes at the classifier instead of asking twice.
"""

from __future__ import annotations

import json
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, Settings  # noqa: E402
from core.i18n import detect_language  # noqa: E402
from core.llm import LLMSchemaError, complete  # noqa: E402
from core.log import Run, get_logger  # noqa: E402
from core.redact import redact  # noqa: E402
from core.store import Item, Store, utcnow  # noqa: E402
from core.templates import build_prompt  # noqa: E402
from tools import handoff, inbox_mail, router  # noqa: E402
from tools.handoff import AGENT_CODES, INTENT_AGENT, SLUG  # noqa: E402

log = get_logger("router")
CLASSIFY_SCHEMA = json.loads((REPO_ROOT / "prompts" / "schemas" / "classify.json")
                             .read_text(encoding="utf-8"))

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS routes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL, handoff_id TEXT NOT NULL UNIQUE,
  hop INTEGER NOT NULL DEFAULT 1, agent TEXT NOT NULL, intent TEXT, confidence REAL,
  needs_person INTEGER NOT NULL DEFAULT 0, reasons_json TEXT, decided_by TEXT, rule TEXT,
  created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_routes_item ON routes(item_id);
CREATE TABLE IF NOT EXISTS digests (
  id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, kind TEXT NOT NULL,
  path TEXT, sent_at TEXT, UNIQUE(date, kind));
"""

INTENT_HELP = {
    "enquiry": "rate or availability questions, new booking requests",
    "groups": "groups, corporate rates (also 5+ rooms or 10+ guests)",
    "events": "weddings, meetings, other events",
    "changes": "date change, cancellation, late check-out, early check-in, room or name change",
    "ota": "notices from booking sites",
    "concierge": "pre-arrival requests, transfers, tables, special occasions, provider replies",
    "invoices": "supplier invoices, statements, payment reminders",
    "human": "general questions, complaints, feedback, job applications, sales pitches, other",
    "ignore": "spam",
}


@dataclass
class Stats:
    processed: int = 0
    routed: int = 0
    human: int = 0
    ignored: int = 0
    skipped: int = 0
    reaped: int = 0
    mailbox_errors: list = field(default_factory=list)
    table: list = field(default_factory=list)   # (mailbox, subject, route) for dry runs and the demo

    def as_dict(self) -> dict:
        return {"processed": self.processed, "routed": self.routed, "human": self.human,
                "ignored": self.ignored, "skipped": self.skipped, "reaped": self.reaped,
                "drafted": 0, "sent": 0, "mailbox_errors": len(self.mailbox_errors)}


def open_store(settings: Settings, path: Path | str | None = None) -> Store:
    store = Store(settings, path=path)
    store.migrate(SCHEMA_SQL)
    return store


def summary(stats: Stats, mode: str) -> str:
    """The one honest line a pass prints last. The router drafts and sends nothing."""
    return (f"{stats.processed} emails processed: {stats.routed} routed to agents, "
            f"{stats.human} to a person, {stats.ignored} ignored, 0 drafted, 0 sent ({mode})")


# --------------------------------------------------------------------------
# classify (the only model call)
# --------------------------------------------------------------------------
def intent_table(ctx: router.Context) -> str:
    by_agent: dict[str, list[str]] = {}
    for intent in CLASSIFY_SCHEMA["properties"]["intent"]["enum"]:
        by_agent.setdefault(router.agent_for(intent, ctx), []).append(f"`{intent}`")
    lines = []
    for agent, intents in by_agent.items():
        lines.append(f"- {', '.join(intents)} -> {agent} ({INTENT_HELP.get(agent, '')})")
    return "\n".join(lines)


def mailbox_lines(settings: Settings) -> str:
    return "\n".join(f"- {m['name']} ({m['address']}): usually {', '.join(m['default_agents']) or 'anything'}"
                     for m in inbox_mail.mailboxes(settings))


def classify(settings: Settings, store: Store | None, item: Item | None, msg: Any,
             mb: dict, key: str, ctx: router.Context, provider: str | None) -> dict:
    """Run the `classify` task, caching the answer on the item."""
    cached = (item.payload or {}).get("_classify_cache") if item else None
    if cached:
        return cached
    chars = int(settings.agent_get("router.body_chars", 4000))
    view = {"mailbox": mb["name"], "mailbox_default_agents": mb["default_agents"],
            "from": msg.from_email, "subject": msg.subject, "body": (msg.body_text or "")[:chars],
            "attachments": [a.filename for a in msg.attachments],
            "thread_length": len(handoff.split_ids(msg.in_reply_to, msg.references)) + 1}
    fixture_id = msg.id if settings.systems.email.adapter == "mock" else key
    prompt = build_prompt("classify", settings=settings, item=view, fixture_id=fixture_id,
                          mailbox_lines=mailbox_lines(settings), intent_table=intent_table(ctx))
    result = complete("classify", prompt, CLASSIFY_SCHEMA, settings=settings, provider=provider,
                      store=store, item_id=item.id if item else None, fixture_id=fixture_id,
                      effort="low")
    data = result.data or {}
    if item is not None and store is not None and not settings.dry_run:
        store.set_fields(item.id, payload={**(item.payload or {}), "_classify_cache": data})
    return data


# --------------------------------------------------------------------------
# building the handoff copy of one email
# --------------------------------------------------------------------------
def email_dict(settings: Settings, msg: Any, language: str, attachments: list[dict]) -> dict:
    headers = (msg.extra or {}).get("headers") or {}
    auto = (headers.get("Auto-Submitted") or "").strip().lower()
    received = handoff.parse_iso(msg.received_at)
    return {
        "message_id_header": msg.message_id_header, "thread_id": msg.thread_id or msg.message_id_header,
        "in_reply_to": msg.in_reply_to, "references": msg.references,
        "from_email": msg.from_email, "from_name": msg.from_name, "to": list(msg.to),
        "cc": list(msg.cc), "subject": msg.subject,
        "received_at": handoff.iso(received) if received else str(msg.received_at),
        "language": language, "body_text": redact((msg.body_text or "")[:50000]) or "",
        "auto_submitted": bool(auto and auto != "no"), "attachments": attachments,
    }


def _guess_language(settings: Settings, msg: Any) -> str:
    try:
        return detect_language(f"{msg.subject}\n{msg.body_text}", settings=settings).lang
    except Exception:  # noqa: BLE001 - a language guess must never stop a pass
        return settings.hotel.default_language


# --------------------------------------------------------------------------
# one message
# --------------------------------------------------------------------------
def record_route(store: Store, item: Item, h: handoff.Handoff, route: router.Route,
                 status: str, note: str) -> Item:
    """The `routes` row (once per handoff_id) and the item's move out of `new`."""
    store.db.execute(
        "INSERT OR IGNORE INTO routes (item_id, handoff_id, hop, agent, intent, confidence, "
        "needs_person, reasons_json, decided_by, rule, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (item.id, h.handoff_id, h.hop, route.agent, route.intent, float(route.confidence),
         int(route.needs_person), json.dumps(route.reasons), route.decided_by, route.rule, utcnow()))
    payload = {**(item.payload or {}), "handoff_id": h.handoff_id, "route": h.data["route"],
               "email": h.data["email"]}
    store.set_fields(item.id, intent=route.intent or None, confidence=float(route.confidence),
                     payload=payload)
    return store.transition(item.id, status, actor="agent", detail={"route": route.agent, "note": note})


def duplicate_in_other_mailbox(store: Store, message_id: str, key: str) -> str:
    """The mailbox of an earlier copy of this Message-ID (a mail sent to two of our
    addresses), or "". Only copies the router already finished count."""
    try:
        row = store.db.execute(
            "SELECT payload_json FROM items WHERE kind='email' AND external_id != ? "
            "AND review_status != 'new' AND json_extract(payload_json, '$.message_id') = ? LIMIT 1",
            (key, message_id)).fetchone()
    except Exception:  # noqa: BLE001 - SQLite built without JSON support: skip the check
        return ""
    if row is None:
        return ""
    return str((json.loads(row["payload_json"]).get("mailbox") or {}).get("name", "another mailbox"))


def process_message(settings: Settings, store: Store | None, ctx: router.Context, mb: dict,
                    msg: Any, stats: Stats, *, provider: str | None = None) -> None:
    """Decide and record one email. `LLMPendingInteractive` propagates to the caller."""
    key = handoff.dedup_key(msg, mb["address"])
    dry = settings.dry_run
    item: Item | None = None
    mid = handoff._strip_id(msg.message_id_header)
    twin = duplicate_in_other_mailbox(store, mid, key) if (store is not None and mid) else ""
    if not dry:
        language = _guess_language(settings, msg)
        base = {"dedup_key": key, "mailbox": {"name": mb["name"], "address": mb["address"]},
                "subject": msg.subject, "from_email": msg.from_email, "message_id": mid,
                "received_at": str(msg.received_at), "language": language}
        item = store.upsert_item("email", key, kind="email", payload=base)
    if twin:                      # one email sent to two hotel mailboxes is routed once
        log.info(f"{key} {mb['name']} skipped: same email already routed from {twin}")
        stats.skipped += 1
        if item is not None:
            store.transition(item.id, "skipped", actor="agent",
                             detail={"reason": f"duplicate of the copy in mailbox {twin}"})
        return

    def run_classify() -> dict:
        return classify(settings, store, item, msg, mb, key, ctx, provider)

    try:
        route = router.decide(msg, ctx, run_classify)
    except LLMSchemaError as exc:
        route = router.Route("human", "", 0.0, True,
                             [f"the classifier answer was not usable ({str(exc).splitlines()[0][:80]})"],
                             "llm", "classify_error")
    line = router.explain(key, mb["name"], route)
    stats.processed += 1
    stats.table.append((mb["name"], msg.subject, route))
    log.info(line)

    if route.agent == "ignore":
        stats.ignored += 1
        if item is not None:
            store.set_fields(item.id, intent=None, payload={**(item.payload or {}), "route": {
                "agent": "ignore", "reasons": route.reasons}})
            store.transition(item.id, "skipped", actor="agent", detail={"reason": route.reasons})
        return

    language = route.language or _guess_language(settings, msg)
    attachments = handoff.save_attachments_for(key, msg.attachments, settings=settings)
    email = email_dict(settings, msg, language, attachments)
    h = handoff.build_handoff(key, {"name": mb["name"], "address": mb["address"]}, email,
                              route.to_route_dict(), settings=settings, note=line[:200])
    if not handoff.claim_email(key, SLUG, h.handoff_id, settings=settings):
        owner = (handoff.read_claim(key, settings) or {}).get("owner", "another owner")
        log.info("skipped: claimed by " + owner, dedup_key=key)
        stats.skipped += 1
        if item is not None:
            store.transition(item.id, "skipped", actor="agent", detail={"reason": f"claimed by {owner}"})
        return

    if route.agent in AGENT_CODES:
        handoff.write_queue(h, settings=settings)
        stats.routed += 1
        status = "dispatched"
    else:
        handoff.write_human(h, route.reasons[-1] if route.reasons else "needs a person",
                            settings=settings)
        stats.human += 1
        status = "needs_human"
    if item is not None:
        record_route(store, item, h, route, status, line[:200])
    if route.quote_replied:
        handoff.update_quote(route.quote_replied, status="replied", settings=settings)


# --------------------------------------------------------------------------
# the reaper's events -> the store
# --------------------------------------------------------------------------
def apply_reap_events(store: Store, events: list[dict], settings: Settings) -> None:
    """Mirror what the reaper did to the folder in the store (items and routes)."""
    for ev in events:
        key = ev.get("dedup_key", "")
        item = store.get_by_external("email", key) if key else None
        if item is None:
            continue
        store.record_event(item.id, "agent", f"reaper:{ev['action']}",
                           {"handoff_id": ev.get("handoff_id"), "reason": ev.get("reason")})
        if ev["action"] == "human" and item.review_status == "dispatched":
            store.transition(item.id, "needs_human", actor="agent", detail={"reason": ev["reason"]})
        elif ev["action"] == "queued":
            hid = ev.get("handoff_id", "")
            hop = int(ev.get("hop") or 1)
            store.db.execute(
                "INSERT OR IGNORE INTO routes (item_id, handoff_id, hop, agent, intent, confidence, "
                "needs_person, reasons_json, decided_by, rule, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (item.id, hid, hop, ev.get("agent", ""), "", 1.0, 0, json.dumps([ev["reason"]]),
                 "rule", "reroute_returned", utcnow()))


# --------------------------------------------------------------------------
# one pass over every mailbox
# --------------------------------------------------------------------------
def _since(settings: Settings, store: Store | None, mb: dict) -> str | None:
    cursor = store.get_cursor(mb["name"]) if store is not None else None
    if isinstance(cursor, dict) and cursor.get("date"):
        return str(cursor["date"])
    if settings.systems.email.adapter == "mock":
        return None
    from datetime import timedelta
    days = int(settings.agent_get("router.first_run_days", 3))
    return (datetime.now().date() - timedelta(days=days)).isoformat()


def reap_only(settings: Settings, store: Store | None, stats: Stats) -> None:
    events = handoff.reap(settings, agent_map=ctx_agent_map(settings))
    stats.reaped = len(events)
    if store is not None and not settings.dry_run:
        apply_reap_events(store, events, settings)
    for ev in events:
        log.info(f"reaper: {ev['action']} {ev.get('handoff_id', '')} ({ev.get('reason', '')})")


def ctx_agent_map(settings: Settings) -> dict:
    return {str(k): str(v) for k, v in (settings.agent_get("agent_map", {}) or {}).items()}


def run_pass(settings: Settings, store: Store, *, limit: int | None = None,
             provider: str | None = None, reap_first: bool = True,
             pass_id: str | None = None) -> Stats:
    """One pass over every mailbox. `LLMPendingInteractive` propagates (exit 3)."""
    import imaplib
    from core.adapters.base import AdapterError
    stats = Stats()
    validate_agent_config(settings)
    boxes = inbox_mail.mailboxes(settings)
    own = inbox_mail.own_addresses(settings)
    pass_id = pass_id or uuid.uuid4().hex[:8]
    with Run("route", settings, store) as run:
        handoff.init_folder(settings)
        handoff.write_router_heartbeat(pass_id, [m["name"] for m in boxes], settings=settings)
        if reap_first:
            reap_only(settings, store, stats)
        ctx = router.build_context(settings, own)
        fetch_limit = limit or int(settings.agent_get("router.fetch_limit", 200))
        for mb in boxes:
            try:
                messages = inbox_mail.fetch_mailbox(settings, mb, limit=fetch_limit,
                                                    since=_since(settings, store, mb))
            except (AdapterError, OSError, imaplib.IMAP4.error) as exc:
                stats.mailbox_errors.append((mb["name"], str(exc).splitlines()[0]))
                log.debug(f"mailbox {mb['name']}: {str(exc).splitlines()[0]}")
                continue
            keys = {id(m): handoff.dedup_key(m, mb["address"]) for m in messages}
            seen = store.already_processed("email", keys.values()) if not settings.dry_run else set()
            fresh = [m for m in messages if keys[id(m)] not in seen]
            stats.skipped += len(messages) - len(fresh)
            fresh.sort(key=lambda m: str(m.received_at))
            for msg in fresh:
                process_message(settings, store, ctx, mb, msg, stats, provider=provider)
            if fresh and not settings.dry_run:
                last = max((handoff.parse_iso(m.received_at) for m in fresh
                            if handoff.parse_iso(m.received_at)), default=None)
                store.set_cursor(mb["name"], {"date": (last.date().isoformat() if last else ""),
                                              "count": len(fresh), "at": handoff.iso()})
        run.stats = {**stats.as_dict(), "pass_id": pass_id,
                     **({"dry_run": True} if settings.dry_run else {})}
    return stats


# --------------------------------------------------------------------------
# config validation (spec 12.9: nothing reaches a guest, supplier or provider)
# --------------------------------------------------------------------------
def validate_agent_config(settings: Settings) -> None:
    """Refuse a config the pack cannot honour, with one readable line."""
    autonomy = settings.agent_get("autonomy", {}) or {}
    if isinstance(autonomy, dict) and any(str(v).lower() in ("send", "auto", "auto_send")
                                          for v in autonomy.values()):
        raise ConfigError("autonomy: send is refused. The Inbox Engine never sends to a guest, "
                          "supplier or provider; every outbound email stays a draft (spec 12.9).")
    inbox_mail.mailboxes(settings)
    for key in ("router_stale_minutes", "agent_stale_minutes", "claim_timeout_minutes",
                "ttl_hours", "max_hops", "retention_days"):
        try:
            if float(handoff.cfg(settings, key)) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ConfigError(f"handoff.{key} in config/agent.yaml must be a number above 0") from None
    if str(settings.agent_get("intake.mode", "imap")) not in ("auto", "handoff", "imap"):
        raise ConfigError("intake.mode in config/agent.yaml must be auto, handoff or imap")
    for intent, agent in ctx_agent_map(settings).items():
        if intent not in INTENT_AGENT or (agent not in AGENT_CODES and agent not in ("human", "ignore")):
            raise ConfigError(f"agent_map: '{intent}: {agent}' is not valid. Intents are listed in "
                              "prompts/schemas/classify.json; agents are "
                              f"{', '.join(AGENT_CODES)}, human or ignore.")
