"""Simplify Money Task 2 — conversational digital-gold service.

Dependency-free (Python 3.10+ standard library only) so it runs from a
fresh clone with no installation step.

Design rules (see README.md decision log for the reasoning):
- Decimal for every money/grams value; floats never touch money.
- Quote -> confirm -> execute boundary: nothing executes without an
  explicit user confirmation of an unexpired quote, and the charged
  amount always equals the confirmed quote total.
- Idempotency keys: retrying an execution with the same key returns the
  original receipt and never charges twice. Reusing a key for a
  *different* quote is an error, not a silent second charge.
- Graceful failure: if the (mock) gold API fails while quoting or
  executing, nothing is charged and the user is told so plainly.
- Advice boundary: questions are answered educationally, without a
  purchase push and without personalised investment advice.
- Traceable logs: every state change is recorded in a structured audit
  log (and the stdlib ``logging`` logger) with a per-turn trace id.

The gold price/fees here are MOCK values, configurable via environment
variables (see .env.example). They are assumptions, documented in the
README, not live market data.
"""
from __future__ import annotations

import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Callable, Optional

logger = logging.getLogger("gold_service")

# ---------------------------------------------------------------------------
# Configuration (mock assumptions; override via environment)
# ---------------------------------------------------------------------------

def _env_decimal(name: str, default: str) -> Decimal:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return Decimal(default)
    try:
        return Decimal(raw)
    except Exception:
        logger.warning("invalid %s=%r, using default %s", name, raw, default)
        return Decimal(default)


GST_RATE = _env_decimal("GOLD_GST_RATE", "0.03")        # 3% GST assumption
FEE_RATE = _env_decimal("GOLD_FEE_RATE", "0.005")       # 0.5% platform fee assumption
MIN_AMOUNT = _env_decimal("GOLD_MIN_AMOUNT", "10")       # Rs 10 minimum (matches Task 1)
MAX_AMOUNT = _env_decimal("GOLD_MAX_AMOUNT", "1000000")  # Rs 10 lakh per purchase
QUOTE_TTL_SECONDS = int(os.environ.get("GOLD_QUOTE_TTL_SECONDS", "120"))

PAISE = Decimal("0.01")
GRAM_QUANTUM = Decimal("0.0001")  # gold credited to 4 decimal places


class GoldError(ValueError):
    """User-facing error: message is safe to show as-is."""


class GoldAPIUnavailable(GoldError):
    """The gold API failed; nothing was charged."""


class QuoteExpired(GoldError):
    """The quote's price lock has expired; a fresh quote is needed."""


class IdempotencyConflict(GoldError):
    """An idempotency key was reused for a different purchase."""


# ---------------------------------------------------------------------------
# Amount parsing (English + Hinglish)
# ---------------------------------------------------------------------------

_MULTIPLIERS = {
    "hazaar": 1000, "hazar": 1000, "k": 1000,
    "lakh": 100000, "lac": 100000, "crore": 10000000, "cr": 10000000,
}

# Hinglish number words. Only treated as amounts when combined with a
# scale word (sau/hazaar/lakh/crore) or "rupaye", so ordinary sentences
# like "do you sell gold?" are never misread as money ("do" = 2).
_WORD_NUMBERS = {
    "ek": 1, "do": 2, "teen": 3, "chaar": 4, "char": 4, "paanch": 5,
    "panch": 5, "chhe": 6, "chhah": 6, "saat": 7, "aath": 8, "nau": 9,
    "dus": 10, "gyarah": 11, "barah": 12, "bees": 20, "tees": 30,
    "chalis": 40, "pachaas": 50, "pachas": 50, "saath": 60,
    "sattar": 70, "assi": 80, "nabbe": 90,
}
_SCALE_WORDS = {"sau": 100, "hazaar": 1000, "hazar": 1000,
                "lakh": 100000, "lac": 100000, "crore": 10000000}

# Numbers that are NOT rupee amounts: purity, weight, percentages, durations.
_NON_AMOUNT_NUMBER = re.compile(
    r"-?\d+(?:\.\d+)?\s*(?:karat|carat|kt|gram|grams|gm|g\b|%|percent|"
    r"saal|years?|months?|mahine|days?|din|hours?|ghante)")


