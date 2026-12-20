"""Conversation quality: advice boundary, no purchase push, off-topic."""
import unittest

from gold_service import GoldAssistant, MockGoldAPI


class TestConversation(unittest.TestCase):
    def setUp(self):
        self.bot = GoldAssistant(MockGoldAPI("6500.00"))

    def test_price_question_answered_without_purchase_push(self):
        reply = self.bot.handle("gold ka price kitna hai?")
        self.assertIn("6500", reply)
        self.assertNotIn("CONFIRM", reply)
        self.assertIsNone(self.bot.pending_quote)
        self.assertEqual(self.bot.api.executions, [])

    def test_advice_boundary(self):
        for q in ("should I buy gold?", "kya mujhe gold lena chahiye?",
                  "is gold a good investment?", "gold lena sahi rahega?"):
            reply = self.bot.handle(q)
            self.assertIn("can't tell you", reply, q)
            self.assertIsNone(self.bot.pending_quote, q)
        self.assertEqual(self.bot.api.executions, [])

    def test_risk_and_safety_honest(self):
        reply = self.bot.handle("is digital gold safe?")
        self.assertIn("not guaranteed", reply)

    def test_charges_explained(self):
        reply = self.bot.handle("gold kharidne me kitna charge katega?")
        self.assertIn("GST", reply)
        self.assertIn("fee", reply.lower())

    def test_purity_explained(self):
        reply = self.bot.handle("digital gold kitne karat ka hota hai?")
        self.assertIn("24 karat", reply)

    def test_sip_explained_without_creating_one(self):
        reply = self.bot.handle("gold SIP kya hota hai?")
        self.assertIn("fixed rupee amount", reply)
        self.assertEqual(self.bot.sips, {})

    def test_off_topic_redirected(self):
        reply = self.bot.handle("what is the weather today?")
        self.assertIn("only help with digital gold", reply)
        reply = self.bot.handle("book me a flight to Delhi")
        self.assertIn("only help with digital gold", reply)

    def test_greeting_and_empty(self):
        self.assertIn("Ask me", self.bot.handle("hi"))
        self.assertIn("Ask me", self.bot.handle(""))
        self.assertIn("Ask me", self.bot.handle("   "))

    def test_questions_never_execute(self):
        for q in ("gold price?", "charges?", "safe hai kya?",
                  "sip kya hai?", "24 karat?"):
            self.bot.handle(q)
        self.assertEqual(self.bot.api.executions, [])
        self.assertIsNone(self.bot.pending_quote)


if __name__ == "__main__":
    unittest.main()
