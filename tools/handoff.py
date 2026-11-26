"""tools/handoff.py - the `inbox-handoff/1` contract, in one module.

The same file (same name, same public functions) lives in all nine Inbox Engine
repos. The router is the only repo that calls the router-only writers at the
bottom (`write_queue`, `write_human`, `reroute_returned`, `reap`,
`write_router_heartbeat`); the shared functions are the contract itself.

Rules this module enforces (spec section 12):

* Every write is atomic: stage in `tmp/`, flush, fsync, `os.replace` into place.
* A claim is an exclusive create (`O_EXCL`); a queue file is claimed by `os.rename`.
* Nothing is written on `--dry-run` (`settings.dry_run`): no claim, no rename, no heartbeat.
* A file whose `contract` is not `inbox-handoff/1` is left untouched with one warning.
* Handoff files are internal state, not sends, so they are written in `mode: shadow`.

Keys (computed the same way in every repo): `dedup_key`, `handoff_id`, `thread_key`,
`quote_id`. Time is always UTC, `YYYY-MM-DDTHH:MM:SSZ`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import Settings, data_dir, load_settings, repo_root  # noqa: E402
from core.log import get_logger  # noqa: E402

CONTRACT = "inbox-handoff/1"
SLUG = "inbox-router-ai"
VERSION = "1.0.0"

#: agent code -> repo slug. `human` and `ignore` have no repo and no queue folder.
AGENT_CODES = ("enquiry", "groups", "events", "changes", "ota", "concierge",
               "follow_up", "invoices")
AGENT_SLUGS = {code: "inbox-" + code.replace("_", "-") + "-ai" for code in AGENT_CODES}
FOLDERS = ("tmp", "claims", "threads", "queue", "claimed", "done", "returned", "human",
           "quotes", "attachments", "agents")
#: the router never writes to these queues in v1 (the follow-up agent reads `quotes/`)
NO_QUEUE = ("follow_up",)

DEFAULTS = {"dir": "../inbox-handoff", "router_stale_minutes": 15, "agent_stale_minutes": 60,
            "claim_timeout_minutes": 30, "ttl_hours": 4, "max_hops": 2, "retention_days": 30}

log = get_logger("handoff")


class HandoffError(RuntimeError):
    """A problem with the shared folder. The message is written for the hotel."""


# --------------------------------------------------------------------------
# the `result` object (spec 12.5). This block is byte-identical in all 9 repos.
# --------------------------------------------------------------------------
RESULT_KEYS = ("outcome", "by", "item_id", "review_status", "summary", "quote_id", "at")
OUTCOMES = ("drafted", "sent", "needs_human", "skipped", "failed")


def normalize_result(result: dict | None, by: str, at: str) -> dict:
    """Every key of spec 12.5 present; `item_id` is the core.store id as a string ("" = none).

    Unknown extra keys are kept. `at` is the time of this result.
    """
    out = {"outcome": "drafted", "by": by, "item_id": "", "review_status": "",
           "summary": "", "quote_id": "", **dict(result or {})}
    out["by"] = str(out.get("by") or by)
    out["item_id"] = "" if out.get("item_id") is None else str(out["item_id"])
    out["review_status"] = str(out.get("review_status") or "")
    out["summary"] = str(out.get("summary") or "")
    out["quote_id"] = str(out.get("quote_id") or "")
    out["at"] = at
    return out


def returned_result(reason: str, by: str, at: str) -> dict:
    """The `result` of a returned file: outcome `skipped`, the reason in `summary`."""
    return normalize_result({"outcome": "skipped", "review_status": "skipped",
                             "summary": reason[:300]}, by, at)


def forced_dir(settings: Any) -> str:
    """`INBOX_HANDOFF_DIR` from the environment wins over `handoff.dir`; ignored in `make demo`."""
    if getattr(settings, "demo", False):
        return ""
    return os.environ.get("INBOX_HANDOFF_DIR", "").strip()


# --------------------------------------------------------------------------
# settings, paths, time
# --------------------------------------------------------------------------
def _settings(settings: Settings | None) -> Settings:
    return settings if settings is not None else load_settings()


def cfg(settings: Settings | None, key: str) -> Any:
    """One value of the shared `handoff:` block of config/agent.yaml, with the default."""
    return _settings(settings).agent_get(f"handoff.{key}", DEFAULTS[key])


def handoff_dir(settings: Settings | None = None) -> Path:
    """The shared folder. `make demo` uses `data/demo-handoff`, never the real one.

    The environment variable `INBOX_HANDOFF_DIR` wins over everything but the
    demo (the pack integration test uses it). A real pass that still reads the
    `mock` mailbox (sample data) writes to `data/sample-handoff`, so sample emails
    can never reach the agents that read the real shared folder. Otherwise
    `handoff.dir`, relative to the repo root.
    """
    s = _settings(settings)
    if s.demo:
        return data_dir() / "demo-handoff"
    forced = forced_dir(s)
    if forced:
        return Path(forced).expanduser().resolve()
    if getattr(s.systems.email, "adapter", "") == "mock":
        return data_dir() / "sample-handoff"
    raw = Path(str(cfg(s, "dir"))).expanduser()
    return (raw if raw.is_absolute() else repo_root() / raw).resolve()


def utc(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)


def iso(dt: datetime | None = None) -> str:
    return utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: Any) -> datetime | None:
    """Parse an ISO-8601 or RFC-2822 date to an aware UTC datetime. None when unreadable."""
    if not text:
        return None
    raw = str(text).strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def local_date(settings: Settings | None, now: datetime | None = None) -> str:
    """Today's date in the hotel's time zone (the `done/<date>/` folder name)."""
    s = _settings(settings)
    try:
        from zoneinfo import ZoneInfo
        return utc(now).astimezone(ZoneInfo(s.hotel.timezone)).date().isoformat()
    except Exception:  # noqa: BLE001 - unknown zone name: fall back to UTC
        return utc(now).date().isoformat()


def _writes(settings: Settings | None) -> bool:
    return not _settings(settings).dry_run


# --------------------------------------------------------------------------
# keys
# --------------------------------------------------------------------------
def _strip_id(value: str) -> str:
    return (value or "").strip().strip("<>").strip().lower()


def dedup_key(msg: Any, mailbox_address: str) -> str:
    """First 16 hex chars of sha256 over mailbox + Message-ID (spec 12.4).

    No Message-ID header: sha256 over from + subject + received_at + body[:500].
    """
    mid = _strip_id(getattr(msg, "message_id_header", "") or "")
    if mid:
        basis = (mailbox_address or "").strip().lower() + "\n" + mid
    else:
        basis = "\n".join([(getattr(msg, "from_email", "") or "").lower(),
                           getattr(msg, "subject", "") or "",
                           getattr(msg, "received_at", "") or "",
                           (getattr(msg, "body_text", "") or "")[:500]])
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def handoff_id(key: str, hop: int = 1) -> str:
    return f"ho_{key}_{int(hop)}"


def thread_key(message_id: str) -> str:
    return hashlib.sha256(_strip_id(message_id).encode("utf-8")).hexdigest()[:16]


def make_quote_id(code: str, store: Any, *, dry_run: bool = False, now: datetime | None = None) -> str:
    """`Q-<CODE>-<YYYYMMDD>-<NNNN>`; the counter never moves on a dry run."""
    code = code.upper()
    if code not in ("ENQ", "GRP", "EVT"):
        raise HandoffError(f"quote code must be ENQ, GRP or EVT (got {code})")
    n = store.next_sequence("quote", dry_run=dry_run)
    return f"Q-{code}-{utc(now).strftime('%Y%m%d')}-{n:04d}"


# --------------------------------------------------------------------------
# files: atomic write, tolerant read
# --------------------------------------------------------------------------
def write_json_atomic(root: Path, target: Path, obj: Any) -> Path:
    """Stage in `<root>/tmp/`, fsync, then `os.replace` into `target`."""
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"{target.name}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)
    return target


def read_json(path: Path) -> dict | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _json_files(folder: Path) -> list[Path]:
    """`*.json` files only: readers ignore `tmp/` and any other name."""
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix == ".json")


@dataclass
class Handoff:
    """One handoff file: the JSON object plus the path it was read from."""

    data: dict
    path: Path | None = None

    @property
    def handoff_id(self) -> str:
        return str(self.data.get("handoff_id", ""))

    @property
    def dedup_key(self) -> str:
        return str(self.data.get("dedup_key", ""))

    @property
    def hop(self) -> int:
        return int(self.data.get("hop") or 1)

    @property
    def status(self) -> str:
        return str(self.data.get("status", ""))

    @property
    def email(self) -> dict:
        return self.data.setdefault("email", {})

    @property
    def route(self) -> dict:
        return self.data.setdefault("route", {})

    @property
    def agent(self) -> str:
        return str(self.route.get("agent", ""))

    def add_history(self, by: str, status: str, note: str, now: datetime | None = None) -> None:
        stamp = iso(now)
        self.data.setdefault("history", []).append(
            {"at": stamp, "by": by, "status": status, "note": note})
        self.data["status"] = status
        self.data["updated_at"] = stamp


def read_handoff(path: Path) -> Handoff | None:
    """Read one handoff file. A foreign contract is left alone with one warning."""
    data = read_json(path)
    if data is None:
        return None
    if data.get("contract") != CONTRACT:
        log.warn("skipping a file with another contract", path=str(path),
                 contract=str(data.get("contract")))
        return None
    return Handoff(data, Path(path))


# --------------------------------------------------------------------------
# the folder, heartbeats, intake
# --------------------------------------------------------------------------
def folder_contract(root: Path) -> str:
    """What `<root>/CONTRACT` says, or "" when the file is missing."""
    try:
        return (root / "CONTRACT").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def init_folder(settings: Settings | None = None) -> Path:
    """Create the folder, its sub-folders and `CONTRACT` (the router does this each pass)."""
    s = _settings(settings)
    root = handoff_dir(s)
    found = folder_contract(root)
    if found and found != CONTRACT:
        raise HandoffError(f"{root} speaks '{found}', this repo speaks '{CONTRACT}'. "
                           "Update the repos so they all match, or point handoff.dir elsewhere.")
    if not _writes(s):
        return root
    for name in FOLDERS:
        (root / name).mkdir(parents=True, exist_ok=True)
    for code in AGENT_CODES:
        for parent in ("queue", "claimed", "done"):
            (root / parent / code).mkdir(parents=True, exist_ok=True)
    if not found:
        tmp = root / "tmp" / f"CONTRACT.{os.getpid()}.tmp"
        tmp.write_text(CONTRACT + "\n", encoding="utf-8")
        os.replace(tmp, root / "CONTRACT")
    return root


def _heartbeat_at(path: Path) -> datetime | None:
    data = read_json(path)
    return parse_iso(data.get("at")) if data else None


def router_seen_minutes(settings: Settings | None = None, now: datetime | None = None) -> float | None:
    """Minutes since the router's last heartbeat, or None when there is none."""
    at = _heartbeat_at(handoff_dir(settings) / "router.heartbeat.json")
    return None if at is None else (utc(now) - at).total_seconds() / 60.0


