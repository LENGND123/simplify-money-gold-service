"""SIP lifecycle: create, due execution, catch-up, pause/resume/cancel,
ledger, failure handling and calendar edge cases."""
import unittest
from datetime import date, timedelta
from decimal import Decimal

from gold_service import GoldAssistant, GoldError, MockGoldAPI, add_period

START = date(2026, 12, 19)


class TestCalendar(unittest.TestCase):
    def test_daily_weekly(self):
        self.assertEqual(add_period(START, "daily"), START + timedelta(1))
        self.assertEqual(add_period(START, "weekly"), START + timedelta(7))

    def test_monthly_and_year_rollover(self):
        self.assertEqual(add_period(date(2026, 12, 19), "monthly"),
                         date(2027, 1, 19))

    def test_month_end_clamped(self):
        self.assertEqual(add_period(date(2027, 1, 31), "monthly"),
                         date(2027, 2, 28))
        self.assertEqual(add_period(date(2028, 1, 31), "monthly"),
                         date(2028, 2, 29))  # leap year

    def test_bad_frequency(self):
        with self.assertRaises(GoldError):
            add_period(START, "fortnightly")


class TestSIPLifecycle(unittest.TestCase):
    def setUp(self):
        self.bot = GoldAssistant(MockGoldAPI("6500.00"))

    def test_create_run_ledger_totals(self):
        sip = self.bot.create_sip(Decimal("500"), "monthly", start=START)
        executed = self.bot.run_due_sips(START)
        self.assertEqual(len(executed), 1)
        self.assertEqual(len(sip.ledger), 1)
        self.assertEqual(sip.next_due, date(2027, 1, 19))
        totals = sip.totals()
        self.assertEqual(totals["installments"], 1)
        self.assertEqual(totals["total_paid"], Decimal("500.00"))
        self.assertGreater(totals["total_grams"], 0)

    def test_not_due_yet_and_no_double_run(self):
        sip = self.bot.create_sip(Decimal("500"), "monthly", start=START)
        self.assertEqual(self.bot.run_due_sips(START - timedelta(1)), [])
        self.bot.run_due_sips(START)
        self.assertEqual(self.bot.run_due_sips(START), [])  # idempotent
        self.assertEqual(len(sip.ledger), 1)
        self.assertEqual(len(self.bot.api.executions), 1)

    def test_catch_up_missed_installments(self):
        sip = self.bot.create_sip(Decimal("100"), "weekly", start=START)
        executed = self.bot.run_due_sips(START + timedelta(days=21))
        self.assertEqual(len(executed), 4)  # days 0, 7, 14, 21
        self.assertEqual(len(sip.ledger), 4)
        keys = [e["idempotency_key"] for e in sip.ledger]
        self.assertEqual(len(set(keys)), 4)

    def test_pause_blocks_and_resume_continues(self):
        sip = self.bot.create_sip(Decimal("500"), "monthly", start=START)
        self.bot.pause_sip(sip.id)
        self.assertEqual(self.bot.run_due_sips(START + timedelta(60)), [])
        self.bot.resume_sip(sip.id)
        executed = self.bot.run_due_sips(START)
        self.assertEqual(len(executed), 1)

    def test_cancel_is_final(self):
        sip = self.bot.create_sip(Decimal("500"), "monthly", start=START)
        self.bot.cancel_sip(sip.id)
        self.assertEqual(self.bot.run_due_sips(START + timedelta(90)), [])
        with self.assertRaises(GoldError):
            self.bot.resume_sip(sip.id)
        with self.assertRaises(GoldError):
            self.bot.pause_sip(sip.id)

    def test_invalid_sip_rejected(self):
        with self.assertRaises(GoldError):
            self.bot.create_sip(Decimal("5"), "monthly", start=START)
        with self.assertRaises(GoldError):
            self.bot.create_sip(Decimal("500"), "yearly", start=START)
        with self.assertRaises(GoldError):
            self.bot.pause_sip("doesnotexist")

    def test_failed_installment_recorded_and_retried(self):
        api = MockGoldAPI("6500.00", fail_next_execute=True)
        bot = GoldAssistant(api)
        sip = bot.create_sip(Decimal("500"), "monthly", start=START)
        results = bot.run_due_sips(START)
        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(sip.next_due, START)  # not advanced
        self.assertEqual(api.executions, [])
        # Retry next run succeeds once; failed entry replaced.
        results = bot.run_due_sips(START)
        self.assertEqual(results[0]["status"], "executed")
        self.assertEqual(len(api.executions), 1)
        self.assertEqual([e["status"] for e in sip.ledger], ["executed"])

    def test_one_sip_failure_does_not_block_others(self):
        api = MockGoldAPI("6500.00", fail_next_execute=True)
        bot = GoldAssistant(api)
        bot.create_sip(Decimal("500"), "monthly", start=START)
        bot.create_sip(Decimal("300"), "monthly", start=START)
        results = bot.run_due_sips(START)
        statuses = sorted(r["status"] for r in results)
        self.assertEqual(statuses, ["executed", "failed"])


class TestSIPChatCommands(unittest.TestCase):
    def setUp(self):
        self.bot = GoldAssistant(MockGoldAPI("6500.00"))

    def test_create_via_hinglish_chat(self):
        reply = self.bot.handle("har mahine 1000 ka SIP start karo")
        self.assertIn("SIP created", reply)
        self.assertIn("monthly", reply)
        sip = next(iter(self.bot.sips.values()))
        self.assertEqual(sip.amount, Decimal("1000.00"))

    def test_create_weekly_and_daily(self):
        self.bot.handle("weekly SIP of 500 start karo")
        self.bot.handle("roz 100 ka SIP lagana hai")
        freqs = sorted(s.frequency for s in self.bot.sips.values())
        self.assertEqual(freqs, ["daily", "weekly"])

    def test_list_pause_cancel_via_chat(self):
        self.bot.handle("har mahine 1000 ka SIP start karo")
        sip = next(iter(self.bot.sips.values()))
        self.assertIn(sip.id[:8], self.bot.handle("my sips"))
        reply = self.bot.handle(f"pause sip {sip.id[:8]}")
        self.assertIn("paused", reply)
        reply = self.bot.handle(f"cancel sip {sip.id[:8]}")
        self.assertIn("cancelled", reply)
        self.assertEqual(sip.status, "cancelled")

    def test_ledger_via_chat(self):
        sip = self.bot.create_sip(Decimal("500"), "monthly",
                                  start=date.today())
        self.bot.run_due_sips(date.today())
        reply = self.bot.handle(f"sip {sip.id[:8]} ledger")
        self.assertIn("500", reply)


if __name__ == "__main__":
    unittest.main()
