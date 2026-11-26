"""The inbox-handoff/1 contract (tools/handoff.py): keys, files, claims, the reaper."""

from __future__ import annotations

import json
import os
from datetime import timedelta

import pytest
from router_helpers import by_subject, demo_settings, load_msg, routed

from core.adapters.base import EmailMessage
from tools import handoff
from tools.handoff import CONTRACT


def test_dedup_key_is_stable_and_follows_the_spec():
    msg = load_msg("reservations", "r01-rate-3-nights")
    key = handoff.dedup_key(msg, "Reservations@Example.com")
    assert key == handoff.dedup_key(msg, "reservations@example.com")      # case-insensitive
    assert len(key) == 16 and key == key.lower()
    assert key != handoff.dedup_key(msg, "sales@example.com")             # per mailbox
    assert handoff.dedup_key(msg, "reservations@example.com") == key      # same on every run
    # with no Message-ID header, from + subject + received_at + body[:500] decide
    bare = EmailMessage(from_email="A@Example.com", subject="Hi", received_at="2026-06-02T08:00:00Z",
                        body_text="x" * 900)
    other = EmailMessage(from_email="a@example.com", subject="Hi", received_at="2026-06-02T08:00:00Z",
                         body_text="x" * 500 + "y" * 400)
    assert handoff.dedup_key(bare, "m@example.com") == handoff.dedup_key(other, "m@example.com")
    assert handoff.handoff_id(key, 2) == f"ho_{key}_2"
    assert handoff.thread_key("<A1B2@mail.example.com>") == handoff.thread_key("a1b2@mail.example.com")


