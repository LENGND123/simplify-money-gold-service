"""Amount parsing: English, Hinglish, Indian formats, non-amounts."""
import unittest
from decimal import Decimal

from gold_service import parse_amount


class TestNumericParsing(unittest.TestCase):
    def test_plain_and_currency(self):
        self.assertEqual(parse_amount("buy gold for 5000"), Decimal("5000"))
        self.assertEqual(parse_amount("5000 ka gold lena hai"), Decimal("5000"))
        self.assertEqual(parse_amount("₹1,000 ka sona"), Decimal("1000"))
        self.assertEqual(parse_amount("Rs 500.50"), Decimal("500.50"))
        self.assertEqual(parse_amount("rs.250"), Decimal("250"))

    def test_indian_grouping(self):
        self.assertEqual(parse_amount("1,00,000 ka gold"), Decimal("100000"))
        self.assertEqual(parse_amount("10,00,000"), Decimal("1000000"))

    def test_multipliers(self):
        self.assertEqual(parse_amount("1.5k"), Decimal("1500"))
        self.assertEqual(parse_amount("2 hazaar ka sona"), Decimal("2000"))
        self.assertEqual(parse_amount("1.5 lakh"), Decimal("150000"))
        self.assertEqual(parse_amount("2 crore"), Decimal("20000000"))
        self.assertEqual(parse_amount("5 lac"), Decimal("500000"))

    def test_negative_and_zero_returned_for_caller_to_reject(self):
        self.assertEqual(parse_amount("buy -500 gold"), Decimal("-500"))
        self.assertEqual(parse_amount("buy 0 gold"), Decimal("0"))


class TestHinglishWordParsing(unittest.TestCase):
    def test_word_amounts(self):
        self.assertEqual(parse_amount("do hazaar ka gold"), Decimal("2000"))
        self.assertEqual(parse_amount("paanch sau"), Decimal("500"))
        self.assertEqual(parse_amount("ek lakh ka sona"), Decimal("100000"))
        self.assertEqual(parse_amount("dus hazaar"), Decimal("10000"))
        self.assertEqual(parse_amount("do hazaar paanch sau"), Decimal("2500"))
        self.assertEqual(parse_amount("pachaas hazaar"), Decimal("50000"))
        self.assertEqual(parse_amount("hazaar ka gold lena hai"),
                         Decimal("1000"))

    def test_ordinary_sentences_are_not_amounts(self):
        # "do" is a number word (2) but also an English verb.
        self.assertIsNone(parse_amount("do you sell gold?"))
        self.assertIsNone(parse_amount("gold lena hai"))
        self.assertIsNone(parse_amount(""))
        self.assertIsNone(parse_amount("namaste"))


class TestNonAmountNumbers(unittest.TestCase):
    def test_purity_and_weight_ignored(self):
        self.assertIsNone(parse_amount("24 karat gold hai kya?"))
        self.assertIsNone(parse_amount("10 gram gold lena hai"))
        self.assertIsNone(parse_amount("gold 5 percent badha kya?"))

    def test_amount_alongside_purity(self):
        self.assertEqual(
            parse_amount("5000 ka 24 karat gold lena hai"), Decimal("5000"))


if __name__ == "__main__":
    unittest.main()