def resolve_intake(settings: Settings | None = None, now: datetime | None = None) -> str:
    """`handoff` or `imap`. The router IS the intake, so it always answers `imap`.

    The function exists so the module is the same in all nine repos. An agent
    repo answers `handoff` when `intake.mode` says so, or in `auto` mode when
    the folder speaks `inbox-handoff/1` and the router heartbeat is fresh.
    """
    return "imap"


def write_router_heartbeat(pass_id: str, mailboxes: Iterable[str], *,
                           settings: Settings | None = None, now: datetime | None = None) -> None:
    s = _settings(settings)
    if not _writes(s):
        return
    root = handoff_dir(s)
    write_json_atomic(root, root / "router.heartbeat.json",
                      {"at": iso(now), "pass_id": pass_id, "mailboxes": list(mailboxes)})


def write_heartbeat(code: str, *, settings: Settings | None = None, version: str = VERSION,
                    slug: str = SLUG, now: datetime | None = None) -> None:
    """Rewrite `agents/<code>.heartbeat.json`. Agents call this on every pass."""
    s = _settings(settings)
    if not _writes(s):
        return
    root = handoff_dir(s)
    write_json_atomic(root, root / "agents" / f"{code}.heartbeat.json",
                      {"at": iso(now), "slug": slug, "version": version, "mode": s.mode})


