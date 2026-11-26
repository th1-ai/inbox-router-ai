"""Whole passes: the pack tests, the reaper, re-routes, the digest and the report."""

from __future__ import annotations

import json
import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from router_helpers import by_subject, demo_settings, routed

from core.config import ConfigError, load_settings
from core.llm import LLMPendingInteractive
from core.review import WriteBlocked
from tools import digest, engine, handoff, inbox_mail, report, router
from tools.handoff import AGENT_CODES

REPO = Path(__file__).resolve().parent.parent

# the expected folder for every fixture email: (agent code or "human" or "ignore")
EXPECTED = {
    "r01-rate-3-nights": "enquiry", "r02-weekend-rate": "enquiry", "r03-date-change-family": "changes",
    "r04-late-checkout": "changes", "r05-booking-cancellation": "ota", "r06-expedia-dispute": "ota",
    "r07-german-guest": "enquiry", "r08-quote-reply": "enquiry", "r09-thread-reply": "groups",
    "r10-out-of-office": "ignore", "r11-staff-complaint": "human",
    "s01-group-24-may": "groups", "s02-corporate-rate": "groups", "s03-laundry-invoice": "invoices",
    "s04-six-rooms": "groups", "s05-newsletter": "ignore",
    "e01-wedding-120": "events", "e02-meeting-rooms": "events",
    "i01-airport-transfer": "concierge", "i02-dinner-table-6": "concierge",
    "i03-vip-anniversary": "concierge", "i04-vague": "human", "i05-unsure-rate-or-change": "enquiry",
    "i06-job-application": "human", "i07-own-copy": "ignore", "i08-refund-request": "changes",
}


def where(root: Path) -> dict[str, str]:
    """fixture id -> the folder its handoff file landed in (queue/<code>, human or none)."""
    out = {}
    for folder in ("queue", "human"):
        for path in (root / folder).rglob("*.json"):
            data = json.loads(path.read_text())
            out[data["email"]["subject"]] = "human" if folder == "human" else path.parent.name
    return out


