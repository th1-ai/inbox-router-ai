#!/usr/bin/env python3
"""tools/doctor.py - is the Switchboard configured and reachable right now?

    make doctor
    python3 tools/doctor.py

Runs the generic core checks (python, dependencies, config, .env, hotel identity, mode,
llm provider, adapters, store, knowledge) plus the router's own: the mailbox list, one
login test per mailbox through the same adapter the run loop uses, the shared handoff
folder, the agent heartbeats, the prompts and the supplier and VIP lists. Exits 0 when
nothing failed, 1 when a FAIL line needs fixing. Never a traceback.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, Settings, load_settings, repo_root  # noqa: E402
from core.doctor import FAIL, PASS, WARN, Check, print_table, run_checks  # noqa: E402
from tools import engine, handoff, inbox_mail  # noqa: E402
from tools.handoff import AGENT_CODES, AGENT_SLUGS, HandoffError  # noqa: E402


def check_config_rules(settings: Settings) -> Check:
    try:
        engine.validate_agent_config(settings)
    except ConfigError as exc:
        return Check("agent config", FAIL, str(exc).splitlines()[0],
                     "Fix config/agent.yaml (compare with config/agent.example.yaml).")
    return Check("agent config", PASS, "mailboxes, handoff block and agent map are valid")


def check_mailboxes(settings: Settings) -> list[Check]:
    try:
        boxes = inbox_mail.mailboxes(settings)
    except ConfigError as exc:
        return [Check("mailboxes", FAIL, str(exc), "Edit mailboxes: in config/agent.yaml.")]
    out = []
    for mb in boxes:
        health = inbox_mail.ping_mailbox(settings, mb)
        prefix = f" (env prefix {mb['env_prefix']})" if mb["env_prefix"] else ""
        out.append(Check(f"mailbox {mb['name']}", PASS if health.ok else FAIL,
                         f"{mb['address']}{prefix}: {health.detail}",
                         f"Set {mb['env_prefix']}EMAIL_ADDRESS, {mb['env_prefix']}EMAIL_PASSWORD and "
                         f"{mb['env_prefix']}IMAP_HOST in .env (an app password, not the login password). "
                         "See docs/integrations.md#email."))
    return out


def check_handoff_folder(settings: Settings) -> Check:
    root = handoff.handoff_dir(settings)
    try:
        found = handoff.folder_contract(root)
    except OSError as exc:
        return Check("handoff folder", FAIL, f"cannot read {root}: {exc}", "Check the folder permissions.")
    if found == handoff.CONTRACT:
        seen = handoff.router_seen_minutes(settings)
        note = "router has not run yet" if seen is None else f"router heartbeat {seen:.0f} min ago"
        return Check("handoff folder", PASS, f"{root} ({handoff.CONTRACT}, {note})")
    if found:
        return Check("handoff folder", FAIL, f"{root} speaks '{found}'",
                     "Update all Inbox Engine repos to the same contract version.")
    return Check("handoff folder", WARN, f"{root} does not exist yet",
                 "Run `make handoff-init`, or just run the router: it creates the folder.")


def check_agents(settings: Settings) -> Check:
    stale = [AGENT_SLUGS[c] for c in AGENT_CODES
             if c != "follow_up" and not handoff.agent_fresh(c, settings)]
    if not stale:
        return Check("agents", PASS, "all 7 routed agents have a fresh heartbeat")
    return Check("agents", WARN, f"{len(stale)} not running: {', '.join(stale)}",
                 "Mail for an agent that is not running goes to a person instead. Start the "
                 "agent, or ignore this while you set the pack up one repo at a time.")


def check_prompts(_: Settings) -> Check:
    missing = [p for p in ("prompts/classify.md", "prompts/schemas/classify.json")
               if not (repo_root() / p).is_file()]
    if missing:
        return Check("prompts", FAIL, f"missing {', '.join(missing)}", "Restore them from git.")
    return Check("prompts", PASS, "classify.md + schema present")


def check_lists(settings: Settings) -> Check:
    base = repo_root() / "knowledge"
    names = [n for n in ("suppliers", "vip") if (base / f"{n}.csv").is_file()]
    if len(names) == 2:
        return Check("supplier + VIP lists", PASS, "knowledge/suppliers.csv and knowledge/vip.csv")
    return Check("supplier + VIP lists", WARN, "using the example lists",
                 "Copy knowledge/suppliers.example.csv to knowledge/suppliers.csv and "
                 "knowledge/vip.example.csv to knowledge/vip.csv, then fill them in.")


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        checks = run_checks(None) + [Check("config", FAIL, str(exc),
                                           "Fix config/hotel.yaml or config/agent.yaml.")]
        return print_table(checks, title="Inbox Router - doctor")
    checks = run_checks(settings, extra=[check_config_rules, check_mailboxes, check_handoff_folder,
                                         check_agents, check_prompts, check_lists])
    return print_table(checks, title="Inbox Router - doctor")


if __name__ == "__main__":
    raise SystemExit(main())
