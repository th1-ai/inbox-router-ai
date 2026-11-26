"""Shared helpers for the router tests. Every test runs inside the conftest sandbox."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import load_settings  # noqa: E402
from core.store import Store  # noqa: E402
from tools import demo, engine, handoff, inbox_mail, router  # noqa: E402


def demo_settings(**kwargs):
    """Shipped example config, mock everything, shadow mode, handoff in data/demo-handoff."""
    return load_settings(demo=True, **kwargs)


def routed(tmp_path, *, seed=True):
    """Route the whole fixture inbox once. Returns `(settings, store, stats, root)`."""
    settings = demo_settings()
    root = demo.seed_folder(settings) if seed else handoff.handoff_dir(settings)
    store = engine.open_store(settings, path=tmp_path / "router.db")
    stats = engine.run_pass(settings, store, provider="mock")
    return settings, store, stats, root


def by_subject(store: Store, root: Path, fragment: str):
    """The (item, handoff file) of the one email whose subject contains `fragment`."""
    for item in store.list_items(kind="email", limit=1000):
        if fragment.lower() in str((item.payload or {}).get("subject", "")).lower():
            files = list(root.rglob(f"*{item.external_id}*.json"))
            files = [f for f in files if "claims" not in f.parts and "attachments" not in f.parts]
            return item, files
    raise AssertionError(f"no email with '{fragment}' in the subject")


def context(settings, *, fresh=True, own=None, seed=True):
    if seed:
        demo.seed_folder(settings)          # quotes and threads the rules look up
    ctx = router.build_context(settings, own or inbox_mail.own_addresses(settings))
    ctx.agent_fresh = (lambda code: fresh) if isinstance(fresh, bool) else fresh
    return ctx


def load_msg(mailbox: str, fixture_id: str):
    settings = demo_settings()
    box = next(m for m in inbox_mail.mailboxes(settings) if m["name"] == mailbox)
    msgs = inbox_mail.fetch_mailbox(settings, box)
    return next(m for m in msgs if m.id == fixture_id)