def _parse_word_amount(text: str) -> Optional[Decimal]:
    """Parse e.g. 'do hazaar', 'paanch sau', 'do hazaar paanch sau' (=2500)."""
    tokens = re.findall(r"[a-z]+", text)
    total = 0
    current = 0
    saw_scale = False
    saw_number = False
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _WORD_NUMBERS:
            current += _WORD_NUMBERS[tok]
            saw_number = True
        elif tok in _SCALE_WORDS:
            saw_scale = True
            current = (current or 1) * _SCALE_WORDS[tok]
            total += current
            current = 0
        elif tok in ("rupaye", "rupya", "rupees") and saw_number:
            total += current
            current = 0
            return Decimal(total) if total else None
        elif saw_scale and total:
            break  # amount phrase ended
        i += 1
    total += current
    if saw_scale and total:
        return Decimal(total)
    return None


def parse_amount(text: str) -> Optional[Decimal]:
    """Extract a rupee amount from English/Hinglish text, else None.

    Handles: 5000, ₹1,000, 1,00,000 (Indian grouping), Rs 500.50, 1.5k,
    2 hazaar, 1.5 lakh, do hazaar, paanch sau, -500 (returned as-is so the
    caller can reject it with a clear message).
    Ignores purity/weight numbers: "24 karat", "10 gram" are not amounts.
    """
    if not text:
        return None
    cleaned = text.lower().replace("₹", " rs ")
    cleaned = re.sub(r"(?<=\d),(?=\d)", "", cleaned)  # 1,00,000 -> 100000
    cleaned = _NON_AMOUNT_NUMBER.sub(" ", cleaned)

    match = re.search(
        r"(-?\d+(?:\.\d+)?)\s*(hazaar|hazar|lakh|lac|crore|cr|k)?\b", cleaned)
    if match:
        value = Decimal(match.group(1))
        if match.group(2):
            value *= _MULTIPLIERS[match.group(2)]
        return value
    return _parse_word_amount(cleaned)


# ---------------------------------------------------------------------------
# Quote + mock gold API
# ---------------------------------------------------------------------------

@dataclass
class Quote:
    """A price-locked quote. `amount` is the exact total the user pays."""
    id: str
    amount: Decimal          # total payable (gold value + fee + GST)
    gold_value: Decimal      # value of gold before fee/GST
    grams: Decimal
    price_per_gram: Decimal
    fee: Decimal
    gst: Decimal
    created_at: datetime
    expires_at: datetime

    def is_expired(self, now: datetime) -> bool:
        return now > self.expires_at

    def describe(self) -> str:
        return (
            f"Quote {self.id[:8]}: you pay Rs {self.amount:.2f} total for "
            f"{self.grams:.4f} g gold @ Rs {self.price_per_gram:.2f}/g "
            f"(gold value Rs {self.gold_value:.2f} + fee Rs {self.fee:.2f} "
            f"+ GST Rs {self.gst:.2f}). "
            f"This price is locked for {QUOTE_TTL_SECONDS} seconds. "
            f"Reply CONFIRM to buy at exactly this amount, give a new "
            f"amount to change it, or say CANCEL."
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id, "amount": str(self.amount),
            "gold_value": str(self.gold_value), "grams": str(self.grams),
            "price_per_gram": str(self.price_per_gram),
            "fee": str(self.fee), "gst": str(self.gst),
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
        }


@dataclass
class Receipt:
    id: str
    idempotency_key: str
    quote_id: str
    amount: Decimal
    grams: Decimal
    price_per_gram: Decimal
    executed_at: datetime
    kind: str = "purchase"           # purchase | sip
    sip_id: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id, "idempotency_key": self.idempotency_key,
            "quote_id": self.quote_id, "amount": str(self.amount),
            "grams": str(self.grams),
            "price_per_gram": str(self.price_per_gram),
            "executed_at": self.executed_at.isoformat(),
            "kind": self.kind, "sip_id": self.sip_id,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Receipt":
        return cls(
            id=data["id"], idempotency_key=data["idempotency_key"],
            quote_id=data["quote_id"], amount=Decimal(data["amount"]),
            grams=Decimal(data["grams"]),
            price_per_gram=Decimal(data["price_per_gram"]),
            executed_at=datetime.fromisoformat(data["executed_at"]),
            kind=data.get("kind", "purchase"), sip_id=data.get("sip_id"))


