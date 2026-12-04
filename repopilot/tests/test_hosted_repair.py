"""Regression coverage for the hosted invoice correction path."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from repopilot.benchmark_planner import BenchmarkPatch

ROOT = Path(__file__).resolve().parents[1]
MODULE = importlib.util.spec_from_file_location("hosted_worker", ROOT / "ci" / "hosted_repair.py")
worker = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(worker)


class HostedInvoiceCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.proposal = json.loads((ROOT / "examples" / "invoice-multifile-issue.json").read_text())

    def test_revision_reuses_exact_model_reproduction(self):
        revised_patch = self.proposal["patch"].replace("Negative item price", "Invalid price")
        with patch.object(worker, "propose_benchmark",
                          return_value=(BenchmarkPatch(revised_patch), {"model": "test"})) as model:
            result, metadata = worker.revise_invoice(
                self.proposal, ROOT, "Iterator assertion failed", "test", "http://localhost:11434/v1", None
            )
        self.assertEqual(result.reproduction_test, self.proposal["reproduction_test"])
        self.assertEqual(result.patch, revised_patch)
        self.assertTrue(metadata["reproduction_reused"])
        self.assertIn("Iterator assertion failed", model.call_args.args[1])
        self.assertIn(self.proposal["patch"], model.call_args.args[1])

    def test_identical_source_retry_stops(self):
        with patch.object(worker, "propose_benchmark",
                          return_value=(BenchmarkPatch(self.proposal["patch"]), {})):
            with self.assertRaisesRegex(ValueError, "repeated the rejected"):
                worker.revise_invoice(self.proposal, ROOT, "Iterator failure", "test", "url", None)
