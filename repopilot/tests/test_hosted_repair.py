"""Regression coverage for the hosted invoice correction path."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from repopilot.pr import patch_targets

ROOT = Path(__file__).resolve().parents[1]
MODULE = importlib.util.spec_from_file_location("hosted_worker", ROOT / "ci" / "hosted_repair.py")
worker = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(worker)


class HostedInvoiceCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.proposal = json.loads((ROOT / "examples" / "invoice-multifile-issue.json").read_text())
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Path(self.directory.name)
        (self.repo / "pricing.py").write_text("def taxable_subtotal(items):\n    return sum(items)\n")
        (self.repo / "checkout.py").write_text("def invoice_total(items, rate):\n    return sum(items) * rate\n")

    def model_response(self, user_prompt):
        self.assertIn("Iterator assertion failed", user_prompt)
        if "Change taxable_subtotal" in user_prompt:
            body = "def taxable_subtotal(items):\n    return round(sum(items), 2)"
            self.assertNotIn("def invoice_total", user_prompt)
        else:
            body = "def invoice_total(items, rate):\n    return round(sum(items) * rate, 2)"
            self.assertNotIn("def taxable_subtotal", user_prompt)
        return {"choices": [{"message": {"content": json.dumps({"replacement": body})}}]}

    def test_revision_reuses_reproduction_and_validates_both_source_edits(self):
        with patch.object(worker, "request_model_json", side_effect=lambda *args: self.model_response(args[-1])) as model:
            result, metadata = worker.revise_invoice(
                self.proposal, self.repo, "Iterator assertion failed", "test", "http://localhost:11434/v1", None
            )
        self.assertEqual(result.reproduction_test, self.proposal["reproduction_test"])
        self.assertEqual(set(patch_targets(result.patch)), {"pricing.py", "checkout.py"})
        self.assertTrue(metadata["reproduction_reused"])
        self.assertEqual(model.call_count, 1)
        self.assertIn("return round_money(subtotal + tax)", result.patch)

    def test_revision_rejects_changed_signature(self):
        response = {"choices": [{"message": {"content": '{"replacement":"def taxable_subtotal(): pass"}'}}]}
        with patch.object(worker, "request_model_json", return_value=response):
            with self.assertRaisesRegex(ValueError, "Invalid model function replacement for pricing.py"):
                worker.revise_invoice(self.proposal, self.repo, "Iterator failure", "test", "url", None)
