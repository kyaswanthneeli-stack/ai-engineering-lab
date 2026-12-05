"""Exercise the release evidence comparison using archived real unittest logs."""
from hashlib import sha256
import json
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[1]
verify_download = runpy.run_path(str(ROOT / "ci" / "check_hosted_download.py"))["verify_download"]


class HostedDownloadTests(unittest.TestCase):
    def setUp(self):
        self.report = json.loads((ROOT / "evidence" / "v2.3-hosted-invoice.json").read_bytes())
        self.worker = self.report["evidence"].copy()
        self.wrapper = {key: self.worker.pop(key) for key in ("workflow_run_id", "workflow_url")}
        self.patch = self.worker["patch"].encode()
        for stage in ("verification_report", "independent_regression"):
            self.worker[stage]["patch_sha256"] = self.worker["patch_sha256"]

    def bundle(self):
        worker_bytes = json.dumps(self.worker).encode()
        self.report["evidence"] = {**self.worker, **self.wrapper,
                                   "worker_report_sha256": sha256(worker_bytes).hexdigest()}
        return worker_bytes

    def test_report_and_worker_bind_the_same_patch_and_complete_test_inventories(self):
        result = verify_download(self.report, self.bundle(), self.patch)
        self.assertEqual(result["patch_sha256"], sha256(self.patch).hexdigest())

    def test_rejects_tampered_patch_or_worker(self):
        worker = self.bundle()
        with self.assertRaisesRegex(ValueError, "patch download"):
            verify_download(self.report, worker, self.patch + b"\n")
        with self.assertRaisesRegex(ValueError, "worker artifact"):
            verify_download(self.report, worker + b"\n", self.patch)

    def test_rejects_independent_results_for_different_patch(self):
        self.worker["independent_regression"]["patch_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "same proposal and patch"):
            verify_download(self.report, self.bundle(), self.patch)


    def test_rejects_verified_report_for_a_different_source_revision(self):
        self.worker["verification_report"]["base_sha"] = "0" * 40
        with self.assertRaisesRegex(ValueError, "original issue, tests and patch"):
            verify_download(self.report, self.bundle(), self.patch)

    def test_rejects_legacy_totals_when_full_verification_is_missing(self):
        self.worker.pop("verification_report")
        with self.assertRaisesRegex(ValueError, "Missing or malformed verified worker evidence"):
            verify_download(self.report, self.bundle(), self.patch)
