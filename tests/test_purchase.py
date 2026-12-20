"""Purchase flow: quoting, exact money, confirmation, idempotency,
expiry, cancellation, mid-flow changes and graceful failure."""
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from gold_service import (GoldAssistant, GoldError, IdempotencyConflict,
                          MockGoldAPI)


class FakeClock:
    def __init__(self):
        self.now = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class TestQuoting(unittest.TestCase):
    def setUp(self):
        self.api = MockGoldAPI("6500.00")
        self.bot = GoldAssistant(self.api)

    def test_missing_amount_asks(self):
        self.assertIn("How much", self.bot.handle("gold lena hai"))
        reply = self.bot.handle("500")
        self.assertIn("500.00", reply)  # follow-up amount accepted

    def test_zero_negative_below_min_above_max_rejected(self):
        self.assertIn("more than zero", self.bot.handle("buy 0 gold"))
        self.assertIn("more than zero", self.bot.handle("buy -500 gold"))
        self.assertIn("Minimum", self.bot.handle("buy 5 gold"))
        self.assertIn("Maximum", self.bot.handle("buy 10000000 gold"))
        self.assertEqual(self.api.executions, [])

    def test_minimum_boundary_ok(self):
        reply = self.bot.handle("10 ka gold lena hai")
        self.assertIn("10.00", reply)

    def test_quote_breakdown_sums_exactly_to_total(self):
        for amount in ("10", "100", "999.99", "5000", "123456.78"):
            q = self.api.quote(Decimal(amount))
            self.assertEqual(q.gold_value + q.fee + q.gst, q.amount)
            self.assertEqual(q.amount, Decimal(amount))
            self.assertGreater(q.grams, 0)

    def test_no_float_drift(self):
        q = self.api.quote(Decimal("0.1") * 3 + Decimal("1000"))
        self.assertEqual(q.amount, Decimal("1000.3"))

    def test_quote_request_is_not_an_order(self):
        reply = self.bot.handle("5000 me kitna gold milega?")
        self.assertIn("5000.00", reply)
        self.assertEqual(self.api.executions, [])  # nothing bought yet


class TestConfirmExecute(unittest.TestCase):
    def setUp(self):
        self.api = MockGoldAPI("6500.00")
        self.bot = GoldAssistant(self.api)

    def test_quote_then_confirm_charges_exactly_quoted(self):
        self.bot.handle("5000 ka gold lena hai")
        quoted = self.bot.pending_quote.amount
        done = self.bot.handle("confirm", idempotency_key="k1")
        self.assertIn("Done", done)
        self.assertEqual(len(self.api.executions), 1)
        self.assertEqual(self.api.executions[0].amount, quoted)
        self.assertEqual(quoted, Decimal("5000.00"))

    def test_hinglish_confirm(self):
        self.bot.handle("1000 ka sona lena hai")
        self.assertIn("Done", self.bot.handle("haan", idempotency_key="k"))
        self.assertEqual(len(self.api.executions), 1)

    def test_confirm_without_quote_does_nothing(self):
        reply = self.bot.handle("confirm", idempotency_key="k")
        self.assertIn("Nothing to confirm", reply)
        self.assertEqual(self.api.executions, [])

    def test_mid_flow_change_requotes_and_charges_new_amount(self):
        self.bot.handle("5000 ka gold lena hai")
        reply = self.bot.handle("actually make it 2000")
        self.assertIn("2000.00", reply)
        self.bot.handle("confirm", idempotency_key="k")
        self.assertEqual(self.api.executions[0].amount, Decimal("2000.00"))

    def test_cancel_charges_nothing(self):
        self.bot.handle("5000 ka gold lena hai")
        reply = self.bot.handle("cancel")
        self.assertIn("nothing was charged", reply.lower())
        self.assertIn("Nothing to confirm",
                      self.bot.handle("confirm", idempotency_key="k"))
        self.assertEqual(self.api.executions, [])


class TestIdempotency(unittest.TestCase):
    def test_same_key_executes_once(self):
        api = MockGoldAPI()
        quote = api.quote(Decimal("1000"))
        first = api.execute(quote, "same-key")
        second = api.execute(quote, "same-key")
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(api.executions), 1)

    def test_double_confirm_same_key_charges_once(self):
        bot = GoldAssistant(MockGoldAPI())
        bot.handle("1000 ka gold lena hai")
        bot.handle("confirm", idempotency_key="dup")
        reply = bot.handle("confirm", idempotency_key="dup")
        self.assertIn("Already done", reply)
        self.assertEqual(len(bot.api.executions), 1)

    def test_key_reused_for_different_quote_is_conflict(self):
        api = MockGoldAPI()
        api.execute(api.quote(Decimal("1000")), "key")
        with self.assertRaises(IdempotencyConflict):
            api.execute(api.quote(Decimal("2000")), "key")
        self.assertEqual(len(api.executions), 1)


class TestExpiryAndFailure(unittest.TestCase):
    def test_expired_quote_never_executes_at_stale_price(self):
        clock = FakeClock()
        bot = GoldAssistant(MockGoldAPI(), clock=clock)
        bot.handle("1000 ka gold lena hai")
        clock.advance(10_000)  # way past TTL
        reply = bot.handle("confirm", idempotency_key="k")
        self.assertIn("expired", reply)
        self.assertEqual(bot.api.executions, [])  # not executed
        self.assertIsNotNone(bot.pending_quote)   # fresh quote offered
        done = bot.handle("confirm", idempotency_key="k")
        self.assertIn("Done", done)
        self.assertEqual(len(bot.api.executions), 1)

    def test_price_fetch_failure_quotes_nothing(self):
        bot = GoldAssistant(MockGoldAPI(fail_next_quote=True))
        reply = bot.handle("1000 ka gold lena hai")
        self.assertIn("haven't quoted or charged", reply)
        self.assertIsNone(bot.pending_quote)
        self.assertEqual(bot.api.executions, [])

    def test_execute_failure_charges_nothing_and_retry_is_safe(self):
        bot = GoldAssistant(MockGoldAPI(fail_next_execute=True))
        bot.handle("1000 ka gold lena hai")
        reply = bot.handle("confirm", idempotency_key="retry-key")
        self.assertIn("Nothing was charged", reply)
        self.assertEqual(bot.api.executions, [])
        # Same key retry succeeds exactly once.
        done = bot.handle("confirm", idempotency_key="retry-key")
        self.assertIn("Done", done)
        bot.handle("confirm", idempotency_key="retry-key")
        self.assertEqual(len(bot.api.executions), 1)

    def test_audit_log_traces_flow(self):
        bot = GoldAssistant(MockGoldAPI())
        bot.handle("1000 ka gold lena hai")
        bot.handle("confirm", idempotency_key="k")
        events = [e["event"] for e in bot.audit_log]
        self.assertIn("quoted", events)
        self.assertIn("executed", events)
        self.assertTrue(all("trace_id" in e for e in bot.audit_log))


if __name__ == "__main__":
    unittest.main()