def agent_age_minutes(code: str, settings: Settings | None = None,
                      now: datetime | None = None) -> float | None:
    at = _heartbeat_at(handoff_dir(settings) / "agents" / f"{code}.heartbeat.json")
    return None if at is None else (utc(now) - at).total_seconds() / 60.0


def agent_fresh(code: str, settings: Settings | None = None, now: datetime | None = None) -> bool:
    """True when `agents/<code>.heartbeat.json` is younger than `agent_stale_minutes`."""
    age = agent_age_minutes(code, settings, now)
    return age is not None and age <= float(cfg(settings, "agent_stale_minutes"))


# --------------------------------------------------------------------------
# claims (one owner per email) and threads
# --------------------------------------------------------------------------
def claim_path(key: str, settings: Settings | None = None) -> Path:
    return handoff_dir(settings) / "claims" / f"{key}.json"


def read_claim(key: str, settings: Settings | None = None) -> dict | None:
    return read_json(claim_path(key, settings))


def claim_email(dedup_key: str, owner: str, handoff_id: str, *, settings: Settings | None = None,
                now: datetime | None = None) -> bool:
    """Take the exclusive claim on one email. False: another owner holds it.

    The same owner asking again is fine (True): a router that crashed between the
    claim and the queue file picks up where it stopped. On a dry run nothing is
    created; the answer says whether the claim would succeed.
    """
    s = _settings(settings)
    path = claim_path(dedup_key, s)
    existing = read_json(path)
    if existing is not None:
        return existing.get("owner") == owner
    if not _writes(s):
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"dedup_key": dedup_key, "owner": owner, "handoff_id": handoff_id,
                       "at": iso(now)}, indent=2) + "\n"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        other = read_json(path) or {}
        return other.get("owner") == owner
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    return True


