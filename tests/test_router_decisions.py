"""The Switchboard's decisions (tools/router.py): taxonomy, rule order, confidence bands,
size re-route, heartbeats. No folder needed: a Context with stub lookups is enough."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from router_helpers import context, demo_settings, load_msg

from tools import router
from tools.handoff import AGENT_CODES, INTENT_AGENT

REPO = Path(__file__).resolve().parent.parent
INTENTS = json.loads((REPO / "prompts/schemas/classify.json").read_text())["properties"]["intent"]["enum"]


def never_called():
    raise AssertionError("the classifier must not run when a rule matched")


def answer(intent, confidence=0.93, **extra):
    return {"intent": intent, "confidence": confidence, "needs_person": False, "reasons": [],
            "language": "en", **extra}


def test_every_intent_maps_to_exactly_one_destination():
    assert set(INTENTS) == set(INTENT_AGENT)
    assert set(INTENT_AGENT.values()) <= set(AGENT_CODES) | {"human", "ignore"}
    # the spec's table, spot-checked
    assert INTENT_AGENT["corporate_rate"] == "groups"
    assert INTENT_AGENT["provider_reply"] == "concierge"
    assert INTENT_AGENT["payment_reminder"] == "invoices"
    assert INTENT_AGENT["complaint"] == "human"
    assert INTENT_AGENT["spam"] == "ignore"


def test_ota_sender_beats_the_person_only_rules():
    ctx = context(demo_settings())
    msg = load_msg("reservations", "r06-expedia-dispute")
    assert router.human_only_hits(msg.subject + msg.body_text + " chargeback", ctx)  # it would trigger
    route = router.decide(msg, ctx, never_called)
    assert (route.agent, route.rule, route.decided_by) == ("ota", "ota_sender", "rule")


def test_thread_match_beats_the_classifier():
    msg = load_msg("reservations", "r09-thread-reply")
    route = router.decide(msg, context(demo_settings()), never_called)
    assert (route.agent, route.intent, route.rule) == ("groups", "thread_reply", "thread_match")


def test_quote_token_routes_to_the_quote_agent_and_flags_the_quote():
    msg = load_msg("reservations", "r08-quote-reply")
    route = router.decide(msg, context(demo_settings()), never_called)
    assert (route.agent, route.intent, route.rule) == ("enquiry", "quote_reply", "quote_token")
    assert route.quote_replied == "Q-ENQ-20260602-0007"


def test_supplier_bill_rule_by_sender_and_by_pdf_plus_words():
    ctx = context(demo_settings())
    route = router.decide(load_msg("sales", "s03-laundry-invoice"), ctx, never_called)
    assert (route.agent, route.intent) == ("invoices", "supplier_invoice")
    msg = load_msg("sales", "s03-laundry-invoice")
    msg.from_email = "someone@unknown.example.com"            # not a known supplier any more
    msg.subject = "Statement for May"
    route = router.decide(msg, ctx, never_called)               # PDF + the word "statement"
    assert (route.agent, route.intent) == ("invoices", "supplier_statement")


def test_person_only_trigger_goes_to_a_person_without_asking_the_model():
    route = router.decide(load_msg("reservations", "r11-staff-complaint"),
                          context(demo_settings()), never_called)
    assert route.agent == "human" and route.needs_person
    assert "complaint about a member of staff" in route.reasons


def test_a_classifier_answer_never_overrides_a_person_only_trigger():
    ctx = context(demo_settings())
    msg = load_msg("reservations", "r01-rate-3-nights")
    msg.body_text += "\nIf this goes wrong I will speak to my lawyer."
    route = router.decide(msg, ctx, lambda: answer("rate_availability", 0.99))
    assert route.agent == "human"
    assert "legal threat or lawyer mentioned" in route.reasons


@pytest.mark.parametrize("confidence,agent,needs_person", [
    (0.95, "enquiry", False), (0.80, "enquiry", False),      # 0.80 is "sure enough"
    (0.79, "enquiry", True), (0.60, "enquiry", True),        # 0.60 to 0.80: agent, but a person decides
    (0.59, "human", True), (0.10, "human", True),            # below 0.60: a person, no agent
])
def test_confidence_bands(confidence, agent, needs_person):
    msg = load_msg("reservations", "r01-rate-3-nights")
    route = router.decide(msg, context(demo_settings()), lambda: answer("rate_availability", confidence))
    assert (route.agent, route.needs_person) == (agent, needs_person)


@pytest.mark.parametrize("facts,agent", [
    ({"rooms": 4}, "enquiry"), ({"rooms": 5}, "groups"),
    ({"guests": 9}, "enquiry"), ({"guests": 10}, "groups"),
])
def test_size_reroute_to_groups_at_5_rooms_or_10_guests(facts, agent):
    msg = load_msg("reservations", "r01-rate-3-nights")
    route = router.decide(msg, context(demo_settings()),
                          lambda: answer("rate_availability", facts=facts))
    assert route.agent == agent
    if agent == "groups":
        assert any("group desk" in r for r in route.reasons)


@pytest.mark.parametrize("facts,agent,counterpart", [
    ({"rooms": 2}, "enquiry", "group_booking"), ({"rooms": 6}, "groups", "rate_availability"),
])
def test_size_routes_name_the_other_desk_so_a_size_return_can_be_rerouted(facts, agent, counterpart):
    msg = load_msg("reservations", "r01-rate-3-nights")
    route = router.decide(msg, context(demo_settings()),
                          lambda: answer("rate_availability", facts=facts))
    assert route.agent == agent and counterpart in route.secondary_intents


def test_stale_agent_heartbeat_sends_the_email_to_a_person():
    msg = load_msg("events", "e01-wedding-120")
    route = router.decide(msg, context(demo_settings(), fresh=lambda code: code != "events"),
                          lambda: answer("event_wedding"))
    assert route.agent == "human"
    assert "inbox-events-ai is not running" in route.reasons


def test_language_vip_and_refund_triggers_draft_but_flag_a_person():
    ctx = context(demo_settings())
    german = router.decide(load_msg("reservations", "r07-german-guest"), ctx,
                           lambda: answer("rate_availability", language="de"))
    assert german.agent == "enquiry" and german.needs_person
    assert "guest wrote in German, not in hotel.languages" in german.reasons
    vip = router.decide(load_msg("info", "i03-vip-anniversary"), ctx, lambda: answer("special_occasion"))
    assert vip.agent == "concierge" and "sender is on the VIP list" in vip.reasons
    refund = router.decide(load_msg("info", "i08-refund-request"), ctx, lambda: answer("cancellation"))
    assert refund.agent == "changes" and refund.needs_person


def test_prefilter_ignores_auto_mail_newsletters_and_our_own_mail_but_not_ota():
    ctx = context(demo_settings())
    for mailbox, fixture, why in [("reservations", "r10-out-of-office", "automatic"),
                                  ("sales", "s05-newsletter", "newsletter"),
                                  ("info", "i07-own-copy", "own mail")]:
        route = router.decide(load_msg(mailbox, fixture), ctx, never_called)
        assert route.agent == "ignore" and why in route.reasons[0]
    ota = load_msg("reservations", "r05-booking-cancellation")     # Auto-Submitted + List-Unsubscribe
    assert router.prefilter(ota, ctx) == ""


def test_spam_is_never_ignored_unless_the_classifier_is_sure():
    msg = load_msg("info", "i04-vague")
    ctx = context(demo_settings())
    assert router.decide(msg, ctx, lambda: answer("spam", 0.95)).agent == "ignore"
    unsure = router.decide(msg, ctx, lambda: answer("spam", 0.7))
    assert unsure.agent == "human" and "might be spam, not sure" in unsure.reasons


def test_every_decision_has_one_readable_log_line():
    ctx = context(demo_settings())
    rule = router.decide(load_msg("reservations", "r05-booking-cancellation"), ctx, never_called)
    assert router.explain("abc123", "reservations", rule) == "abc123 reservations rule:ota_sender -> ota"
    llm = router.decide(load_msg("reservations", "r01-rate-3-nights"), ctx,
                        lambda: answer("group_booking", 0.88))
    assert router.explain("abc123", "reservations", llm) == (
        "abc123 reservations llm:group_booking 0.88 -> groups (needs_person: no)")
