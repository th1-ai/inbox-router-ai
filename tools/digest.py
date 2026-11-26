#!/usr/bin/env python3
"""tools/digest.py - the morning digest for the hotel's own team.

    python3 tools/digest.py --kind morning       # what came in, where it went, what waits
    python3 tools/digest.py --kind afternoon     # the optional second run
    python3 tools/digest.py --kind morning --dry-run

One digest per (date, kind): a second run on the same day does nothing. The digest is
always saved to `data/exports/digest-<date>.md` and printed. It is emailed to
`contacts.escalation_email` only when `digest.send: true`, `mode: live` and the
`send_digest` action passes the write guard. In `mode: shadow` that guard blocks the
send, so the file is the digest.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, Settings, load_settings, sub_data_dir  # noqa: E402
from core.review import WriteBlocked  # noqa: E402
from core.store import Store, StoreError  # noqa: E402
from tools import engine, handoff, inbox_mail  # noqa: E402
from tools.handoff import AGENT_CODES, AGENT_SLUGS, HandoffError  # noqa: E402

OPEN_STATES = ("", "pending_review", "needs_human", "new")


def _line(h: handoff.Handoff, extra: str = "") -> str:
    e = h.email
    box = h.data.get("mailbox", {}).get("name", "")
    text = f"- [{box}] {e.get('subject', '(no subject)')} ({e.get('from_email', '')})"
    return text + (f": {extra}" if extra else "")


def collect(settings: Settings, store: Store, now: datetime | None = None) -> dict:
    """The numbers and lists a digest is made of (no formatting)."""
    now = handoff.utc(now)
    handled = {i.external_id for i in store.list_items(status="approved", kind="email", limit=100000)}
    needs_person, waiting = [], {}
    for h in handoff.list_files("human", settings):
        if h.dedup_key not in handled:
            needs_person.append(_line(h, "; ".join(h.route.get("reasons") or ["needs a person"])))
    for h in handoff.list_files("done", settings):
        result = h.data.get("result") or {}
        if result.get("outcome") not in ("drafted", "needs_human"):
            continue
        if result.get("review_status") not in OPEN_STATES:
            continue          # the team already approved, edited, rejected or sent it
        flag = "needs a person first" if (result.get("outcome") == "needs_human"
                                          or h.route.get("needs_person")) else ""
        waiting.setdefault(h.agent, []).append(
            _line(h, "; ".join(x for x in (flag, str(result.get("summary", ""))) if x)))
    since = handoff.iso(now - timedelta(hours=24))
    rows = store.db.execute(
        "SELECT agent, COUNT(*) AS n FROM routes WHERE hop = 1 AND created_at >= ? GROUP BY agent",
        (since.replace("Z", "+00:00"),)).fetchall()
    came_in = {r["agent"]: r["n"] for r in rows}
    ignored = store.db.execute(
        "SELECT COUNT(*) AS n FROM items WHERE kind='email' AND review_status='skipped' "
        "AND updated_at >= ?", (since.replace("Z", "+00:00"),)).fetchone()["n"]
    not_running = [AGENT_SLUGS[c] for c in AGENT_CODES
                   if c != "follow_up" and not handoff.agent_fresh(c, settings, now)]
    return {"needs_person": needs_person, "waiting": waiting, "came_in": came_in,
            "ignored": ignored, "not_running": not_running}


def render(settings: Settings, data: dict, kind: str, day: str) -> str:
    out = [f"{settings.hotel.name}: inbox digest, {day} ({kind})", ""]
    total = sum(data["came_in"].values()) + data["ignored"]
    out.append(f"Came in during the last 24 hours: {total}")
    for agent, n in sorted(data["came_in"].items()):
        out.append(f"- {agent}: {n}")
    if data["ignored"]:
        out.append(f"- ignored (auto-replies, newsletters, our own mail): {data['ignored']}")
    out += ["", f"Needs a person ({len(data['needs_person'])})"]
    out += data["needs_person"] or ["- nothing"]
    n_waiting = sum(len(v) for v in data["waiting"].values())
    out += ["", f"Drafts waiting for your OK ({n_waiting})"]
    for agent, lines in sorted(data["waiting"].items()):
        out.append(f"{AGENT_SLUGS.get(agent, agent)} ({len(lines)})")
        out += lines
    if not n_waiting:
        out.append("- nothing")
    out += ["", f"Agents not running ({len(data['not_running'])})"]
    out += [f"- {slug}: no recent heartbeat" for slug in data["not_running"]] or ["- all running"]
    out.append("")
    return "\n".join(out)


def run_digest(settings: Settings, store: Store, kind: str = "morning",
               now: datetime | None = None) -> tuple[str, str]:
    """Build, save and (when allowed) send one digest. Returns `(status, text)`.

    status: `saved` (file written, send blocked or off), `sent`, `exists` (already
    done today) or `preview` (dry run).
    """
    day = handoff.local_date(settings, now)
    text = render(settings, collect(settings, store, now), kind, day)
    if settings.dry_run:
        return "preview", text
    row = store.db.execute("SELECT * FROM digests WHERE date=? AND kind=?", (day, kind)).fetchone()
    if row is not None:
        return "exists", text
    suffix = "" if kind == "morning" else f"-{kind}"
    path = sub_data_dir("exports") / f"digest-{day}{suffix}.md"
    path.write_text(text, encoding="utf-8")
    status, sent_at = "saved", None
    if settings.agent_get("digest.send", False):
        to = settings.contacts.escalation_email or str(settings.contacts.manager.get("email", ""))
        try:
            inbox_mail.send_digest(settings, to, f"{settings.hotel.name}: inbox digest {day}", text)
            status, sent_at = "sent", handoff.iso(now)
        except WriteBlocked as exc:
            status = "saved"
            print(f"digest not emailed: {str(exc).splitlines()[0]}", file=sys.stderr)
    store.db.execute("INSERT INTO digests (date, kind, path, sent_at) VALUES (?,?,?,?)",
                     (day, kind, str(path), sent_at))
    return status, text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--kind", choices=["morning", "afternoon"], default="morning")
    parser.add_argument("--dry-run", action="store_true", help="print the digest, save nothing")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(dry_run=args.dry_run)
        store = engine.open_store(settings)
    except (ConfigError, StoreError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        status, text = run_digest(settings, store, args.kind)
    except (AdapterError, HandoffError, StoreError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()
    if status == "exists":
        print(f"the {args.kind} digest for today already exists: nothing sent twice")
        return 0
    print(text)
    print({"saved": "Saved to data/exports/. Nothing was emailed.", "sent": "Emailed to your team.",
           "preview": "Dry run: nothing saved."}[status])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