def register_thread(message_id: str, agent: str, item_id: Any, quote_id: str = "", *,
                    settings: Settings | None = None, now: datetime | None = None) -> Path | None:
    """Record a Message-ID we SENT so a reply in that thread finds its way back."""
    s = _settings(settings)
    if not _writes(s) or not _strip_id(message_id):
        return None
    root = handoff_dir(s)
    return write_json_atomic(root, root / "threads" / f"{thread_key(message_id)}.json",
                             {"message_id": message_id, "agent": agent, "item_id": item_id,
                              "quote_id": quote_id, "at": iso(now)})


def find_thread(message_ids: Iterable[str], settings: Settings | None = None) -> dict | None:
    """The first `threads/` file that matches any of these Message-IDs."""
    root = handoff_dir(settings) / "threads"
    for mid in message_ids:
        if not _strip_id(mid):
            continue
        data = read_json(root / f"{thread_key(mid)}.json")
        if data is not None:
            return data
    return None


def split_ids(*headers: str) -> list[str]:
    """Message-IDs out of an In-Reply-To / References header, newest reference first."""
    ids: list[str] = []
    for header in headers:
        ids += re.findall(r"<[^<>\s]+>", header or "")
    return list(dict.fromkeys(reversed(ids)))


# --------------------------------------------------------------------------
# quotes (written by enquiry, groups, events; read by follow-up)
# --------------------------------------------------------------------------
def write_quote(quote: dict, *, settings: Settings | None = None,
                now: datetime | None = None) -> Path | None:
    s = _settings(settings)
    if not _writes(s):
        return None
    qid = str(quote.get("quote_id", ""))
    if not re.fullmatch(r"Q-(ENQ|GRP|EVT)-\d{8}-\d{4}", qid):
        raise HandoffError(f"bad quote_id '{qid}' (want Q-ENQ-YYYYMMDD-NNNN)")
    body = {"contract": CONTRACT, "status": "open", "shadow": False, "chases": [],
            "closed_reason": "", **quote, "updated_at": iso(now)}
    root = handoff_dir(s)
    return write_json_atomic(root, root / "quotes" / f"{qid}.json", body)


def read_quote(quote_id: str, settings: Settings | None = None) -> dict | None:
    return read_json(handoff_dir(settings) / "quotes" / f"{quote_id}.json")


def read_quotes(status: str | None = "open", *, settings: Settings | None = None) -> list[dict]:
    """Every quote with this status (`None` = all), oldest first."""
    out = []
    for path in _json_files(handoff_dir(settings) / "quotes"):
        data = read_json(path)
        if data is None or data.get("contract") != CONTRACT:
            continue
        if status is None or data.get("status") == status:
            out.append(data)
    return sorted(out, key=lambda q: str(q.get("sent_at", "")))