def test_every_handoff_file_has_the_shape_of_the_contract(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    item, files = by_subject(store, root, "Rates for 3 nights in June")
    data = json.loads(files[0].read_text())
    assert data["contract"] == CONTRACT and data["status"] == "queued" and data["hop"] == 1
    assert data["handoff_id"] == f"ho_{data['dedup_key']}_1" and data["attempts"] == 0
    assert set(data["email"]) >= {"message_id_header", "thread_id", "in_reply_to", "references",
                                  "from_email", "from_name", "to", "cc", "subject", "received_at",
                                  "language", "body_text", "auto_submitted", "attachments"}
    assert set(data["route"]) >= {"agent", "intent", "confidence", "needs_person", "reasons",
                                  "decided_by", "rule", "secondary_intents", "facts",
                                  "reservation_ref", "quote_id", "tried_agents"}
    assert data["result"] is None and data["history"][0]["by"] == "inbox-router-ai"
    assert data["expires_at"] > data["created_at"] and data["created_at"].endswith("Z")
    assert data["email"]["received_at"] == "2026-06-02T08:11:40Z"
    assert (root / "queue" / "enquiry" / f"{data['handoff_id']}.json") == files[0]


def test_claims_are_exclusive_and_an_owner_may_ask_again(tmp_path):
    settings = demo_settings()
    handoff.init_folder(settings)
    assert handoff.claim_email("abcd" * 4, "inbox-router-ai", "ho_x_1", settings=settings)
    assert not handoff.claim_email("abcd" * 4, "inbox-enquiry-ai", "ho_x_1", settings=settings)
    assert handoff.claim_email("abcd" * 4, "inbox-router-ai", "ho_x_1", settings=settings)
    claim = json.loads((handoff.handoff_dir(settings) / "claims" / ("abcd" * 4 + ".json")).read_text())
    assert claim["owner"] == "inbox-router-ai" and set(claim) == {"dedup_key", "owner", "handoff_id", "at"}


def test_queue_files_are_claimed_by_rename_so_only_one_process_wins(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    first = handoff.claim_next("concierge", settings=settings)
    assert len(first) == 3 and all(h.status == "claimed" for h in first)
    assert all(p.parent == root / "claimed" / "concierge" for p in (h.path for h in first))
    assert handoff.claim_next("concierge", settings=settings) == []          # nothing left to take
    assert not list((root / "queue" / "concierge").glob("*.json"))


def test_a_foreign_contract_is_left_alone(tmp_path, capsys):
    settings = demo_settings()
    root = handoff.init_folder(settings)
    path = root / "queue" / "ota" / "ho_zz_1.json"
    path.write_text(json.dumps({"contract": "inbox-handoff/2", "handoff_id": "ho_zz_1"}))
    assert handoff.claim_next("ota", settings=settings) == []
    assert path.exists()                                                      # untouched, not claimed


def test_writes_are_atomic_and_readers_ignore_tmp(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    assert not list((root / "tmp").iterdir())                                 # nothing left staged
    (root / "tmp" / "half.json.1.tmp").write_text("{not json")
    (root / "queue" / "ota" / "notes.txt").write_text("ignored")
    assert handoff.claim_next("ota", settings=settings)                       # still works


def test_finish_writes_the_done_file_and_rewrites_it_on_later_decisions(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    h = handoff.claim_next("events", limit=1, settings=settings)[0]
    path = handoff.finish(h, {"outcome": "drafted", "by": "inbox-events-ai", "item_id": 7,
                              "review_status": "pending_review", "summary": "Quoted the garden"},
                          settings=settings)
    assert path.parent.parent.name == "events" and path.parent.name == handoff.local_date(settings)
    assert not (root / "claimed" / "events" / f"{h.handoff_id}.json").exists()
    again = handoff.finish(h, {"outcome": "sent", "by": "inbox-events-ai", "item_id": 7,
                               "review_status": "sent", "summary": "Sent"}, settings=settings)
    assert again == path
    data = json.loads(path.read_text())
    assert data["status"] == "done" and data["result"]["outcome"] == "sent"
    assert [e["status"] for e in data["history"]][-2:] == ["done", "done"]


def test_threads_and_quotes_round_trip(tmp_path):
    settings = demo_settings()
    handoff.init_folder(settings)
    assert handoff.register_thread("<s9@mail.example.com>", "events", 3, "Q-EVT-20260602-0001",
                                   settings=settings)
    found = handoff.find_thread(["<nope@x>", "<s9@mail.example.com>"], settings)
    assert found["agent"] == "events" and found["quote_id"] == "Q-EVT-20260602-0001"
    handoff.write_quote({"quote_id": "Q-EVT-20260602-0001", "agent": "events",
                         "guest_email": "g@example.com", "sent_at": "2026-06-02T09:00:00Z"},
                        settings=settings)
    assert [q["quote_id"] for q in handoff.read_quotes("open", settings=settings)] == ["Q-EVT-20260602-0001"]
    updated = handoff.update_quote("Q-EVT-20260602-0001", status="declined", settings=settings)
    assert updated["status"] == "declined" and handoff.read_quotes("open", settings=settings) == []
    with pytest.raises(handoff.HandoffError):
        handoff.write_quote({"quote_id": "bad"}, settings=settings)


def test_quote_ids_use_the_counter_and_a_dry_run_never_moves_it(tmp_path):
    from core.store import Store
    store = Store(demo_settings(), path=tmp_path / "q.db")
    peek = handoff.make_quote_id("ENQ", store, dry_run=True)
    assert peek.endswith("-0001")
    assert handoff.make_quote_id("ENQ", store, dry_run=True) == peek          # still 0001
    assert handoff.make_quote_id("GRP", store).endswith("-0001")
    assert handoff.make_quote_id("EVT", store).endswith("-0002")              # one shared counter


def test_dry_run_writes_nothing_to_the_folder(tmp_path):
    settings = demo_settings(dry_run=True)
    root = handoff.handoff_dir(settings)
    assert handoff.claim_email("f" * 16, "inbox-router-ai", "ho_f_1", settings=settings)
    handoff.write_heartbeat("ota", settings=settings)
    handoff.write_router_heartbeat("p1", ["info"], settings=settings)
    assert handoff.init_folder(settings) == root
    assert not root.exists()
