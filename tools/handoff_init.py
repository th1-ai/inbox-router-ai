#!/usr/bin/env python3
"""tools/handoff_init.py - create the shared handoff folder and its CONTRACT file.

    python3 tools/handoff_init.py            # create handoff.dir (default ../inbox-handoff)
    python3 tools/handoff_init.py --status   # counts per folder per agent, heartbeats

Safe to run again: existing files are never touched. The folder is created next to this
repo, so the other eight Inbox Engine repos (cloned beside it) find it with their default
`handoff.dir: ../inbox-handoff`. See workflows/30-handoff-folder.md.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, load_settings  # noqa: E402
from tools import handoff  # noqa: E402
from tools.handoff import AGENT_CODES, AGENT_SLUGS, HandoffError  # noqa: E402


def print_status(settings) -> int:
    root = handoff.handoff_dir(settings)
    if handoff.folder_contract(root) != handoff.CONTRACT:
        print(f"handoff folder {root} not found or not initialised. "
              "Run `make handoff-init` first.", file=sys.stderr)
        return 1
    print(f"handoff folder: {root}  (contract {handoff.CONTRACT})")
    seen = handoff.router_seen_minutes(settings)
    print("router heartbeat: " + ("none yet" if seen is None else f"{seen:.0f} min ago"))
    print("\nFiles per folder (agent: count)")
    for folder, per in handoff.status_counts(settings).items():
        print(f"  {folder:<9}" + (", ".join(f"{k} {v}" for k, v in sorted(per.items())) or "-"))
    print("\nAgent heartbeats")
    for code in AGENT_CODES:
        age = handoff.agent_age_minutes(code, settings)
        state = ("never seen" if age is None else
                 f"{age:.0f} min ago" + ("" if handoff.agent_fresh(code, settings) else "  (stale)"))
        print(f"  {AGENT_SLUGS[code]:<22}{state}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--status", action="store_true", help="show counts and heartbeats")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        if args.status:
            return print_status(settings)
        root = handoff.init_folder(settings)
    except (ConfigError, HandoffError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"handoff folder ready: {root}")
    print(f"contract: {handoff.folder_contract(root)}")
    if settings.systems.email.adapter == "mock" and not handoff.forced_dir(settings):
        print("note: the mailbox is still `mock` (sample data), so this is the sample folder. "
              f"With systems.email.adapter: imap the folder is {handoff.cfg(settings, 'dir')}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
