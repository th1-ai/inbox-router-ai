"""tools/router.py - the Switchboard's decisions. Pure rules, no I/O inside them.

The order of a decision (spec section 3, steps 4 to 7):

1. Prefilter: auto mail, our own mail and newsletters become `ignore`.
2. Rules, first match wins: OTA sender, a thread we sent, a quote token, a
   supplier bill, a person-only trigger. Each one is `decided_by = rule`.
3. Only if no rule matched: the `classify` model call (the caller passes a
   function, so this module never calls a model itself).
4. "Does this need a person?" rules over the model's answer: person-only
   triggers, the confidence floor, the intent map, the size re-route, the
   `with_draft` triggers (language, VIP, refund, a person already replied),
   and the agent's heartbeat.

Every decision carries plain-words reasons and one log line (`explain`).
"""

from __future__ import annotations

import csv
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import Settings, repo_root  # noqa: E402
from tools import handoff  # noqa: E402
from tools.handoff import AGENT_CODES, INTENT_AGENT, NO_QUEUE  # noqa: E402

QUOTE_TOKEN = re.compile(r"\[(Q-(?:ENQ|GRP|EVT)-\d{8}-\d{4})\]")
INVOICE_WORDS = re.compile(
    r"\b(invoice|factura|facture|rechnung|fattura|statement|credit note|remittance)\b", re.I)
STATEMENT_WORD = re.compile(r"\bstatement\b", re.I)
AUTO_SUBJECT = re.compile(
    r"^\s*(auto(matic)?[ -]?reply|out of office|undeliverable|delivery status notification|"
    r"mail delivery failed)", re.I)
HUMAN_ONLY_REASONS = {
    "legal": "legal threat or lawyer mentioned",
    "safety": "injury or safety issue",
    "staff_complaint": "complaint about a member of staff",
    "press": "press or media enquiry",
    "data_request": "data-protection request",
    "chargeback": "card dispute or chargeback",
    "emergency": "death or medical emergency",
}
LANGUAGE_NAMES = {"en": "English", "es": "Spanish", "fr": "French", "de": "German",
                  "it": "Italian", "pt": "Portuguese", "nl": "Dutch", "sv": "Swedish",
                  "no": "Norwegian", "da": "Danish"}


@dataclass
class Route:
    """The outcome for one email. `agent` is a code, `human` or `ignore`."""

    agent: str = "human"
    intent: str = ""
    confidence: float = 0.0
    needs_person: bool = False
    reasons: list[str] = field(default_factory=list)
    decided_by: str = "rule"
    rule: str = ""
    secondary_intents: list[str] = field(default_factory=list)
    facts: dict = field(default_factory=dict)
    language: str = ""
    quote_id: str = ""
    reservation_ref: str = ""
    quote_replied: str = ""      # a quote the caller must mark `replied`

    def to_route_dict(self) -> dict:
        """The `route` object of a handoff file (spec 12.5)."""
        return {"agent": self.agent, "intent": self.intent,
                "confidence": round(float(self.confidence), 2),
                "needs_person": self.needs_person, "reasons": list(self.reasons),
                "decided_by": self.decided_by, "rule": self.rule,
                "secondary_intents": list(self.secondary_intents),
                "facts": {k: v for k, v in (self.facts or {}).items() if v is not None},
                "reservation_ref": self.reservation_ref, "quote_id": self.quote_id,
                "tried_agents": []}


@dataclass
class Context:
    """Everything a decision reads. Built once per pass (tests build their own)."""

    settings: Settings
    own: set[str] = field(default_factory=set)
    ota_domains: list[str] = field(default_factory=list)
    supplier_emails: set[str] = field(default_factory=set)
    supplier_domains: set[str] = field(default_factory=set)
    vip_emails: set[str] = field(default_factory=set)
    human_only: dict = field(default_factory=dict)
    refund_re: Any = None
    agent_map: dict = field(default_factory=dict)
    find_thread: Callable[[list[str]], dict | None] = lambda ids: None
    read_quote: Callable[[str], dict | None] = lambda qid: None
    agent_fresh: Callable[[str], bool] = lambda code: True


