"""Qualify a public behavior issue, generate a fresh proposal, and retain evidence."""
import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path
import tempfile

from repopilot.engine import execute, VerificationError
from repopilot.operator_jobs import OperatorRunner, _COMMAND, checkout_archive
from repopilot.sandbox import run_tests
from repopilot.security import redact_secrets_recursive
from repopilot.spec import IssueSpec
from repopilot.structured_proposal import propose_ollama
from repopilot.test_evidence import check_reproduction_evidence

KEY = ("python-hyper", "uritemplate", 169)
REVISION = "8e46228e5a1ad3f688b21c6b3917d15dd0f7c581"
ISSUE_URL = "https://github.com/python-hyper/uritemplate/issues/169"
# Derived from the issue and RFC 6570 §3.1. This test and its output are not sent to the model.
ORACLE = """import unittest
from uritemplate import expand


class LiteralEncodingQualification(unittest.TestCase):
    def test_unicode_literal_with_expression(self):
        self.assertEqual(expand('/caf\u00e9/{name}', name='tea'), '/caf%C3%A9/tea')

    def test_literal_without_expression(self):
        self.assertEqual(expand('/caf\u00e9'), '/caf%C3%A9')

    def test_preserve_existing_percent_triplet(self):
        self.assertEqual(expand('/caf%C3%A9/{name}', name='tea'), '/caf%C3%A9/tea')
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--transport", choices=("legacy", "structured"), required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    record = {"issue_url": ISSUE_URL, "base_sha": REVISION, "transport": args.transport,
              "stage": "qualification"}

    def save():
        (args.output / "external-run.json").write_text(
            json.dumps(redact_secrets_recursive(record), indent=2) + "\n", encoding="utf-8")

    try:
        with tempfile.TemporaryDirectory(prefix="repopilot-qualification-") as directory:
            src = Path(directory) / "source"
            checkout_archive(*KEY[:2], REVISION, src)
            baseline = run_tests(src, _COMMAND, output_limit=100_000, source_layout=True)
            test = src / "tests/test_operator_qualification.py"
            if test.exists():
                raise ValueError("Independent qualification test path is already occupied")
            test.write_text(ORACLE, encoding="utf-8")
            try:
                before = run_tests(src, _COMMAND, output_limit=100_000, source_layout=True)
            finally:
                test.unlink()
            record["qualification"] = {"baseline": asdict(baseline), "before": asdict(before),
                                       "test": ORACLE}
            check_reproduction_evidence(baseline, before, module="test_operator_qualification")
            record["stage"] = "repair"
            save()

            options = {"proposer": propose_ollama} if args.transport == "structured" else {}
            handler = OperatorRunner({KEY: REVISION}, **options)
            record["repair"] = handler({"repo": "/".join(KEY[:2]), "issue_number": KEY[2], "issue_url": ISSUE_URL},
                                       lambda **fields: print(fields["stage"], flush=True), lambda: False)
            save()
            if record["repair"]["outcome"] != "verified_in_sandbox":
                print(record["repair"]["error"], flush=True)
                return

            spec = IssueSpec.from_dict(record["repair"]["proposal"])
            separate = replace(spec, test_path="tests/test_operator_qualification.py", reproduction_test=ORACLE)
            independent = args.output / "qualification-after.json"
            record["stage"] = "independent_regression"
            try:
                execute(src, separate, independent, runner=handler.sandbox)
            except VerificationError:
                record["independent_regression"] = json.loads(independent.read_bytes())
                record["outcome"] = "independent_regression_failed"
            else:
                record["independent_regression"] = json.loads(independent.read_bytes())
                record["outcome"] = "verified_with_qualification"
    except Exception as exc:
        record["qualification_or_worker_error"] = f"{type(exc).__name__}: {exc}"[:400]
        raise
    finally:
        save()


if __name__ == "__main__":
    main()
