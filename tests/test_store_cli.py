"""Persistence round-trip and CLI smoke tests."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from decimal import Decimal
from pathlib import Path

import cli
from gold_service import GoldAssistant, MockGoldAPI
from store import load_state, save_state


class TestStore(unittest.TestCase):
    def test_round_trip_preserves_sips_ledger_executions(self):
        bot = GoldAssistant(MockGoldAPI("6500.00"))
        bot.handle("1000 ka gold lena hai")
        bot.handle("confirm", idempotency_key="k1")
        sip = bot.create_sip(Decimal("500"), "monthly", start=date.today())
        bot.run_due_sips(date.today())

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            save_state(bot, path)
            loaded = load_state(path)

        self.assertEqual(len(loaded.api.executions), 2)
        loaded_sip = loaded.sips[sip.id]
        self.assertEqual(loaded_sip.amount, Decimal("500.00"))
        self.assertEqual(len(loaded_sip.ledger), 1)
        self.assertEqual(loaded_sip.totals()["total_paid"],
                         Decimal("500.00"))
        # Idempotency survives restart: replaying k1 charges nothing new.
        quote = loaded.api.quote(Decimal("1000"))
        with self.assertRaises(Exception):
            loaded.api.execute(quote, "k1")  # different quote, same key
        self.assertEqual(len(loaded.api.executions), 2)

    def test_missing_file_gives_fresh_assistant(self):
        loaded = load_state("/nonexistent/definitely/missing.json")
        self.assertEqual(loaded.sips, {})


class TestCLI(unittest.TestCase):
    def test_demo_runs(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main(["--demo"])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("Done. Bought", text)
        self.assertIn("SIP created", text)

    def test_run_due_with_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "state.json")
            bot = GoldAssistant(MockGoldAPI())
            bot.create_sip(Decimal("500"), "monthly",
                           start=date(2026, 12, 19))
            save_state(bot, path)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli.main(["--store", path, "--run-due", "2027-02-19"])
            self.assertEqual(rc, 0)
            self.assertIn("3 installment", out.getvalue())  # Dec, Jan, Feb
            loaded = load_state(path)
            sip = next(iter(loaded.sips.values()))
            self.assertEqual(sip.totals()["installments"], 3)


if __name__ == "__main__":
    unittest.main()