# --- pack test 1: route the fixture inbox, one file per expected folder ---------------------
def test_pack_the_fixture_inbox_lands_one_file_per_expected_folder(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    placed = where(root)
    subjects = {i.external_id: (i.payload or {}).get("subject") for i in store.list_items(kind="email", limit=100)}
    assert stats.processed == len(EXPECTED) == 26
    expected_files = {a for a in EXPECTED.values() if a != "ignore"}
    for agent in expected_files:
        folder = root / ("human" if agent == "human" else f"queue/{agent}")
        want = sum(1 for v in EXPECTED.values() if v == agent)
        assert len(list(folder.glob("*.json"))) == want, agent
    assert len(placed) == sum(1 for v in EXPECTED.values() if v != "ignore")
    assert not list((root / "queue" / "follow_up").glob("*.json"))             # v1: the router writes none
    assert placed["Rates for 3 nights in June"] == "enquiry"
    assert placed["Complaint about the front desk"] == "human"
    assert placed["Expedia guest disputes a charge for reservation 7720915532"] == "ota"
    assert (stats.routed, stats.human, stats.ignored) == (20, 3, 3)
    states = store.counts()
    assert states == {"dispatched": 20, "needs_human": 3, "skipped": 3}
    assert len(list((root / "claims").glob("*.json"))) == 23                    # one claim per routed email
    assert (root / "CONTRACT").read_text().strip() == "inbox-handoff/1"
    assert json.loads((root / "router.heartbeat.json").read_text())["mailboxes"] == [
        "reservations", "sales", "events", "info"]
    assert list((root / "attachments").glob("*/INV-2041.pdf"))        # the PDF was saved


def test_a_second_pass_changes_nothing(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    before = sorted(str(p.relative_to(root)) for p in root.rglob("*.json") if "agents" not in p.parts)
    again = engine.run_pass(settings, store, provider="mock")
    assert again.processed == 0 and again.routed == 0     # the cursor and the item rows both say: seen
    assert before == sorted(str(p.relative_to(root)) for p in root.rglob("*.json") if "agents" not in p.parts)
    assert store.counts() == {"dispatched": 20, "needs_human": 3, "skipped": 3}


def test_replies_in_a_quote_thread_mark_the_quote_replied(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    quote = json.loads((root / "quotes" / "Q-ENQ-20260602-0007.json").read_text())
    assert quote["status"] == "replied"
    item, files = by_subject(store, root, "Your quote for 12-15 June")
    data = json.loads(files[0].read_text())
    assert data["route"]["quote_id"] == "Q-ENQ-20260602-0007" and data["route"]["decided_by"] == "rule"


# --- pack test 2: a minimal fake agent claims, finishes and returns -------------------------
def test_pack_a_fake_agent_round_trip_and_the_reaper_reroutes(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    # the fake enquiry agent: finish everything except the file that says it is "not mine"
    finished = returned = 0
    for h in handoff.claim_next("enquiry", settings=settings):
        if "date_change" in h.route["secondary_intents"]:
            handoff.return_to_router(h, "this is a change request", settings=settings)
            returned += 1
        else:
            handoff.finish(h, {"outcome": "drafted", "by": "inbox-enquiry-ai", "item_id": 1,
                               "review_status": "pending_review", "summary": "fake draft"},
                           settings=settings)
            finished += 1
    assert (finished, returned) == (4, 1) and not list((root / "queue" / "enquiry").glob("*.json"))
    assert len(list((root / "returned").glob("*.json"))) == 1
    events = handoff.reap(settings)
    assert [(e["action"], e["agent"]) for e in events] == [("queued", "changes")]
    engine.apply_reap_events(store, events, settings)
    moved = json.loads(next((root / "queue" / "changes").glob("*_2.json")).read_text())
    assert moved["hop"] == 2 and moved["status"] == "queued" and moved["attempts"] == 0
    assert moved["route"]["tried_agents"] == ["enquiry"] and moved["route"]["agent"] == "changes"
    assert not list((root / "returned").glob("*.json"))
    assert len(list((root / "done" / "enquiry").rglob("*.json"))) == 4
    # the second agent also cannot do it: hop 2 is the limit, so a person gets it
    h2 = [h for h in handoff.claim_next("changes", settings=settings) if h.hop == 2][0]
    handoff.return_to_router(h2, "cannot do this either", settings=settings)
    events = handoff.reap(settings)
    assert [e["action"] for e in events] == ["human"] and "hop limit reached" in events[0]["reason"]
    assert (root / "human" / f"{h2.handoff_id}.json").exists()


def test_returned_files_respect_tried_agents_and_max_hops(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    h = handoff.claim_next("enquiry", limit=1, settings=settings)[0]
    h.route["secondary_intents"] = ["new_booking_request"]                      # also enquiry: already tried
    handoff.return_to_router(h, "no", settings=settings)
    (event,) = handoff.reap(settings)
    assert event["action"] == "human" and "no other agent to try" in event["reason"]
    # an agent that is not running is not chosen either
    h = handoff.claim_next("enquiry", limit=1, settings=settings)[0]
    h.route["secondary_intents"] = ["group_booking"]
    (root / "agents" / "groups.heartbeat.json").unlink()
    handoff.return_to_router(h, "no", settings=settings)
    (event,) = handoff.reap(settings)
    assert event["action"] == "human" and "inbox-groups-ai is not running" in event["reason"]


def test_reaper_claim_timeout_requeues_then_gives_up_after_three_attempts(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    now = handoff.utc()
    handoff.claim_next("ota", limit=1, settings=settings)
    assert handoff.reap(settings, now=now + timedelta(minutes=10)) == []        # still within 30 min
    for attempt in (1, 2):
        (event,) = handoff.reap(settings, now=now + timedelta(minutes=31 * attempt))
        assert (event["action"], event["attempts"]) == ("requeued", attempt)
        handoff.claim_next("ota", limit=1, settings=settings)
    (event,) = handoff.reap(settings, now=now + timedelta(minutes=95))
    assert event["action"] == "human" and event["reason"] == "agent failed 3 times"
    assert len(list((root / "human").glob("*.json"))) == 4                      # 3 from routing + this one
    engine.apply_reap_events(store, [event], settings)
    assert store.counts().get("needs_human") == 4


def test_reaper_ttl_expiry_and_retention(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    events = handoff.reap(settings, now=handoff.utc() + timedelta(hours=5))
    assert {e["action"] for e in events} == {"human"} and len(events) == 20
    assert all("no agent claimed it within 4 h" == e["reason"] for e in events)
    assert not list((root / "queue").rglob("*.json"))
    assert handoff.claim_next("invoices", settings=settings) == []              # expired: nothing left to claim


def test_retention_deletes_old_done_files_claims_and_attachments(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    h = handoff.claim_next("invoices", settings=settings)[0]
    handoff.finish(h, {"outcome": "drafted", "by": "inbox-invoices-ai", "item_id": 1,
                       "review_status": "pending_review", "summary": "ok"}, settings=settings)
    key = h.dedup_key
    assert (root / "attachments" / key).is_dir() and (root / "claims" / f"{key}.json").exists()
    assert not [e for e in handoff.reap(settings, now=handoff.utc() + timedelta(days=10))
                if e["action"] == "deleted"]                                 # 10 days: kept
    events = handoff.reap(settings, now=handoff.utc() + timedelta(days=31))
    assert any(e["action"] == "deleted" for e in events)
    assert not (root / "attachments" / key).exists() and not (root / "claims" / f"{key}.json").exists()
    assert not list((root / "done").rglob("*.json"))


# --- dry run, sample data, config, interactive ---------------------------------------------
def test_dry_run_prints_a_table_and_writes_no_item_file_or_cursor(tmp_path):
    settings = demo_settings(dry_run=True)
    store = engine.open_store(settings, path=tmp_path / "dry.db")
    stats = engine.run_pass(settings, store, provider="mock")
    assert stats.processed == 26 and len(stats.table) == 26
    assert store.list_items(limit=10) == [] and store.get_cursor("reservations") is None
    assert not handoff.handoff_dir(settings).exists()
    run = store.db.execute("SELECT stats_json FROM runs").fetchone()            # the one allowed row
    assert json.loads(run["stats_json"]).get("dry_run") is True


def test_real_pass_on_sample_mail_never_touches_the_shared_folder(tmp_path):
    settings = load_settings(provider="mock")                                   # not demo: mock mailbox
    assert handoff.handoff_dir(settings).name == "sample-handoff"
    store = engine.open_store(settings, path=tmp_path / "s.db")
    engine.run_pass(settings, store, provider="mock")
    assert (handoff.handoff_dir(settings) / "CONTRACT").exists()
    assert all(i.is_sample for i in store.list_items(kind="email", limit=100))
    assert not (Path(settings.root).parent / "inbox-handoff").exists()


def test_config_validation_refuses_a_send_with_one_readable_line(tmp_path, monkeypatch):
    settings = demo_settings()
    engine.validate_agent_config(settings)                                      # the shipped config is fine
    settings.agent["autonomy"] = {"reply": "send"}
    with pytest.raises(ConfigError, match="autonomy: send is refused"):
        engine.validate_agent_config(settings)
    settings.agent.pop("autonomy")
    settings.agent["agent_map"] = {"complaint": "front_desk"}
    with pytest.raises(ConfigError, match="agent_map"):
        engine.validate_agent_config(settings)


def test_interactive_pause_resumes_at_the_classifier_without_losing_the_item(tmp_path):
    settings = load_settings(provider="interactive")
    handoff.init_folder(settings)
    for code in AGENT_CODES:
        handoff.write_heartbeat(code, settings=settings)
    store = engine.open_store(settings, path=tmp_path / "i.db")
    with pytest.raises(LLMPendingInteractive) as pause:
        engine.run_pass(settings, store)
    assert pause.value.pending_id == "classify-r01-rate-3-nights"
    assert store.counts() == {"new": 1}                                         # parked, not skipped
    answer = (REPO / "fixtures/expected/classify/r01-rate-3-nights.json").read_text()
    pause.value.answer_path.write_text(answer)
    with pytest.raises(LLMPendingInteractive) as second:                         # next email pends
        engine.run_pass(settings, store)
    assert second.value.pending_id != pause.value.pending_id
    counts = store.counts()
    assert counts.get("dispatched") == 1 and counts.get("new") == 1


# --- the digest and the report -------------------------------------------------------------
def test_digest_is_unique_per_date_and_kind_and_shadow_blocks_the_send(tmp_path, capsys):
    settings, store, stats, root = routed(tmp_path)
    settings.agent["digest"] = {"send": True}                                   # asked to send, mode is shadow
    status, text = digest.run_digest(settings, store, "morning")
    assert status == "saved" and "Needs a person (3)" in text
    assert "digest not emailed: blocked: send_digest" in capsys.readouterr().err
    saved = list((Path(settings.root) / "data" / "exports").glob("digest-*.md"))
    assert len(saved) == 1 and not (Path(settings.root) / "data/exports/sent_email.jsonl").exists()
    assert digest.run_digest(settings, store, "morning")[0] == "exists"
    assert digest.run_digest(settings, store, "afternoon")[0] == "saved"
    assert store.db.execute("SELECT COUNT(*) FROM digests").fetchone()[0] == 2
    with pytest.raises(WriteBlocked):
        inbox_mail.send_digest(settings, "manager@example.com", "x", "y")


def test_digest_send_in_live_mode_goes_through_the_guard(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    settings.mode = "live"
    settings.agent["digest"] = {"send": True}
    status, _ = digest.run_digest(settings, store, "morning")
    assert status == "sent"
    outbox = (Path(settings.root) / "data/exports/sent_email.jsonl").read_text().splitlines()
    assert json.loads(outbox[0])["internal"] is True and json.loads(outbox[0])["to"] == ["manager@example.com"]


def test_digest_stops_listing_an_email_once_a_person_marks_it_handled(tmp_path):
    from core.review import approve
    settings, store, stats, root = routed(tmp_path)
    item, _ = by_subject(store, root, "Complaint about the front desk")
    assert "Complaint about the front desk" in "\n".join(digest.collect(settings, store)["needs_person"])
    approve(store, item.id, note="called the guest")
    assert "Complaint about the front desk" not in "\n".join(digest.collect(settings, store)["needs_person"])


def test_digest_lists_agents_that_are_not_running(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    (root / "agents" / "ota.heartbeat.json").unlink()
    assert digest.collect(settings, store)["not_running"] == ["inbox-ota-ai"]


def test_report_counts_percent_handled_only_after_the_agent_finished(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    data = report.collect(settings, store)
    assert (data["emails_in"], data["ignored"], data["eligible"], data["handled"]) == (26, 3, 23, 0)
    assert data["handled_pct"] == 0.0 and data["escalations"] == 3
    for h in handoff.claim_next("ota", settings=settings):                      # 2 emails, no person needed
        handoff.finish(h, {"outcome": "drafted", "by": "inbox-ota-ai", "item_id": 1,
                           "review_status": "pending_review", "summary": "x"}, settings=settings)
    for h in handoff.claim_next("events", settings=settings):                   # 2 emails, agent says: a person
        handoff.finish(h, {"outcome": "needs_human", "by": "inbox-events-ai", "item_id": 1,
                           "review_status": "needs_human", "summary": "x"}, settings=settings)
    data = report.collect(settings, store)
    assert (data["handled"], data["eligible"], data["handled_pct"]) == (2, 23, 8.7)
    assert data["escalations"] == 5 and data["enquiries_answered"] == 0
    assert data["per_mailbox"] == {"reservations": 11, "sales": 5, "events": 2, "info": 8}
    assert "computed from the shipped sample fixtures" in report.render(data, settings).lower()
    assert "%" in report.render(data, settings) and "ROI" not in report.render(data, settings)


def test_one_email_sent_to_two_hotel_mailboxes_is_routed_once(tmp_path):
    settings, store, stats, root = routed(tmp_path)
    mailboxes = inbox_mail.mailboxes(settings)
    sales = next(m for m in mailboxes if m["name"] == "sales")
    info = next(m for m in mailboxes if m["name"] == "info")
    msg = next(m for m in inbox_mail.fetch_mailbox(settings, sales) if m.id == "s04-six-rooms")
    ctx = router.build_context(settings, inbox_mail.own_addresses(settings))
    again = engine.Stats()
    engine.process_message(settings, store, ctx, info, msg, again, provider="mock")   # same Message-ID
    assert (again.processed, again.skipped) == (0, 1)
    assert len(list((root / "queue" / "groups").glob("*.json"))) == 4                 # not 5
    copy = store.get_by_external("email", handoff.dedup_key(msg, info["address"]))
    assert copy.review_status == "skipped"