def update_quote(quote_id: str, *, settings: Settings | None = None,
                 now: datetime | None = None, **fields: Any) -> dict | None:
    """Merge fields into one quote file. None when the quote does not exist."""
    s = _settings(settings)
    data = read_quote(quote_id, s)
    if data is None:
        return None
    data.update(fields)
    data["updated_at"] = iso(now)
    if _writes(s):
        root = handoff_dir(s)
        write_json_atomic(root, root / "quotes" / f"{quote_id}.json", data)
    return data


# --------------------------------------------------------------------------
# agent side of the queue: claim, finish, return
# --------------------------------------------------------------------------
def claim_next(code: str, limit: int | None = None, *, settings: Settings | None = None,
               now: datetime | None = None) -> list[Handoff]:
    """Claim queued files for one agent, oldest first (`os.rename`, so only one wins).

    On a dry run nothing is renamed: the files are returned where they lie.
    """
    s = _settings(settings)
    root = handoff_dir(s)
    out: list[Handoff] = []
    for path in _json_files(root / "queue" / code):
        if limit is not None and len(out) >= limit:
            break
        h = read_handoff(path)
        if h is None:
            continue
        if not _writes(s):
            out.append(h)
            continue
        target = root / "claimed" / code / path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(path, target)
        except FileNotFoundError:
            continue  # another process took it
        h.path = target
        h.add_history(SLUG, "claimed", f"claimed by {AGENT_SLUGS.get(code, code)}", now)
        write_json_atomic(root, target, h.data)
        out.append(h)
    return out


def finish(h: Handoff, result: dict, *, settings: Settings | None = None,
           now: datetime | None = None) -> Path | None:
    """Write `done/<code>/<date>/<id>.json` with the result.

    Called again later, it rewrites the same done file (the team approved, edited,
    rejected or sent), so the done file is always the latest truth.
    """
    s = _settings(settings)
    if not _writes(s):
        return None
    root = handoff_dir(s)
    code = h.agent
    already = h.path is not None and "done" in h.path.parts and h.path.exists()
    target = h.path if already else root / "done" / code / local_date(s, now) / f"{h.handoff_id}.json"
    result = normalize_result(result, AGENT_SLUGS.get(code, SLUG), iso(now))
    h.data["result"] = result
    h.add_history(str(result.get("by") or SLUG), "done",
                  f"{result.get('outcome', 'done')}: {result.get('summary', '')}"[:200], now)
    write_json_atomic(root, target, h.data)
    claimed = root / "claimed" / code / f"{h.handoff_id}.json"
    if not already and claimed.exists():
        claimed.unlink()
    h.path = target
    return target


def return_to_router(h: Handoff, reason: str, *, settings: Settings | None = None,
                     now: datetime | None = None) -> Path | None:
    """Hand a claimed file back: not mine, or I cannot do it. The router re-routes it."""
    s = _settings(settings)
    if not _writes(s):
        return None
    root = handoff_dir(s)
    code = h.agent
    tried = list(h.route.get("tried_agents") or [])
    if code and code not in tried:
        tried.append(code)
    h.route["tried_agents"] = tried
    h.data["result"] = returned_result(reason, AGENT_SLUGS.get(code, SLUG), iso(now))
    h.add_history(AGENT_SLUGS.get(code, SLUG), "returned", reason[:200], now)
    target = root / "returned" / f"{h.handoff_id}.json"
    write_json_atomic(root, target, h.data)
    claimed = root / "claimed" / code / f"{h.handoff_id}.json"
    if claimed.exists():
        claimed.unlink()
    h.path = target
    return target


# --------------------------------------------------------------------------
# attachments, listings
# --------------------------------------------------------------------------
def save_attachments_for(key: str, attachments: list, *, settings: Settings | None = None) -> list[dict]:
    """Save attachment bytes under `attachments/<dedup_key>/`; return the handoff rows.

    Paths in the rows are relative to the handoff folder. Files over the size cap
    keep `"path": ""`. On a dry run nothing is written and every path is "".
    """
    from core.adapters.base import save_attachments
    s = _settings(settings)
    if attachments and _writes(s):
        root = handoff_dir(s)
        save_attachments(attachments, root / "attachments" / key, relative_to=root)
    return [a.to_dict() for a in attachments]


