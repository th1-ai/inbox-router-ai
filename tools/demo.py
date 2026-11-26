#!/usr/bin/env python3
"""tools/demo.py - the whole Switchboard on the bundled fixtures, zero credentials.

    make demo
    python3 tools/demo.py

Forces `llm.provider=mock`, `mode=shadow` and the `mock` mailbox, whatever
config/hotel.yaml says. It uses its own database (data/demo/demo.db) and its own
handoff folder (data/demo-handoff/), never your shared folder, and wipes both on
every run so the output is the same every time.

What it shows, in order: 26 sample emails in 4 mailboxes are sorted and handed off;
stand-in agents (demo only, they write no drafts) claim and finish some of the files,
and one returns a file so you can watch it re-routed; then the morning digest and the
report. The last line is `DEMO OK`.
"""

from __future__ import annotations

import shutil
import sys
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, load_settings, repo_root, sub_data_dir  # noqa: E402
from core.store import Store  # noqa: E402
from tools import digest, engine, handoff, report  # noqa: E402
from tools.handoff import AGENT_CODES, AGENT_SLUGS, NO_QUEUE  # noqa: E402


def seed_folder(settings) -> Path:
    """A fresh demo folder: contract, fresh heartbeats for all 8 agents, quotes, threads."""
    root = handoff.handoff_dir(settings)
    if root.exists():
        shutil.rmtree(root)
    handoff.init_folder(settings)
    for code in AGENT_CODES:
        handoff.write_heartbeat(code, settings=settings, slug=AGENT_SLUGS[code])
    src = repo_root() / "fixtures" / "inbound"
    for sub in ("quotes", "threads"):
        for path in sorted((src / sub).glob("*.json")):
            shutil.copy(path, root / sub / path.name)
    return root


def stand_in_agents(settings, store) -> dict:
    """Demo only: claim and finish queued files so the digest and report have data.

    The stand-ins write no draft and send nothing. `enquiry` returns one file, so the
    router's re-route can be seen. Timings are simulated (received + 2..9 minutes).
    """
    done = returned = 0
    for code in AGENT_CODES:
        if code in NO_QUEUE:
            continue
        for h in handoff.claim_next(code, settings=settings):
            if code == "enquiry" and h.route.get("secondary_intents"):
                handoff.return_to_router(h, "[demo stand-in] this looks like a change request",
                                         settings=settings)
                returned += 1
                continue
            received = handoff.parse_iso(h.email.get("received_at")) or handoff.utc()
            minutes = 2 + (len(h.dedup_key) + ord(h.dedup_key[0])) % 8
            outcome = "needs_human" if h.route.get("needs_person") else "drafted"
            handoff.finish(h, {"outcome": outcome, "by": AGENT_SLUGS[code] + " [demo stand-in]",
                               "item_id": None, "review_status": "pending_review"
                               if outcome == "drafted" else "needs_human",
                               "summary": "demo stand-in: no real draft was written",
                               "quote_id": "", "at": handoff.iso(received + timedelta(minutes=minutes))},
                           settings=settings)
            done += 1
    return {"done": done, "returned": returned}


def main() -> int:
    try:
        settings = load_settings(demo=True)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    for noisy in (engine.log, handoff.log):
        noisy.quiet = True          # the table below is the readable version of these lines
    demo_db = sub_data_dir("demo") / "demo.db"
    if demo_db.exists():
        demo_db.unlink()
    store = engine.open_store(settings, path=demo_db)
    root = seed_folder(settings)
    print("Inbox Router demo - sample emails in 4 mailboxes (fixtures/emails/), "
          f"handoff folder {root.relative_to(repo_root())}/\n")

    stats = engine.run_pass(settings, store, provider="mock")
    print(f"{'mailbox':<13}{'goes to':<11}{'email':<46}why")
    for mailbox, subject, route in stats.table:
        why = "; ".join(route.reasons) or (f"rule {route.rule}" if route.decided_by == "rule"
                                           else f"{route.intent} {route.confidence:.2f}")
        mark = "*" if route.needs_person and route.agent != "human" else " "
        print(f"{mailbox:<13}{route.agent + mark:<11}{subject[:44]:<46}{why[:58]}")
    print("(* = an agent drafts, a person decides)\n")

    standing = stand_in_agents(settings, store)
    reaped = handoff.reap(settings, agent_map=engine.ctx_agent_map(settings))
    engine.apply_reap_events(store, reaped, settings)
    for ev in reaped:
        print(f"reaper: {ev['action']}: {ev['reason']}")
    standing2 = stand_in_agents(settings, store)
    print(f"stand-in agents finished {standing['done'] + standing2['done']} files "
          f"(demo only, no drafts) and returned {standing['returned']}.\n")

    print("Files in the handoff folder (folder: count per agent)")
    for folder, per in handoff.status_counts(settings).items():
        print(f"  {folder:<9}" + (", ".join(f"{k} {v}" for k, v in sorted(per.items())) or "-"))

    status, text = digest.run_digest(settings, store, "morning")
    print("\n" + text)
    print(report.render(report.collect(settings, store, days=7), settings))

    print("Nothing was sent, marked as read, moved or deleted: mode is shadow, and the router never replies.")
    print("Next: `make review` for the items that need a person, or read workflows/10-route.md.\n")
    print(f"DEMO OK - {engine.summary(stats, settings.mode)}")
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