class MockGoldAPI:
    """Stand-in for the assignment's mock gold APIs.

    Failure injection (fail_next_quote / fail_next_execute) exists so the
    graceful-failure path is testable; a real client would raise
    GoldAPIUnavailable on timeout/5xx instead.
    """

    def __init__(self, price_per_gram: Optional[str] = None,
                 fail_next_quote: bool = False,
                 fail_next_execute: bool = False):
        self.price_per_gram = (
            Decimal(price_per_gram) if price_per_gram is not None
            else _env_decimal("GOLD_PRICE_PER_GRAM", "6500.00"))
        self.fail_next_quote = fail_next_quote
        self.fail_next_execute = fail_next_execute
        self.executions: list[Receipt] = []

    # -- pricing ---------------------------------------------------------
    def quote(self, amount: Decimal, now: Optional[datetime] = None) -> Quote:
        if self.fail_next_quote:
            self.fail_next_quote = False
            raise GoldAPIUnavailable(
                "I couldn't fetch the live gold price just now, so I "
                "haven't quoted or charged anything. Please try again.")
        if amount < MIN_AMOUNT:
            raise GoldError(
                f"Minimum purchase is Rs {MIN_AMOUNT:.0f}. "
                f"Try an amount of Rs {MIN_AMOUNT:.0f} or more.")
        if amount > MAX_AMOUNT:
            raise GoldError(
                f"Maximum purchase in one order is Rs {MAX_AMOUNT:,.0f}. "
                f"Please enter a smaller amount.")
        amount = amount.quantize(PAISE, rounding=ROUND_HALF_UP)
        # Breakdown of the total payable. Fee is charged on the total;
        # GST is extracted from the remainder so that
        # gold_value + fee + gst == amount exactly (to the paisa).
        fee = (amount * FEE_RATE).quantize(PAISE, rounding=ROUND_HALF_UP)
        gst = ((amount - fee) * GST_RATE / (1 + GST_RATE)).quantize(
            PAISE, rounding=ROUND_HALF_UP)
        gold_value = amount - fee - gst
        grams = (gold_value / self.price_per_gram).quantize(
            GRAM_QUANTUM, rounding=ROUND_DOWN)
        if grams <= 0:
            raise GoldError("That amount is too small to buy any gold "
                            "after fees and GST.")
        now = now or datetime.now(timezone.utc)
        return Quote(
            id=str(uuid.uuid4()), amount=amount, gold_value=gold_value,
            grams=grams, price_per_gram=self.price_per_gram, fee=fee,
            gst=gst, created_at=now,
            expires_at=now + timedelta(seconds=QUOTE_TTL_SECONDS))

    # -- execution ---------------------------------------------------------
    def execute(self, quote: Quote, idempotency_key: str,
                now: Optional[datetime] = None,
                kind: str = "purchase",
                sip_id: Optional[str] = None) -> Receipt:
        for done in self.executions:
            if done.idempotency_key == idempotency_key:
                if done.quote_id != quote.id:
                    raise IdempotencyConflict(
                        "This request key was already used for a different "
                        "purchase, so I have not charged anything again.")
                return done  # idempotent replay: original receipt
        if self.fail_next_execute:
            self.fail_next_execute = False
            raise GoldAPIUnavailable(
                "The gold service is unavailable right now. Nothing was "
                "charged and no gold was bought. You can retry safely — "
                "retrying will not double-charge you.")
        receipt = Receipt(
            id=str(uuid.uuid4()), idempotency_key=idempotency_key,
            quote_id=quote.id, amount=quote.amount, grams=quote.grams,
            price_per_gram=quote.price_per_gram,
            executed_at=now or datetime.now(timezone.utc),
            kind=kind, sip_id=sip_id)
        self.executions.append(receipt)
        return receipt


# ---------------------------------------------------------------------------
# SIP
# ---------------------------------------------------------------------------

FREQUENCIES = ("daily", "weekly", "monthly")