def list_files(folder: str, settings: Settings | None = None) -> list[Handoff]:
    """Every handoff file in `queue`, `claimed`, `done`, `returned` or `human` (recursive)."""
    base = handoff_dir(settings) / folder
    if not base.is_dir():
        return []
    out = []
    for path in sorted(base.rglob("*.json")):
        h = read_handoff(path)
        if h is not None:
            out.append(h)
    return out


def status_counts(settings: Settings | None = None) -> dict[str, dict[str, int]]:
    """`{folder: {agent code: files}}` for `make handoff-status`."""
    counts: dict[str, dict[str, int]] = {}
    for folder in ("queue", "claimed", "done", "returned", "human"):
        per: dict[str, int] = {}
        for h in list_files(folder, settings):
            key = h.path.relative_to(handoff_dir(settings) / folder).parts[0] \
                if folder in ("queue", "claimed", "done") else (h.agent or "-")
            per[key] = per.get(key, 0) + 1
        counts[folder] = per
    return counts


# --------------------------------------------------------------------------
# ROUTER ONLY: the intent -> agent map, the queue writers, re-routing, the reaper
# --------------------------------------------------------------------------
INTENT_AGENT = {
    "rate_availability": "enquiry", "new_booking_request": "enquiry",
    "group_booking": "groups", "corporate_rate": "groups",
    "event_wedding": "events", "event_meeting": "events", "event_other": "events",
    "date_change": "changes", "cancellation": "changes", "late_checkout": "changes",
    "early_checkin": "changes", "room_change": "changes", "name_change": "changes",
    "ota_notification": "ota",
    "pre_arrival_request": "concierge", "transfer": "concierge", "table_booking": "concierge",
    "special_occasion": "concierge", "provider_reply": "concierge",
    "supplier_invoice": "invoices", "supplier_statement": "invoices",
    "payment_reminder": "invoices",
    "general_question": "human", "complaint": "human", "feedback": "human",
    "job_application": "human", "sales_pitch": "human", "other": "human",
    "spam": "ignore",
}


def build_handoff(key: str, mailbox: dict, email: dict, route: dict, *, hop: int = 1,
                  settings: Settings | None = None, note: str = "",
                  now: datetime | None = None) -> Handoff:
    """A new `queued` handoff object (nothing is written yet)."""
    ttl = float(cfg(settings, "ttl_hours"))
    stamp = iso(now)
    base_route = {"agent": "", "intent": "", "confidence": 0.0, "needs_person": False,
                  "reasons": [], "decided_by": "rule", "rule": "", "secondary_intents": [],
                  "facts": {}, "reservation_ref": "", "quote_id": "", "tried_agents": []}
    data = {
        "contract": CONTRACT, "handoff_id": handoff_id(key, hop), "dedup_key": key, "hop": hop,
        "status": "queued", "created_at": stamp, "updated_at": stamp,
        "expires_at": iso(utc(now) + timedelta(hours=ttl)), "attempts": 0,
        "mailbox": {"name": mailbox.get("name", ""), "address": mailbox.get("address", "")},
        "email": email, "route": {**base_route, **route},
        "history": [{"at": stamp, "by": SLUG, "status": "queued", "note": note}],
        "result": None,
    }
    return Handoff(data)


def write_queue(h: Handoff, *, settings: Settings | None = None) -> Path | None:
    """Write `queue/<agent>/<id>.json` (router only). None on a dry run."""
    s = _settings(settings)
    code = h.agent
    if code not in AGENT_CODES or code in NO_QUEUE:
        raise HandoffError(f"the router writes no queue for '{code}'")
    if not _writes(s):
        return None
    root = handoff_dir(s)
    h.data["status"] = "queued"
    h.path = write_json_atomic(root, root / "queue" / code / f"{h.handoff_id}.json", h.data)
    return h.path


