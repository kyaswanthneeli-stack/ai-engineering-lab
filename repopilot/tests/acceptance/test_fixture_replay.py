"""Re-run known patch bytes against the repository-owned fixture source."""
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import zipfile

from repopilot.engine import execute, VerificationError
from repopilot.hosted_cases import CASE_SUBDIRS
from repopilot.pr import patch_targets
from repopilot.sandbox import RunResult
from repopilot.spec import IssueSpec

PROJECT = Path(__file__).resolve().parents[2]
ORDINARY_SUITE = ("-m", "unittest", "discover", "-s", "tests", "-v")
INVOICE = """import unittest
from checkout import invoice_total
from pricing import taxable_subtotal

class InvoiceAcceptance(unittest.TestCase):
    def test_total_rounding(self):
        self.assertEqual(invoice_total([0.1, 0.2], 0.1), 0.33)

    def test_subtotal_rounding(self):
        self.assertEqual(taxable_subtotal([0.1, 0.2]), 0.3)

    def test_reject_negative_prices(self):
        with self.assertRaises(ValueError):
            invoice_total([10, -5], 0.1)

    def test_consumes_valid_iterator_once(self):
        self.assertEqual(invoice_total(iter([10, 5]), 0.1), 16.5)

    def test_valid_prices_still_work(self):
        self.assertEqual(invoice_total([10, 5], 0.1), 16.5)
"""


def archive_record(number):
    name = {1: "calculator-cloud-worker", 3: "hosted-invoice"}[number]
    record = json.loads((PROJECT / f"evidence/v2.3-{name}.json").read_text())
    return record.get("evidence", record)


def snapshot(number, revision, destination):
    path = CASE_SUBDIRS[number]
    data = subprocess.check_output(
        ["git", "archive", "--format=zip", revision, path], cwd=PROJECT.parent
    )
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        bundle.extractall(destination)
    return destination / path


def local_runner(work, command, *, timeout):
    # Only called with checked-in, repository-owned fixtures and known patches.
    if tuple(command[1:]) != ORDINARY_SUITE:
        raise ValueError("Expected the fixture's unittest command")
    result = subprocess.run(
        [sys.executable, "-I", "-c",
         "import sys, unittest; sys.path.insert(0, '.'); unittest.main(module=None)",
         *ORDINARY_SUITE[2:]],
        cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        timeout=timeout, check=False,
    )
    return RunResult(result.returncode, 0, result.stdout)


class FixtureReplay(unittest.TestCase):
    def replay(self, number, base, spec):
        with TemporaryDirectory() as directory:
            destination = Path(directory)
            repo = snapshot(number, base, destination)
            original = {path: (repo / path).read_bytes() for path in patch_targets(spec.patch)}
            result = execute(repo, spec, destination / "report.json", runner=local_runner)
            for path, content in original.items():
                self.assertEqual((repo / path).read_bytes(), content)
            self.assertFalse((repo / spec.test_path).exists())
        return result

    def test_calculator_archive_patch_on_current_and_archived_sources(self):
        record = archive_record(1)
        spec = IssueSpec.from_json(PROJECT / "examples/issue.json")
        self.assertEqual(hashlib.sha256(record["patch"].encode()).hexdigest(), record["patch_sha256"])
        self.assertEqual(patch_targets(record["patch"]), ["calculator.py"])
        for base in ("HEAD", record["base_sha"]):
            with self.subTest(base=base):
                report = self.replay(1, base, replace(spec, patch=record["patch"]))
                self.assertIn("AssertionError: ZeroDivisionError not raised", report["before"]["output"])
                self.assertIn("test_zero_division", report["after"]["output"])

    def test_invoice_archive_patch_on_pinned_buggy_source(self):
        record = archive_record(3)
        self.assertEqual(hashlib.sha256(record["patch"].encode()).hexdigest(), record["patch_sha256"])
        self.assertEqual(set(patch_targets(record["patch"])), {"pricing.py", "checkout.py"})
        spec = IssueSpec.from_json(PROJECT / "examples/invoice-multifile-issue.json")
        report = self.replay(3, record["base_sha"], replace(spec, patch=record["patch"], reproduction_test=INVOICE))
        self.assertIn("0.33000000000000007 != 0.33", report["before"]["output"])
        self.assertIn("0.30000000000000004 != 0.3", report["before"]["output"])
        self.assertIn("ValueError not raised", report["before"]["output"])
        self.assertIn("test_consumes_valid_iterator_once", report["after"]["output"])

    def test_bundled_invoice_patch_preserves_iterators(self):
        spec = IssueSpec.from_json(PROJECT / "examples/invoice-multifile-issue.json")
        base = archive_record(3)["base_sha"]
        report = self.replay(3, base, spec)
        self.assertIn("test_valid_one_shot_iterator", report["after"]["output"])
        independent = self.replay(3, base, replace(spec, reproduction_test=INVOICE))
        self.assertEqual(independent["after"]["exit_code"], 0)

    def test_dependency_error_is_rejected_and_preserved(self):
        spec = IssueSpec.from_json(PROJECT / "examples/issue.json")
        spec = replace(spec, reproduction_test="import missing_qa_dependency\n")
        with TemporaryDirectory() as directory:
            destination = Path(directory)
            repo = snapshot(1, "HEAD", destination)
            output = destination / "report.json"
            with self.assertRaisesRegex(VerificationError, "Import/runtime"):
                execute(repo, spec, output, runner=local_runner)
            report = json.loads(output.read_text())
        self.assertIn("ModuleNotFoundError", report["before"]["output"])
        self.assertEqual(report["failed_stage"], "reproduction_tests")
        self.assertNotIn("after", report)

    def test_after_timeout_retains_original_failure(self):
        spec = IssueSpec.from_json(PROJECT / "examples/issue.json")
        calls = 0

        def runner(work, command, *, timeout):
            nonlocal calls
            calls += 1
            if calls == 3:
                return RunResult(124, 1000, "QA simulated timeout after patch", True)
            return local_runner(work, command, timeout=timeout)

        with TemporaryDirectory() as directory:
            destination = Path(directory)
            repo = snapshot(1, "HEAD", destination)
            output = destination / "report.json"
            with self.assertRaises(VerificationError):
                execute(repo, spec, output, runner=runner)
            report = json.loads(output.read_text())
        self.assertIn("ZeroDivisionError not raised", report["before"]["output"])
        self.assertEqual(report["failed_stage"], "patched_tests")
        self.assertEqual(report["failure_category"], "setup")
        self.assertTrue(report["after"]["timed_out"])