def add_period(d: date, frequency: str) -> date:
    """Next due date. Monthly keeps the day-of-month, clamped to month end
    (31 Jan -> 28/29 Feb -> 28/29 Mar; documented in README)."""
    if frequency == "daily":
        return d + timedelta(days=1)
    if frequency == "weekly":
        return d + timedelta(days=7)
    if frequency == "monthly":
        year = d.year + (1 if d.month == 12 else 0)
        month = 1 if d.month == 12 else d.month + 1
        # last day of target month
        if month == 12:
            last = date(year, 12, 31)
        else:
            last = date(year, month + 1, 1) - timedelta(days=1)
        return date(year, month, min(d.day, last.day))
    raise GoldError(f"Unknown SIP frequency: {frequency!r}. "
                    f"Use one of {', '.join(FREQUENCIES)}.")


@dataclass
class SIP:
    id: str
    amount: Decimal
    frequency: str = "monthly"       # daily | weekly | monthly
    next_due: date = field(default_factory=date.today)
    status: str = "active"           # active | paused | cancelled
    created_on: date = field(default_factory=date.today)
    ledger: list[dict] = field(default_factory=list)

    def totals(self) -> dict:
        done = [e for e in self.ledger if e["status"] == "executed"]
        return {
            "installments": len(done),
            "total_paid": sum((Decimal(e["amount"]) for e in done),
                              Decimal("0")),
            "total_grams": sum((Decimal(e["grams"]) for e in done),
                               Decimal("0")),
        }

    def to_dict(self) -> dict:
        return {
            "id": self.id, "amount": str(self.amount),
            "frequency": self.frequency,
            "next_due": self.next_due.isoformat(), "status": self.status,
            "created_on": self.created_on.isoformat(),
            "ledger": self.ledger,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SIP":
        return cls(
            id=data["id"], amount=Decimal(data["amount"]),
            frequency=data["frequency"],
            next_due=date.fromisoformat(data["next_due"]),
            status=data["status"],
            created_on=date.fromisoformat(data["created_on"]),
            ledger=list(data.get("ledger", [])))


# ---------------------------------------------------------------------------
# Conversational assistant
# ---------------------------------------------------------------------------

_CONFIRM_WORDS = {
    "confirm", "confirm karo", "yes", "haan", "ha", "ok", "okay",
    "pakka", "kar do", "kardo", "proceed", "buy it", "yes confirm",
    "ok confirm", "theek hai", "thik hai",
}
_CANCEL_WORDS = {
    "cancel", "nahi", "nahin", "no", "ruk jao", "stop", "rehne do",
    "mat karo", "cancel karo",
}
_PURCHASE_WORDS = ("buy", "lena", "kharid", "kharidna", "purchase",
                   "invest karna", "order karo")
_ADVICE_PHRASES = (
    "should i", "lena chahiye", "sahi rahega", "good investment",
    "best investment", "worth it", "kya karu", "advice", "recommend",
    "safe hai kya", "profit hoga",
)


class GoldAssistant:
    """State machine: idle -> awaiting_amount -> awaiting_confirm -> done.

    A pending quote can be changed mid-flow ("actually make it 2000"),
    cancelled, or confirmed. Confirmation after the quote expires never
    executes at the stale price; it re-quotes instead.
    """

    def __init__(self, api: Optional[MockGoldAPI] = None,
                 clock: Optional[Callable[[], datetime]] = None):
        self.api = api or MockGoldAPI()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.pending_quote: Optional[Quote] = None
        self.awaiting_amount = False
        self.last_receipt: Optional[Receipt] = None
        self.sips: dict[str, SIP] = {}
        self.audit_log: list[dict] = []

    # -- logging -----------------------------------------------------------
    def _log(self, event: str, trace_id: str, **details) -> None:
        entry = {"ts": self.clock().isoformat(), "trace_id": trace_id,
                 "event": event, **details}
        self.audit_log.append(entry)
        logger.info("%s %s", event, details,
                    extra={"trace_id": trace_id})

    # -- A. Conversation (no purchase push, no personalised advice) --------
    def answer_question(self, text: str) -> str:
        lowered = text.lower()
        price = self.api.price_per_gram
        if any(p in lowered for p in _ADVICE_PHRASES):
            return (
                "I can't tell you whether buying gold is right for you — "
                "that depends on your goals, horizon and risk comfort, and "
                "personalised advice needs a registered adviser. What I "
                "can share: digital gold prices move with the market and "
                "can fall, charges (fee + GST) apply on purchase, and "
                "sell-back usually has a spread. If you'd like, ask me "
                "about price, charges, purity or how SIPs work.")
        if "sip" in lowered:
            return (
                "A gold SIP buys a fixed rupee amount of gold at regular "
                "intervals (daily, weekly or monthly), so you average "
                "your purchase price over time instead of timing the "
                "market. You can pause or cancel anytime, and every "
                "installment is recorded in a ledger with amount, grams "
                "and price. It does not guarantee returns — gold prices "
                "can fall.")
        if any(w in lowered for w in ("charge", "fee", "gst", "tax",
                                      "cost", "kitna katega")):
            return (
                f"On a purchase here, the total you pay includes a "
                f"{FEE_RATE * 100:.1f}% platform fee and "
                f"{GST_RATE * 100:.0f}% GST on the gold value. The exact "
                f"breakdown — gold value, fee and GST — is always shown "
                f"in the quote before you confirm, and the amount charged "
                f"is exactly the quoted total.")
        if any(w in lowered for w in ("purity", "karat", "carat", "24k",
                                      "shuddh")):
            return (
                "Digital gold is typically 24 karat (99.9% pure). The "
                "provider stores the physical gold in insured vaults and "
                "your holding is recorded against it; check the "
                "provider's storage, audit and sell-back terms before "
                "deciding.")
        if any(w in lowered for w in ("safe", "risk", "guarantee",
                                      "storage", "vault", "sell",
                                      "bech")):
            return (
                "Digital gold is stored by the provider in vaults and "
                "can usually be sold back in the app, but the sell price "
                "is lower than the buy price (the spread), and prices "
                "can fall — returns are not guaranteed. Always check "
                "storage/audit details and sell-back charges.")
        if any(w in lowered for w in ("price", "rate", "bhav", "kitna",
                                      "sona", "gold")):
            return (
                f"The current (mock) gold price is Rs {price:.2f} per "
                f"gram. Fees and GST are added on purchase and shown in "
                f"the quote before any confirmation. Ask me about "
                f"charges, purity or SIPs if you'd like to know more.")
        return (
            "I can only help with digital gold here — price, charges, "
            "purity, safety, SIPs, or buying an amount you choose. "
            "What would you like to know?")

    # -- B. One-time purchase ------------------------------------------------
    def start_purchase(self, text: str, trace_id: str = "-") -> str:
        amount = parse_amount(text)
        if amount is None:
            self.awaiting_amount = True
            self._log("amount_requested", trace_id)
            return ("How much gold would you like to buy, in rupees? "
                    "For example: '500 ka gold' or 'do hazaar'.")
        if amount <= 0:
            self._log("amount_rejected", trace_id, amount=str(amount),
                      reason="non_positive")
            return ("Amount must be more than zero. "
                    "Try e.g. '500 ka gold lena hai'.")
        try:
            quote = self.api.quote(amount, now=self.clock())
        except GoldError as exc:
            self.pending_quote = None
            self.awaiting_amount = False
            self._log("quote_failed", trace_id, amount=str(amount),
                      error=str(exc))
            return str(exc)
        self.pending_quote = quote
        self.awaiting_amount = False
        self._log("quoted", trace_id, quote_id=quote.id,
                  amount=str(quote.amount), grams=str(quote.grams))
        return quote.describe()

    def confirm_purchase(self, idempotency_key: str,
                         trace_id: str = "-") -> str:
        if self.pending_quote is None:
            if self.last_receipt is not None and \
                    self.last_receipt.idempotency_key == idempotency_key:
                r = self.last_receipt
                return (f"Already done — this purchase executed once. "
                        f"Bought {r.grams} g for Rs {r.amount:.2f}. "
                        f"Reference: {r.id}")
            return ("Nothing to confirm yet. Tell me an amount first, "
                    "e.g. '1000 ka gold lena hai'.")
        quote = self.pending_quote
        if quote.is_expired(self.clock()):
            self.pending_quote = None
            self._log("quote_expired", trace_id, quote_id=quote.id)
            fresh = self.start_purchase(str(quote.amount), trace_id)
            return ("That quote's price lock expired, so I did not "
                    "execute at the old price. Here is a fresh quote:\n"
                    + fresh)
        try:
            receipt = self.api.execute(quote, idempotency_key,
                                       now=self.clock())
        except GoldError as exc:
            # Quote stays pending so the user can retry the same
            # confirmation; the idempotency key makes retry safe.
            self._log("execute_failed", trace_id, quote_id=quote.id,
                      error=str(exc))
            return str(exc)
        self.pending_quote = None
        self.last_receipt = receipt
        self._log("executed", trace_id, receipt_id=receipt.id,
                  quote_id=quote.id, amount=str(receipt.amount),
                  grams=str(receipt.grams))
        return (f"Done. Bought {receipt.grams} g gold for "
                f"Rs {receipt.amount:.2f} @ "
                f"Rs {receipt.price_per_gram:.2f}/g. "
                f"Reference: {receipt.id}")

    def cancel_pending(self, trace_id: str = "-") -> str:
        had = self.pending_quote is not None or self.awaiting_amount
        self.pending_quote = None
        self.awaiting_amount = False
        self._log("cancelled", trace_id, had_pending=had)
        if had:
            return "Cancelled. Nothing was bought and nothing was charged."
        return "Nothing is in progress, so there is nothing to cancel."

    # -- C. SIP --------------------------------------------------------------
    def create_sip(self, amount: Decimal, frequency: str = "monthly",
                   start: Optional[date] = None,
                   trace_id: str = "-") -> SIP:
        if frequency not in FREQUENCIES:
            raise GoldError(
                f"Frequency must be one of {', '.join(FREQUENCIES)}.")
        if amount < MIN_AMOUNT or amount > MAX_AMOUNT:
            raise GoldError(
                f"SIP amount must be between Rs {MIN_AMOUNT:.0f} and "
                f"Rs {MAX_AMOUNT:,.0f} per installment.")
        sip = SIP(id=str(uuid.uuid4()), amount=amount.quantize(PAISE),
                  frequency=frequency, next_due=start or date.today(),
                  created_on=date.today())
        self.sips[sip.id] = sip
        self._log("sip_created", trace_id, sip_id=sip.id,
                  amount=str(sip.amount), frequency=frequency,
                  next_due=sip.next_due.isoformat())
        return sip

    def _get_sip(self, sip_id: str) -> SIP:
        if sip_id in self.sips:
            return self.sips[sip_id]
        matches = [s for s in self.sips.values()
                   if s.id.startswith(sip_id)]
        if len(matches) == 1:
            return matches[0]
        raise GoldError(f"No SIP found with id {sip_id!r}. "
                        f"Say 'my sips' to list them.")

    def pause_sip(self, sip_id: str, trace_id: str = "-") -> SIP:
        sip = self._get_sip(sip_id)
        if sip.status == "cancelled":
            raise GoldError("This SIP is already cancelled.")
        sip.status = "paused"
        self._log("sip_paused", trace_id, sip_id=sip.id)
        return sip

    def resume_sip(self, sip_id: str, trace_id: str = "-") -> SIP:
        sip = self._get_sip(sip_id)
        if sip.status == "cancelled":
            raise GoldError("A cancelled SIP cannot be resumed; "
                            "create a new one.")
        sip.status = "active"
        self._log("sip_resumed", trace_id, sip_id=sip.id)
        return sip

    def cancel_sip(self, sip_id: str, trace_id: str = "-") -> SIP:
        sip = self._get_sip(sip_id)
        sip.status = "cancelled"
        self._log("sip_cancelled", trace_id, sip_id=sip.id)
        return sip

    def run_due_sips(self, today: Optional[date] = None,
                     trace_id: str = "-") -> list[dict]:
        """Execute every due installment (catching up missed ones).

        Each installment's idempotency key is derived from SIP id + due
        date, so re-running the scheduler can never double-charge. If an
        installment fails, it is recorded in the ledger as failed, the
        due date does NOT advance (so it retries next run), and other
        SIPs still process.
        """
        today = today or date.today()
        results: list[dict] = []
        for sip in list(self.sips.values()):
            while sip.status == "active" and sip.next_due <= today:
                due = sip.next_due
                key = f"sip:{sip.id}:{due.isoformat()}"
                try:
                    quote = self.api.quote(sip.amount, now=self.clock())
                    receipt = self.api.execute(
                        quote, key, now=self.clock(),
                        kind="sip", sip_id=sip.id)
                except GoldError as exc:
                    entry = {"due": due.isoformat(), "status": "failed",
                             "amount": str(sip.amount), "error": str(exc)}
                    # Replace a previous failed entry for the same date.
                    sip.ledger = [e for e in sip.ledger
                                  if not (e["due"] == entry["due"]
                                          and e["status"] == "failed")]
                    sip.ledger.append(entry)
                    self._log("sip_installment_failed", trace_id,
                              sip_id=sip.id, due=due.isoformat(),
                              error=str(exc))
                    results.append(entry)
                    break  # do not advance; retry on next run
                entry = {"due": due.isoformat(), "status": "executed",
                         **receipt.to_dict()}
                # A previously failed attempt for this date is superseded.
                sip.ledger = [e for e in sip.ledger
                              if not (e["due"] == entry["due"]
                                      and e["status"] == "failed")]
                if not any(e.get("idempotency_key") == key
                           for e in sip.ledger):
                    sip.ledger.append(entry)
                sip.next_due = add_period(due, sip.frequency)
                self._log("sip_installment_executed", trace_id,
                          sip_id=sip.id, due=due.isoformat(),
                          amount=str(receipt.amount),
                          grams=str(receipt.grams))
                results.append(entry)
        return results

    def describe_sips(self) -> str:
        if not self.sips:
            return ("You have no gold SIPs yet. To start one, say e.g. "
                    "'har mahine 1000 ka SIP' or 'monthly SIP of 500'.")
        lines = []
        for sip in self.sips.values():
            t = sip.totals()
            lines.append(
                f"SIP {sip.id[:8]}: Rs {sip.amount:.2f} {sip.frequency}, "
                f"{sip.status}, next due {sip.next_due.isoformat()}, "
                f"{t['installments']} installments paid "
                f"(Rs {t['total_paid']:.2f} for {t['total_grams']} g).")
        return "\n".join(lines)

    # -- Router --------------------------------------------------------------
    def handle(self, text: str,
               idempotency_key: Optional[str] = None) -> str:
        trace_id = uuid.uuid4().hex[:12]
        cleaned = (text or "").strip()
        lowered = cleaned.lower().strip(" .!")
        self._log("message_received", trace_id, text=cleaned[:200])

        if not lowered:
            return ("Hi! Ask me about digital gold (price, charges, "
                    "purity, SIPs), or tell me an amount if you'd like "
                    "to buy, e.g. '1000 ka gold lena hai'.")

        if lowered in _CONFIRM_WORDS or lowered.startswith("confirm"):
            return self.confirm_purchase(
                idempotency_key or str(uuid.uuid4()), trace_id)
        if lowered in _CANCEL_WORDS:
            if self.pending_quote is not None or self.awaiting_amount:
                return self.cancel_pending(trace_id)
            return self.cancel_pending(trace_id)

        # SIP commands
        sip_reply = self._handle_sip_command(cleaned, lowered, trace_id)
        if sip_reply is not None:
            return sip_reply

        # Advice questions before purchase detection ("lena chahiye"
        # contains "lena" but is a question, not an order).
        if any(p in lowered for p in _ADVICE_PHRASES):
            return self.answer_question(cleaned)

        amount = parse_amount(cleaned)
        # Pure questions ("kharidne me kitna charge katega?") contain
        # purchase words but no amount and ask about price/charges/etc.
        if amount is None and any(
                w in lowered for w in ("charge", "fee", "gst", "price",
                                       "bhav", "rate", "safe", "risk",
                                       "purity", "karat", "kitna katega",
                                       "tax")):
            return self.answer_question(cleaned)
        wants_purchase = any(w in lowered for w in _PURCHASE_WORDS)
        # "5000 me kitna gold milega" = quote request, not yet an order;
        # quoting is safe because execution still needs CONFIRM.
        quote_request = amount is not None and any(
            w in lowered for w in ("kitna milega", "how much gold",
                                   "me kitna", "for rs", "worth"))
        if wants_purchase or quote_request:
            return self.start_purchase(cleaned, trace_id)
        if self.pending_quote is not None and amount is not None:
            return self.start_purchase(cleaned, trace_id)  # mid-flow change
        if self.awaiting_amount and amount is not None:
            return self.start_purchase(cleaned, trace_id)
        if lowered in ("hi", "hello", "hey", "namaste", "help"):
            return ("Hi! Ask me about digital gold (price, charges, "
                    "purity, SIPs), or tell me an amount if you'd like "
                    "to buy, e.g. '1000 ka gold lena hai'. "
                    "Say 'my sips' to see your SIPs.")
        return self.answer_question(cleaned)

    def _handle_sip_command(self, text: str, lowered: str,
                            trace_id: str) -> Optional[str]:
        if lowered in ("my sips", "list sips", "sips", "mere sip",
                       "sip list"):
            return self.describe_sips()
        if "sip" not in lowered:
            return None
        id_match = re.search(r"\b([0-9a-f]{8})\b", lowered)
        try:
            if any(w in lowered for w in ("pause", "roko", "rok do")) \
                    and id_match:
                sip = self.pause_sip(id_match.group(1), trace_id)
                return (f"SIP {sip.id[:8]} paused. No installments will "
                        f"run until you resume it.")
            if any(w in lowered for w in ("resume", "start karo",
                                          "chalu")) and id_match:
                sip = self.resume_sip(id_match.group(1), trace_id)
                return (f"SIP {sip.id[:8]} resumed. Next due "
                        f"{sip.next_due.isoformat()}.")
            if any(w in lowered for w in ("cancel", "band karo",
                                          "khatam")) and id_match:
                sip = self.cancel_sip(id_match.group(1), trace_id)
                t = sip.totals()
                return (f"SIP {sip.id[:8]} cancelled. You paid "
                        f"Rs {t['total_paid']:.2f} over "
                        f"{t['installments']} installments for "
                        f"{t['total_grams']} g gold, which stays in "
                        f"your holding.")
            if any(w in lowered for w in ("ledger", "history",
                                          "statement")) and id_match:
                sip = self._get_sip(id_match.group(1))
                if not sip.ledger:
                    return f"SIP {sip.id[:8]} has no installments yet."
                lines = [f"Ledger for SIP {sip.id[:8]}:"]
                for e in sip.ledger:
                    if e["status"] == "executed":
                        lines.append(
                            f"  {e['due']}: Rs {e['amount']} -> "
                            f"{e['grams']} g @ Rs {e['price_per_gram']}/g")
                    else:
                        lines.append(
                            f"  {e['due']}: FAILED ({e['error']})")
                return "\n".join(lines)
        except GoldError as exc:
            return str(exc)

        # Create: needs an amount; frequency from words, default monthly.
        if any(w in lowered for w in ("start", "create", "chalu karo",
                                      "banana", "karna", "lagana",
                                      "har ", "monthly", "weekly",
                                      "daily", "roz")) \
                or parse_amount(text) is not None:
            amount = parse_amount(text)
            if amount is None:
                return ("How much per SIP installment, in rupees? "
                        "E.g. 'har mahine 1000 ka SIP'.")
            if amount <= 0:
                return "SIP amount must be more than zero."
            if any(w in lowered for w in ("daily", "roz", "har din")):
                frequency = "daily"
            elif any(w in lowered for w in ("weekly", "har hafte",
                                            "hafte")):
                frequency = "weekly"
            else:
                frequency = "monthly"
            try:
                sip = self.create_sip(amount, frequency,
                                      trace_id=trace_id)
            except GoldError as exc:
                return str(exc)
            return (f"SIP created: Rs {sip.amount:.2f} {frequency}, "
                    f"first installment due {sip.next_due.isoformat()}, "
                    f"id {sip.id[:8]}. Each installment buys gold at "
                    f"that day's price with fee/GST shown in the ledger. "
                    f"Say 'pause sip {sip.id[:8]}' or 'cancel sip "
                    f"{sip.id[:8]}' anytime.")
        return None  # a question about SIPs -> answer_question handles it