def _csv_rows(name: str, settings: Settings) -> list[dict]:
    """`knowledge/<name>.csv`, else the shipped example; the demo reads the fixture."""
    root = repo_root()
    paths = [root / "fixtures" / "knowledge" / f"{name}.csv"] if settings.demo else [
        root / "knowledge" / f"{name}.csv", root / "knowledge" / f"{name}.example.csv"]
    for path in paths:
        if path.is_file():
            with path.open(encoding="utf-8", newline="") as fh:
                return [{(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
                        for row in csv.DictReader(fh)]
    return []


def build_context(settings: Settings, own: set[str]) -> Context:
    from tools.handoff import agent_fresh, find_thread, read_quote
    np = settings.agent_get("needs_person", {}) or {}
    suppliers = _csv_rows("suppliers", settings)
    vips = _csv_rows("vip", settings)
    amap = {str(k): str(v) for k, v in (settings.agent_get("agent_map", {}) or {}).items()}
    refund = (np.get("with_draft") or {}).get("refund_policy")
    return Context(
        settings=settings, own=own,
        ota_domains=[str(d).lower() for d in settings.agent_get("ota.sender_domains", []) or []],
        supplier_emails={r["email"].lower() for r in suppliers if r.get("email")},
        supplier_domains={r["domain"].lower() for r in suppliers if r.get("domain")},
        vip_emails={r["email"].lower() for r in vips if r.get("email")},
        human_only={k: re.compile(v, re.I | re.S) for k, v in (np.get("human_only") or {}).items()},
        refund_re=re.compile(refund, re.I) if refund else None,
        agent_map=amap,
        find_thread=lambda ids: find_thread(ids, settings),
        read_quote=lambda qid: read_quote(qid, settings),
        agent_fresh=lambda code: agent_fresh(code, settings))


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def _domain(address: str) -> str:
    return (address or "").rsplit("@", 1)[-1].strip().lower()


def _domain_matches(domain: str, wanted: Any) -> bool:
    return any(domain == d or domain.endswith("." + d) for d in wanted)


def is_ota(msg: Any, ctx: Context) -> bool:
    return _domain_matches(_domain(msg.from_email), ctx.ota_domains)


def _text(msg: Any) -> str:
    return f"{msg.subject}\n{msg.body_text}"


def agent_for(intent: str, ctx: Context) -> str:
    return ctx.agent_map.get(intent) or INTENT_AGENT.get(intent, "human")


def _thread_ids(msg: Any) -> list[str]:
    return handoff.split_ids(msg.in_reply_to, msg.references)


def human_only_hits(text: str, ctx: Context) -> list[str]:
    """Plain-words reasons for every person-only trigger found in `text`."""
    return [HUMAN_ONLY_REASONS.get(name, f"matches the human-only rule '{name}'")
            for name, rx in ctx.human_only.items() if rx.search(text)]


def _has_attachment_of(msg: Any, kinds: tuple[str, ...]) -> bool:
    for att in msg.attachments or []:
        name = (att.filename or "").lower()
        ctype = (att.content_type or "").lower()
        if any(k in ctype or name.endswith("." + k) for k in kinds):
            return True
    return False


# --------------------------------------------------------------------------
# step 4: prefilter (spec 12.8)
# --------------------------------------------------------------------------
def prefilter(msg: Any, ctx: Context) -> str:
    """The reason this mail is ignored, or "" to keep it."""
    if is_ota(msg, ctx):
        return ""                     # OTA notices are machine mail on purpose
    headers = (msg.extra or {}).get("headers") or {}
    auto = (headers.get("Auto-Submitted") or "").strip().lower()
    precedence = (headers.get("Precedence") or "").strip().lower()
    if ((auto and auto != "no") or headers.get("X-Autoreply") or headers.get("X-Autorespond")
            or precedence in ("bulk", "junk", "list") or AUTO_SUBJECT.search(msg.subject or "")):
        return "automatic mail (auto-reply, bounce or bulk)"
    if (msg.from_email or "").strip().lower() in ctx.own:
        return "our own mail"
    if headers.get("List-Unsubscribe") and not ctx.find_thread(_thread_ids(msg)):
        return "newsletter"
    return ""


# --------------------------------------------------------------------------
# step 5: rules, first match wins
# --------------------------------------------------------------------------
def route_by_rules(msg: Any, ctx: Context) -> Route | None:
    text = _text(msg)
    # 1. OTA sender
    if is_ota(msg, ctx):
        return Route("ota", "ota_notification", 1.0, False, [], "rule", "ota_sender")
    extra_reasons = human_only_hits(text, ctx)

    def rule_route(route: Route) -> Route:
        if extra_reasons:             # a rule routes it, but a person must see it
            route.needs_person = True
            route.reasons += extra_reasons
        return route

    # 2. a thread we sent
    thread = ctx.find_thread(_thread_ids(msg))
    if thread and thread.get("agent") in AGENT_CODES:
        route = Route(str(thread["agent"]), "thread_reply", 1.0, False, [], "rule", "thread_match",
                      quote_id=str(thread.get("quote_id") or ""))
        if route.quote_id and (ctx.read_quote(route.quote_id) or {}).get("status") == "open":
            route.quote_replied = route.quote_id
        return rule_route(route)
    # 3. a quote token in the subject or body
    token = QUOTE_TOKEN.search(text)
    if token:
        quote = ctx.read_quote(token.group(1))
        if quote and quote.get("agent") in AGENT_CODES:
            route = Route(str(quote["agent"]), "quote_reply", 1.0, False, [], "rule",
                          "quote_token", quote_id=token.group(1))
            if quote.get("status") == "open":
                route.quote_replied = token.group(1)
            return rule_route(route)
    # 4. a supplier bill
    sender = (msg.from_email or "").strip().lower()
    known_supplier = sender in ctx.supplier_emails or _domain_matches(_domain(sender), ctx.supplier_domains)
    bill_file = _has_attachment_of(msg, ("pdf", "xml")) and INVOICE_WORDS.search(text)
    if known_supplier or bill_file:
        intent = "supplier_statement" if STATEMENT_WORD.search(text) else "supplier_invoice"
        return rule_route(Route("invoices", intent, 1.0, False, [], "rule", "supplier_bill"))
    # 5. person-only triggers
    if extra_reasons:
        return Route("human", "", 1.0, True, extra_reasons, "rule", "human_only")
    return None


# --------------------------------------------------------------------------
# step 7: "does this need a person?" over the model's answer
# --------------------------------------------------------------------------
def _staff_already_replied(msg: Any, ctx: Context) -> bool:
    """A reply in a thread we did not send, with a hotel address in it."""
    if not _thread_ids(msg) or ctx.find_thread(_thread_ids(msg)):
        return False
    cc = {a.lower() for a in msg.cc or []}
    if cc & ctx.own:
        return True
    body = (msg.body_text or "").lower()
    return any(f"{addr} wrote" in body or f"from: {addr}" in body or f"<{addr}>" in body
               for addr in ctx.own)


def route_by_classification(msg: Any, cls: dict, ctx: Context) -> Route:
    s = ctx.settings
    min_conf = float(s.agent_get("router.min_confidence", 0.80))
    floor = float(s.agent_get("router.floor_confidence", 0.60))
    intent = str(cls.get("intent", "other"))
    conf = float(cls.get("confidence", 0.0))
    lang = str(cls.get("language") or "").lower()[:2]
    route = Route(agent=agent_for(intent, ctx), intent=intent, confidence=conf,
                  decided_by="llm", secondary_intents=list(cls.get("secondary_intents") or []),
                  facts=dict(cls.get("facts") or {}), language=lang,
                  reservation_ref=str((cls.get("facts") or {}).get("reservation_ref") or ""))
    text = _text(msg)

    def to_human(reason: str) -> Route:
        route.agent, route.needs_person = "human", True
        route.reasons.append(reason)
        return route

    # a) person-only triggers (the model never overrides these)
    hits = human_only_hits(text + "\n" + " ".join(cls.get("reasons") or []), ctx)
    if hits:
        route.reasons += hits
        route.rule = "human_only"
        return _finish_human(route)
    # b) below the floor
    if conf < floor:
        return to_human("not sure what this is")
    # c) the intent map
    if route.agent == "ignore":
        if conf < min_conf:
            return to_human("might be spam, not sure")
        return route
    if route.agent == "human":
        return to_human(f"{intent.replace('_', ' ')}: a person answers this one")
    # d) size re-route
    gmin_rooms = int(s.agent_get("groups.min_rooms", 5))
    gmin_guests = int(s.agent_get("groups.min_guests", 10))
    facts = route.facts
    if intent in ("rate_availability", "new_booking_request") and (
            int(facts.get("rooms") or 0) >= gmin_rooms or int(facts.get("guests") or 0) >= gmin_guests):
        route.agent = "groups"
        route.reasons.append(f"{gmin_rooms}+ rooms: group desk" if int(facts.get("rooms") or 0)
                             >= gmin_rooms else f"{gmin_guests}+ guests: group desk")
    # d2) size counterparts: the enquiry desk returns 5+ rooms ("group desk") and the
    #     group desk returns under 5 rooms ("enquiry desk"). Naming the other desk in
    #     secondary_intents lets reap() re-route that return instead of sending it to a person.
    counterpart = {"enquiry": "group_booking", "groups": "rate_availability"}.get(route.agent)
    if counterpart and intent in ("rate_availability", "new_booking_request", "group_booking") \
            and counterpart not in route.secondary_intents:
        route.secondary_intents.append(counterpart)
    # e) with_draft triggers: the agent drafts, a person decides
    if conf < min_conf:
        route.needs_person = True
        route.reasons.append(f"confidence {conf:.2f} is below {min_conf:.2f}")
    if lang and lang not in s.hotel.languages:
        route.needs_person = True
        route.reasons.append(f"guest wrote in {LANGUAGE_NAMES.get(lang, lang)}, not in hotel.languages")
    if (msg.from_email or "").strip().lower() in ctx.vip_emails:
        route.needs_person = True
        route.reasons.append("sender is on the VIP list")
    if ctx.refund_re is not None and ctx.refund_re.search(text):
        route.needs_person = True
        route.reasons.append("a refund or an exception to the policy is mentioned")
    if _staff_already_replied(msg, ctx):
        route.needs_person = True
        route.reasons.append("a person at the hotel is already in this thread")
    if cls.get("needs_person") and not route.needs_person:
        route.needs_person = True
        route.reasons.append("the classifier asked for a person: " + "; ".join(
            cls.get("reasons") or ["no reason given"]))
    return route


def _finish_human(route: Route) -> Route:
    route.agent, route.needs_person = "human", True
    return route


def check_agent_running(route: Route, ctx: Context) -> Route:
    """Route only to an agent whose heartbeat is fresh (spec 12.6)."""
    if route.agent in AGENT_CODES and not ctx.agent_fresh(route.agent):
        route.reasons.append(f"inbox-{route.agent.replace('_', '-')}-ai is not running")
        route.agent, route.needs_person = "human", True
    if route.agent in NO_QUEUE:
        route.reasons.append("the router writes no queue for follow_up in v1")
        route.agent, route.needs_person = "human", True
    return route


# --------------------------------------------------------------------------
# the whole decision
# --------------------------------------------------------------------------
def decide(msg: Any, ctx: Context, classify: Callable[[], dict]) -> Route:
    """Prefilter, rules, then (only if needed) `classify()`, then the person rules."""
    reason = prefilter(msg, ctx)
    if reason:
        return Route("ignore", "", 1.0, False, [reason], "rule", "prefilter")
    route = route_by_rules(msg, ctx)
    if route is None:
        route = route_by_classification(msg, classify(), ctx)
    return check_agent_running(route, ctx)


def explain(key: str, mailbox: str, route: Route) -> str:
    """The one log line per routing decision (spec section 6)."""
    if route.decided_by == "rule":
        line = f"{key} {mailbox} rule:{route.rule} -> {route.agent}"
    else:
        line = (f"{key} {mailbox} llm:{route.intent} {route.confidence:.2f} -> {route.agent} "
                f"(needs_person: {'yes' if route.needs_person else 'no'})")
    if route.reasons:
        line += " [" + "; ".join(route.reasons) + "]"
    return line
