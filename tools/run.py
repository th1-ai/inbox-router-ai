#!/usr/bin/env python3
"""tools/run.py - the Switchboard's main loop: reap, fetch, sort, hand off.

    python3 tools/run.py --once                 # one pass over every mailbox
    python3 tools/run.py --watch                # keep going every router.poll_seconds
    python3 tools/run.py --once --dry-run       # print the routing table, write nothing
    python3 tools/run.py --once --limit 20      # at most 20 emails per mailbox
    python3 tools/run.py --reap-only            # only the housekeeping (timeouts, TTL, re-routes)
    python3 tools/run.py --once --provider mock

The router never replies, never marks mail as read, never moves or deletes it.
It reads, decides and writes small files into the shared handoff folder.

Exit codes: 0 ok, 3 waiting on an `interactive` answer (the message says where),
1 a real error (one readable line, with a fix hint).
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.llm import LLMError, LLMPendingInteractive  # noqa: E402
from core.review import WriteBlocked  # noqa: E402
from core.store import StoreError  # noqa: E402
from tools import engine  # noqa: E402
from tools.handoff import HandoffError  # noqa: E402


def print_table(stats: engine.Stats) -> None:
    """The routing table of a dry run: where every email would go, and why."""
    if not stats.table:
        print("no new email to route")
        return
    print(f"{'mailbox':<13}{'goes to':<11}{'subject':<46}why")
    for mailbox, subject, route in stats.table:
        why = "; ".join(route.reasons) or (f"rule {route.rule}" if route.decided_by == "rule"
                                           else f"{route.intent} {route.confidence:.2f}")
        mark = "*" if route.needs_person and route.agent != "human" else " "
        print(f"{mailbox:<13}{route.agent + mark:<11}{subject[:44]:<46}{why[:60]}")
    print("(* = an agent drafts, a person decides)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="run a single pass (default)")
    group.add_argument("--watch", action="store_true", help="keep running on router.poll_seconds")
    group.add_argument("--reap-only", action="store_true",
                       help="only the housekeeping: claim timeouts, TTL, re-routes, retention")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the routing table; write no item, no file, no cursor")
    parser.add_argument("--limit", type=int, default=None, help="max emails per mailbox")
    parser.add_argument("--provider", default=None, help="override llm.provider for this run")
    parser.add_argument("--poll-seconds", type=int, default=None)
    parser.add_argument("--job", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    try:
        settings = load_settings(provider=args.provider, dry_run=args.dry_run)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1

    try:
        store = engine.open_store(settings)
    except (StoreError, OSError) as exc:
        print(f"error: cannot open the database: {exc}", file=sys.stderr)
        return 1
    try:
        if args.reap_only:
            stats = engine.Stats()
            engine.reap_only(settings, store, stats)
            print(f"reaper: {stats.reaped} change(s) in the handoff folder"
                  + (" (dry run, nothing written)" if args.dry_run else ""))
            return 0
        if args.watch:
            poll = args.poll_seconds or int(settings.agent_get("router.poll_seconds", 120))
            while True:
                stats = engine.run_pass(settings, store, limit=args.limit, provider=args.provider)
                print(engine.summary(stats, settings.mode))
                time.sleep(poll)
        stats = engine.run_pass(settings, store, limit=args.limit, provider=args.provider)
        if args.dry_run:
            print_table(stats)
        for name, error in stats.mailbox_errors:
            print(f"mailbox {name}: {error}", file=sys.stderr)
        print(engine.summary(stats, settings.mode) + (" [dry run]" if args.dry_run else ""))
        if stats.mailbox_errors:
            print("Run `make doctor` to see what is missing and how to fix it.", file=sys.stderr)
            return 1
        return 0
    except LLMPendingInteractive as exc:
        print(str(exc))
        return 3
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    except (AdapterError, HandoffError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        print("Run `make doctor` to see what is missing and how to fix it.", file=sys.stderr)
        return 1
    except LLMError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (StoreError, WriteBlocked) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