def write_human(h: Handoff, reason: str, *, settings: Settings | None = None,
                now: datetime | None = None) -> Path | None:
    """Write `human/<id>.json`: a person handles it in the mailbox (router only)."""
    s = _settings(settings)
    if reason and reason not in h.route.setdefault("reasons", []):
        h.route["reasons"].append(reason)
    h.route["needs_person"] = True
    prior = h.route.get("agent", "")
    if prior and prior not in ("human", "ignore"):
        tried = list(h.route.get("tried_agents") or [])
        if prior not in tried:
            tried.append(prior)
        h.route["tried_agents"] = tried
    h.route["agent"] = "human"
    h.add_history(SLUG, "human", reason[:200], now)
    if not _writes(s):
        return None
    root = handoff_dir(s)
    h.path = write_json_atomic(root, root / "human" / f"{h.handoff_id}.json", h.data)
    return h.path


def _requeue(h: Handoff, root: Path, *, now: datetime | None) -> Path:
    h.data["status"] = "queued"
    return write_json_atomic(root, root / "queue" / h.agent / f"{h.handoff_id}.json", h.data)


def reroute_returned(h: Handoff, *, settings: Settings | None = None,
                     agent_map: dict | None = None, now: datetime | None = None,
                     ) -> tuple[str, Handoff | None, str]:
    """Re-route one `returned/` file (router only).

    Returns `(action, new_handoff, reason)`, action `queued` or `human`. The next
    agent is the first `secondary_intents` entry whose agent is not in
    `tried_agents`, and only while `hop < max_hops`. Anything else goes to `human/`.
    """
    s = _settings(settings)
    amap = {**INTENT_AGENT, **(agent_map or {})}
    tried = list(h.route.get("tried_agents") or [])
    if h.agent and h.agent not in tried and h.agent not in ("human", "ignore"):
        tried.append(h.agent)
    max_hops = int(cfg(s, "max_hops"))
    summary = str((h.data.get("result") or {}).get("summary") or "returned")
    pick: tuple[str, str] | None = None
    if h.hop < max_hops:
        for intent in h.route.get("secondary_intents") or []:
            agent = amap.get(intent)
            if agent and agent not in tried:
                pick = (intent, agent)
                break
    root = handoff_dir(s)
    source = h.path
    if pick is None or pick[1] in ("human", "ignore"):
        why = ("hop limit reached" if h.hop >= max_hops else "no other agent to try")
        reason = f"{AGENT_SLUGS.get(h.agent, h.agent)} returned it ({summary}); {why}"
        h.route["tried_agents"] = tried
        new = Handoff(json.loads(json.dumps(h.data)))
        new.data["hop"] = h.hop
        write_human(new, reason, settings=s, now=now)
        if _writes(s) and source is not None and source.exists():
            source.unlink()
        return "human", new, reason
    intent, agent = pick
    if not agent_fresh(agent, s, now):
        reason = f"inbox-{agent.replace('_', '-')}-ai is not running"
        h.route["tried_agents"] = tried
        new = Handoff(json.loads(json.dumps(h.data)))
        write_human(new, reason, settings=s, now=now)
        if _writes(s) and source is not None and source.exists():
            source.unlink()
        return "human", new, reason
    new = Handoff(json.loads(json.dumps(h.data)))
    hop = h.hop + 1
    stamp = iso(now)
    new.data.update({"handoff_id": handoff_id(h.dedup_key, hop), "hop": hop, "attempts": 0,
                     "created_at": stamp, "expires_at": iso(utc(now) + timedelta(
                         hours=float(cfg(s, "ttl_hours")))), "result": None})
    new.route.update({"agent": agent, "intent": intent, "tried_agents": tried,
                      "decided_by": "rule", "rule": "reroute_returned", "needs_person": False,
                      "reasons": []})
    reason = f"re-routed to {agent}: {summary}"
    new.add_history(SLUG, "queued", reason[:200], now)
    if _writes(s):
        write_queue(new, settings=s)
        if source is not None and source.exists():
            source.unlink()
    return "queued", new, reason


def _claimed_age(h: Handoff, path: Path, now: datetime | None) -> timedelta:
    """How long a claimed file has been claimed.

    An agent that follows this module rewrites the file with `status: claimed`, so
    `updated_at` is the claim time. A file that was only renamed keeps its old
    `updated_at`; then the inode change time of the rename is the best clock.
    """
    at = parse_iso(h.data.get("updated_at")) if h.status == "claimed" else None
    if at is None:
        try:
            at = datetime.fromtimestamp(path.stat().st_ctime, tz=timezone.utc)
        except OSError:
            return timedelta(0)
    return utc(now) - at


