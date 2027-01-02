"""
Fast tests: no Ollama, no vector DB.

    python -m unittest discover tests
"""
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import agent
import extract
import ingest
import tools

SAMPLES = os.path.join(ROOT, "sample_data")


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.text = ingest.read_txt(os.path.join(SAMPLES, "invoice_1042.txt"))

    def test_sample_folder(self):
        invoices = extract.extract_folder(SAMPLES, use_llm=False)
        # the email and contract must not be picked up as invoices
        self.assertEqual([i["invoice_number"] for i in invoices], ["1042", "1055"])
        self.assertEqual([i["total"] for i in invoices], [4788.0, 1323.0])
        self.assertEqual([i["issues"] for i in invoices], [[], []])

    def test_wrong_total_is_flagged(self):
        inv = extract.extract_invoice(self.text.replace("$4,788.00", "$4,800.00"), use_llm=False)
        self.assertEqual(inv["issues"], ["subtotal + tax = 4788.00, total says 4800.00"])

    def test_wrong_due_date_is_flagged(self):
        inv = extract.extract_invoice(self.text.replace("Due Date: 2026-09-13", "Due Date: 2026-09-20"), use_llm=False)
        self.assertEqual(len(inv["issues"]), 1)
        self.assertIn("imply due 2026-09-13", inv["issues"][0])

    def test_messy_llm_values_are_coerced(self):
        raw = json.dumps({
            "invoice_number": 77, "total": "$1,050.00", "subtotal": 1000, "tax": "50",
            "due_date": "null", "line_items": ["junk", {"description": "Desk", "amount": "1,000.00"}],
        })
        with mock.patch("agent.call_ollama", return_value=raw):
            inv = extract.extract_invoice("unfamiliar layout")
        self.assertEqual(inv["method"], "llm")
        self.assertEqual((inv["invoice_number"], inv["total"]), ("77", 1050.0))
        self.assertEqual(len(inv["line_items"]), 1)
        self.assertEqual(inv["issues"], ["missing due_date"])

    def test_ambiguous_number_is_left_missing(self):
        self.assertIsNone(extract._to_number("1.234,56"))

    def test_llm_unavailable_keeps_rule_result(self):
        with mock.patch("agent.call_ollama", return_value="__NO_LLM__"):
            inv = extract.extract_invoice("unfamiliar layout")
        self.assertEqual(inv["method"], "rules")
        self.assertIn("missing total", inv["issues"])


class RoutingTests(unittest.TestCase):
    def test_keyword_match_skips_llm(self):
        with mock.patch("agent.call_ollama") as llm:
            plan = agent.route_query("Which invoices are overdue?")
        llm.assert_not_called()
        self.assertTrue(plan["use_quickbooks"])
        self.assertFalse(plan["use_email"])

    def test_llm_decides_when_no_keyword_matches(self):
        with mock.patch("agent.call_ollama", return_value='{"use_quickbooks": false, "use_email": true}'):
            plan = agent.route_query("Any news from Apex?")
        self.assertEqual(plan, {"use_docs": True, "use_quickbooks": False, "use_email": True})

    def test_llm_unavailable_falls_back_to_docs(self):
        with mock.patch("agent.call_ollama", return_value="__NO_LLM__"):
            plan = agent.route_query("When does the contract renew?")
        self.assertEqual(plan, {"use_docs": True, "use_quickbooks": False, "use_email": False})

    def test_answer_returns_context_without_llm(self):
        with mock.patch("agent.call_ollama", return_value="__NO_LLM__"), \
                mock.patch("agent.search_docs", return_value=[]):
            result = agent.answer("Which invoices are overdue?")
        self.assertIn("ollama pull", result["answer"])
        self.assertIn("1042", result["answer"])


class ToolsTests(unittest.TestCase):
    def test_overdue_excludes_paid(self):
        self.assertEqual([i["Id"] for i in tools.get_overdue_invoices()], ["1042"])

    def test_email_search(self):
        self.assertEqual(len(tools.search_emails("What did Apex say about invoice 1042?")), 2)
        self.assertEqual(tools.search_emails("Who asked for an extension?")[0]["date"], "2026-09-06")
        self.assertEqual(tools.search_emails("Any email about penguins?"), [])

    def test_latest_emails_are_newest_first(self):
        dates = [e["date"] for e in tools.search_emails("show me my latest emails")]
        self.assertEqual(dates, ["2026-09-06", "2026-09-05"])


class ChunkTests(unittest.TestCase):
    def test_chunks_overlap(self):
        text = "".join(chr(97 + i % 26) for i in range(1000))
        chunks = ingest.chunk_text(text, size=800, overlap=120)
        self.assertEqual(chunks, [text[:800], text[680:]])

    def test_blank_text_has_no_chunks(self):
        self.assertEqual(ingest.chunk_text("  \n "), [])


if __name__ == "__main__":
    unittest.main()
