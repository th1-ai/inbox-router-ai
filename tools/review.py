#!/usr/bin/env python3
"""tools/review.py - the emails that need a person.

    python3 tools/review.py list                  # emails the router sent to a person
    python3 tools/review.py show <id>             # the email, the reasons, the file trail
    python3 tools/review.py handled <id>          # a person dealt with it in the mailbox
    python3 tools/review.py reroute <id> <agent>  # send it to an agent after all
    python3 tools/review.py stale                 # go-live step (a no-op here: see its message)

The router never replies to anyone, so there is no draft to approve here. A person
answers these emails in the mailbox itself. `handled` only tells the digest to stop
listing the email. `reroute` writes a new hop for the agent you name (`decided_by:
human`); it works in shadow mode too, because a handoff file is internal state.
Ids can be shortened to the first 8 characters.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, Settings, load_settings  # noqa: E402
from core.review import approve, list_queue  # noqa: E402
from core.store import Item, Store, StoreError  # noqa: E402
from tools import engine, handoff, router  # noqa: E402
from tools.handoff import AGENT_CODES, NO_QUEUE, HandoffError  # noqa: E402


def resolve(store: Store, ident: str) -> Item:
    matches = [i for i in store.list_items(kind="email", limit=1_000_000)
               if i.id.startswith(ident) or i.external_id.startswith(ident)]
    if not matches:
        raise StoreError(f"no email with id '{ident}'. Run `python3 tools/review.py list`.")
    if len(matches) > 1:
        raise StoreError(f"'{ident}' matches {len(matches)} emails. Type more characters.")
    return matches[0]


def cmd_list(store: Store, args) -> int:
    items = list_queue(store, kind="email", limit=args.limit)
    if not items:
        print("No email is waiting for a person.")
        return 0
    print(f"{len(items)} email(s) for a person:\n")
    for item in items:
        p = item.payload or {}
        why = "; ".join((p.get("route") or {}).get("reasons") or ["needs a person"])
        sample = " [SAMPLE]" if item.is_sample else ""
        print(f"  {item.id[:8]}  {item.review_status:<12} [{(p.get('mailbox') or {}).get('name', '?')}] "
              f"{str(p.get('subject', ''))[:44]}{sample}\n            {why}")
    print("\nRun `python3 tools/review.py show <id>` to read one.")
    return 0


def cmd_show(store: Store, args) -> int:
    item = resolve(store, args.id)
    p = item.payload or {}
    email, route = p.get("email") or {}, p.get("route") or {}
    print(f"id        {item.id}\nstatus    {item.review_status}\nmailbox   {(p.get('mailbox') or {}).get('name')}"
          f"\nfrom      {p.get('from_email')}\nsubject   {p.get('subject')}"
          f"\nreceived  {email.get('received_at', p.get('received_at'))}"
          f"\ngoes to   {route.get('agent')}  ({route.get('decided_by')} {route.get('rule') or route.get('intent')})")
    for reason in route.get("reasons") or []:
        print(f"reason    {reason}")
    print("\n" + (email.get("body_text") or "(no body saved)")[:1500])
    print("\nTrail:")
    for ev in store.list_events(item.id):
        print(f"  {ev['ts']}  {ev['actor']:<6} {ev['action']}")
    return 0


def cmd_handled(store: Store, args) -> int:
    item = resolve(store, args.id)
    approve(store, item.id, note=args.note or "handled by a person in the mailbox")
    print(f"marked handled: {item.id[:8]}. The digest stops listing it. The email stays in the mailbox.")
    return 0


def cmd_reroute(store: Store, settings: Settings, args) -> int:
    item = resolve(store, args.id)
    code = args.agent
    if code not in AGENT_CODES or code in NO_QUEUE:
        print(f"error: '{code}' is not an agent the router writes to. "
              f"Choose one of: {', '.join(c for c in AGENT_CODES if c not in NO_QUEUE)}.", file=sys.stderr)
        return 1
    if item.review_status != "needs_human":
        print(f"error: this email is '{item.review_status}', not waiting for a person.", file=sys.stderr)
        return 1
    if not handoff.agent_fresh(code, settings) and not args.force:
        print(f"error: inbox-{code.replace('_', '-')}-ai is not running (no fresh heartbeat). "
              "Start it, or add --force to queue the file anyway.", file=sys.stderr)
        return 1
    p = item.payload or {}
    old = handoff.read_handoff(handoff.handoff_dir(settings) / "human" / f"{p.get('handoff_id', '')}.json")
    if old is None:
        print("error: the human/ file for this email is gone (retention?).", file=sys.stderr)
        return 1
    hop = old.hop + 1
    new = handoff.Handoff(json.loads(json.dumps(old.data)))
    stamp = handoff.iso()
    new.data.update({"handoff_id": handoff.handoff_id(old.dedup_key, hop), "hop": hop, "attempts": 0,
                     "created_at": stamp, "result": None})
    new.route.update({"agent": code, "decided_by": "human", "rule": "human_reroute",
                      "needs_person": False, "reasons": []})
    new.add_history("human", "queued", f"a person sent it to {code}")
    handoff.write_queue(new, settings=settings)
    store.db.execute(
        "INSERT OR IGNORE INTO routes (item_id, handoff_id, hop, agent, intent, confidence, "
        "needs_person, reasons_json, decided_by, rule, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (item.id, new.handoff_id, hop, code, item.intent or "", 1.0, 0, "[]", "human",
         "human_reroute", stamp))
    approve(store, item.id, note=f"sent to {code} by a person")
    print(f"queued {new.handoff_id} for {code}. The email stays in the mailbox.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_list = sub.add_parser("list", help="emails waiting for a person")
    p_list.add_argument("--human", action="store_true", help="same as the default; kept for muscle memory")
    p_list.add_argument("--limit", type=int, default=100)
    sub.add_parser("show", help="read one").add_argument("id")
    p_handled = sub.add_parser("handled", help="a person dealt with it")
    p_handled.add_argument("id")
    p_handled.add_argument("--note", default="")
    p_re = sub.add_parser("reroute", help="send it to an agent")
    p_re.add_argument("id")
    p_re.add_argument("agent", help=", ".join(c for c in AGENT_CODES if c not in NO_QUEUE))
    p_re.add_argument("--force", action="store_true", help="queue it even if the agent looks stopped")
    sub.add_parser("stale", help="go-live step; the router has no send queue to clear")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
        store = engine.open_store(settings)
    except (ConfigError, StoreError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        if args.command == "list":
            return cmd_list(store, args)
        if args.command == "show":
            return cmd_show(store, args)
        if args.command == "handled":
            return cmd_handled(store, args)
        if args.command == "reroute":
            return cmd_reroute(store, settings, args)
        print("Nothing to clear: the router sends nothing to guests, so no shadow-era send queue "
              "exists. Emails for a person stay on the list until someone marks them handled.")
        return 0
    except (StoreError, HandoffError) as exc:
        print(f"cannot do that: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