def _event(action: str, h: Handoff, reason: str, **extra: Any) -> dict:
    return {"action": action, "handoff_id": h.handoff_id, "dedup_key": h.dedup_key,
            "agent": h.agent, "reason": reason, **extra}


def reap(settings: Settings | None = None, *, now: datetime | None = None,
         agent_map: dict | None = None) -> list[dict]:
    """The router's housekeeping pass (router only). Returns what it did.

    a) claimed files older than `claim_timeout_minutes` go back to the queue with
       `attempts + 1`; at 3 attempts they go to `human/`.
    b) queued files past `expires_at` go to `human/`.
    c) `returned/` files are re-routed.
    d) `done/` files and `claims/` older than `retention_days` are deleted, with
       the attachments of an email nothing else still holds.
    On a dry run it reports and writes nothing.
    """
    s = _settings(settings)
    root = handoff_dir(s)
    events: list[dict] = []
    if not root.is_dir():
        return events
    writes = _writes(s)
    timeout = timedelta(minutes=float(cfg(s, "claim_timeout_minutes")))
    ttl_hours = cfg(s, "ttl_hours")

    # a) claim timeouts
    for path in sorted((root / "claimed").glob("*/*.json")):
        h = read_handoff(path)
        if h is None or _claimed_age(h, path, now) < timeout:
            continue
        attempts = int(h.data.get("attempts") or 0) + 1
        h.data["attempts"] = attempts
        if attempts >= 3:
            reason = "agent failed 3 times"
            write_human(h, reason, settings=s, now=now)
            if writes:
                path.unlink(missing_ok=True)
            events.append(_event("human", h, reason, attempts=attempts))
        else:
            reason = f"claim timed out after {int(timeout.total_seconds() // 60)} min (attempt {attempts})"
            h.add_history(SLUG, "queued", reason, now)
            if writes:
                _requeue(h, root, now=now)
                path.unlink(missing_ok=True)
            events.append(_event("requeued", h, reason, attempts=attempts))

    # b) queue TTL
    for path in sorted((root / "queue").glob("*/*.json")):
        h = read_handoff(path)
        expires = parse_iso(h.data.get("expires_at")) if h else None
        if h is None or expires is None or utc(now) < expires:
            continue
        reason = f"no agent claimed it within {ttl_hours} h"
        write_human(h, reason, settings=s, now=now)
        if writes:
            path.unlink(missing_ok=True)
        events.append(_event("human", h, reason))

    # c) returned files
    for path in _json_files(root / "returned"):
        h = read_handoff(path)
        if h is None:
            continue
        action, new, reason = reroute_returned(h, settings=s, agent_map=agent_map, now=now)
        events.append(_event(action, new or h, reason, hop=(new or h).hop))

    # d) retention
    days = int(cfg(s, "retention_days"))
    cutoff = utc(now) - timedelta(days=days)
    removed_keys: set[str] = set()
    for path in sorted((root / "done").glob("*/*/*.json")):
        stamp = parse_iso(path.parent.name)
        if stamp is None or stamp >= cutoff:
            continue
        h = read_handoff(path)
        if writes:
            path.unlink(missing_ok=True)
        if h is not None:
            removed_keys.add(h.dedup_key)
            events.append(_event("deleted", h, f"done more than {days} days ago"))
    for path in _json_files(root / "claims"):
        data = read_json(path) or {}
        at = parse_iso(data.get("at"))
        if at is not None and at < cutoff:
            if writes:
                path.unlink(missing_ok=True)
            removed_keys.add(str(data.get("dedup_key", "")))
            events.append({"action": "deleted", "handoff_id": str(data.get("handoff_id", "")),
                           "dedup_key": str(data.get("dedup_key", "")), "agent": "",
                           "reason": f"claim older than {days} days"})
    if writes:
        live: set[str] = set()
        for folder in ("queue", "claimed", "returned", "human"):
            live |= {h.dedup_key for h in list_files(folder, s)}
        for key in removed_keys - live:
            folder = root / "attachments" / key
            if key and folder.is_dir():
                for f in folder.iterdir():
                    f.unlink(missing_ok=True)
                folder.rmdir()
        for date_dir in (root / "done").glob("*/*"):
            if date_dir.is_dir() and not any(date_dir.iterdir()):
                date_dir.rmdir()
    return events
