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
        self.source = ROOT / "fixtures" / "invoice-multifile"
        parts = self.proposal["patch"].split("diff --git ")[1:]
        self.module_patches = ["diff --git " + part for part in parts]

    def model_calls(self, first_patch):
        def model(scope, prompt, *args):
            files = sorted(path.name for path in scope.iterdir())
            self.assertEqual(len(files), 1)
            self.assertIn("Iterator assertion failed", prompt)
            name = files[0]
            patch_text = first_patch if name == "pricing.py" else self.module_patches[1]
            return BenchmarkPatch(patch_text), {"model": "test"}
        return model

    def test_revision_reuses_exact_model_reproduction(self):
        revised = self.module_patches[0].replace("Negative item price", "Invalid price")
        with patch.object(worker, "propose_benchmark", side_effect=self.model_calls(revised)) as model:
            result, metadata = worker.revise_invoice(
                self.proposal, self.source, "Iterator assertion failed", "test", "http://localhost:11434/v1", None
            )
        self.assertEqual(result.reproduction_test, self.proposal["reproduction_test"])
        self.assertEqual(result.patch, revised + self.module_patches[1])
        self.assertTrue(metadata["reproduction_reused"])
        self.assertEqual(model.call_count, 2)

    def test_identical_source_retry_stops(self):
        with patch.object(worker, "propose_benchmark", side_effect=self.model_calls(self.module_patches[0])):
            with self.assertRaisesRegex(ValueError, "repeated the rejected"):
                worker.revise_invoice(self.proposal, self.source, "Iterator assertion failed", "test", "url", None)
