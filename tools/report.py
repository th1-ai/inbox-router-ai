#!/usr/bin/env python3
"""tools/report.py - how much of the inbox was handled before a person was needed.

    python3 tools/report.py                # the last 7 days
    python3 tools/report.py --days 30
    python3 tools/report.py --json         # the same numbers as JSON
    python3 tools/report.py --csv          # one row per email, to the screen
    python3 tools/report.py --export        # the same rows to data/exports/routes-<date>.csv
                                            # through the sheets adapter (blocked in shadow)

The four tiles are: emails in, enquiries answered, drafts to approve, escalations.
"% handled before a person was needed" counts an email as handled only when the
agent it went to has written its result and that result is not `needs_human` or
`failed`. An email still waiting in a queue is not counted as handled yet.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters import get_sheets, sample_data_warning  # noqa: E402
from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, Settings, load_settings  # noqa: E402
from core.review import WriteBlocked  # noqa: E402
from core.store import Store, StoreError  # noqa: E402
from tools import engine, handoff  # noqa: E402

OPEN = ("", "pending_review", "needs_human", "new")


def _latest_done(settings: Settings) -> dict[str, handoff.Handoff]:
    latest: dict[str, handoff.Handoff] = {}
    for h in handoff.list_files("done", settings):
        prior = latest.get(h.dedup_key)
        if prior is None or h.hop >= prior.hop:
            latest[h.dedup_key] = h
    return latest


def collect(settings: Settings, store: Store, days: int = 7) -> dict:
    """All the numbers of the report, computed from the store and the done files."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    items = [i for i in store.list_items(kind="email", limit=1_000_000) if i.created_at >= since]
    done = _latest_done(settings)
    per_mailbox: dict[str, int] = {}
    per_agent: dict[str, int] = {}
    rows, handled, eligible, escalations, minutes = [], 0, 0, 0, []
    ignored = 0
    for item in items:
        p = item.payload or {}
        box = (p.get("mailbox") or {}).get("name", "?")
        per_mailbox[box] = per_mailbox.get(box, 0) + 1
        route = p.get("route") or {}
        agent = route.get("agent") or ("ignore" if item.review_status == "skipped" else "?")
        per_agent[agent] = per_agent.get(agent, 0) + 1
        d = done.get(item.external_id)
        result = (d.data.get("result") if d else None) or {}
        if agent == "ignore":
            ignored += 1
        else:
            eligible += 1
            if agent == "human":
                escalations += 1
            elif result.get("outcome") == "needs_human":
                escalations += 1
            if (agent not in ("human", "ignore") and not route.get("needs_person")
                    and result.get("outcome") in ("drafted", "sent", "skipped")):
                handled += 1
        if d and result.get("at") and d.email.get("received_at"):
            a, b = handoff.parse_iso(result["at"]), handoff.parse_iso(d.email["received_at"])
            if a and b and a >= b:
                minutes.append((a - b).total_seconds() / 60.0)
        rows.append([item.external_id, box, p.get("from_email", ""), p.get("subject", ""), agent,
                     route.get("intent", ""), route.get("confidence", ""),
                     "yes" if route.get("needs_person") else "no", result.get("outcome", "")])
    enquiries = sum(1 for d in done.values() if d.agent == "enquiry"
                    and (d.data.get("result") or {}).get("outcome") in ("drafted", "sent"))
    drafts = sum(1 for d in done.values()
                 if (d.data.get("result") or {}).get("outcome") == "drafted"
                 and (d.data.get("result") or {}).get("review_status") in OPEN)
    return {
        "days": days, "emails_in": len(items), "ignored": ignored, "enquiries_answered": enquiries,
        "drafts_to_approve": drafts, "escalations": escalations,
        "handled": handled, "eligible": eligible,
        "handled_pct": round(100.0 * handled / eligible, 1) if eligible else None,
        "per_mailbox": per_mailbox, "per_agent": per_agent,
        "median_minutes": round(statistics.median(minutes), 1) if minutes else None,
        "minutes_n": len(minutes), "rows": rows,
        "sample": sample_data_warning(settings) is not None or settings.demo,
        "usage": store.usage_totals(since),
    }


def render(data: dict, settings: Settings) -> str:
    out = [f"Inbox Router report - last {data['days']} days"]
    if data["sample"]:
        out.append("Computed from the shipped sample fixtures, not your property.")
    out += ["",
            f"  Emails in             {data['emails_in']}",
            f"  Enquiries answered    {data['enquiries_answered']}   (enquiry agent: drafted or sent)",
            f"  Drafts to approve     {data['drafts_to_approve']}",
            f"  Escalations           {data['escalations']}   (sent to a person)", ""]
    if data["handled_pct"] is None:
        out.append("Handled before a person was needed: not enough data yet")
    else:
        out.append(f"Handled before a person was needed: {data['handled_pct']}% "
                   f"({data['handled']} of {data['eligible']} emails that were not ignored)")
    total = max(data["emails_in"], 1)
    out.append("By mailbox: " + ", ".join(f"{k} {v} ({round(100 * v / total)}%)"
                                          for k, v in sorted(data["per_mailbox"].items())))
    out.append("By destination: " + ", ".join(f"{k} {v}" for k, v in sorted(data["per_agent"].items())))
    if data["median_minutes"] is not None:
        out.append(f"Median minutes from arrival to the agent's result: {data['median_minutes']} "
                   f"(over {data['minutes_n']} emails)")
    use = data.get("usage") or {}
    out.append(f"Model calls: {use.get('calls', 0)} "
               f"({use.get('input_tokens', 0)} tokens in, {use.get('output_tokens', 0)} out)")
    out.append("")
    return "\n".join(out)


HEADER = ["dedup_key", "mailbox", "from", "subject", "goes_to", "intent", "confidence",
          "needs_person", "agent_outcome"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=7)
    out = parser.add_mutually_exclusive_group()
    out.add_argument("--json", action="store_true")
    out.add_argument("--csv", action="store_true")
    out.add_argument("--export", action="store_true")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        store = engine.open_store(settings)
    except (ConfigError, StoreError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        data = collect(settings, store, args.days)
        if args.json:
            print(json.dumps({k: v for k, v in data.items() if k != "rows"}, indent=2))
        elif args.csv:
            buf = io.StringIO()
            csv.writer(buf).writerows([HEADER] + data["rows"])
            print(buf.getvalue(), end="")
        elif args.export:
            name = f"routes-{datetime.now().date().isoformat()}"
            try:
                result = get_sheets(settings).write(name, [HEADER] + data["rows"])
                print(f"wrote {result['rows']} rows to {result['path']}")
            except WriteBlocked as exc:
                print(f"export blocked: {str(exc).splitlines()[0]}\n"
                      "Use `python3 tools/report.py --csv` to print the rows instead.", file=sys.stderr)
                return 1
        else:
            print(render(data, settings))
        return 0
    except (AdapterError, StoreError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
