"""Compare an operator download with the raw GitHub Actions result."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path

from repopilot.hosted_cases import CASE_BASES, RUNNER_REPO
from repopilot.integrity import proposal_digest
from repopilot.pr import patch_targets
from repopilot.spec import IssueSpec
from repopilot.test_evidence import check_verification_report, reproduction_module


def verify_download(browser: dict, worker_bytes: bytes, patch_bytes: bytes) -> dict:
    worker = json.loads(worker_bytes)
    if not isinstance(worker, dict) or not isinstance(browser, dict):
        raise ValueError("Expected JSON objects for the report and artifact")
    evidence = browser.get("evidence")
    if (browser.get("status") != "completed" or browser.get("outcome") != "verified_in_sandbox"
            or not isinstance(evidence, dict) or worker.get("outcome") != "verified_in_sandbox"
            or worker.get("model_generated_proposal") is not True):
        raise ValueError("The download does not record a verified model repair")

    try:
        run_id = browser["workflow_run_id"]
        if type(run_id) is not int or run_id <= 0:
            raise ValueError("Missing GitHub Actions run ID")
        worker_sha = sha256(worker_bytes).hexdigest()
        wrapper = {"workflow_run_id": run_id,
                   "workflow_url": f"https://github.com/{RUNNER_REPO}/actions/runs/{run_id}",
                   "worker_report_sha256": worker_sha}
        if evidence != {**worker, **wrapper} or browser.get("workflow_url") != wrapper["workflow_url"]:
            raise ValueError("Browser report does not match the downloaded worker artifact")
        if (worker["target_repo"] != RUNNER_REPO or worker["issue_number"] != 3
                or worker["base_sha"] != CASE_BASES[3] or browser["base_sha"] != CASE_BASES[3]
                or browser["job_id"] != worker["job_id"] or browser["issue_number"] != 3
                or browser["issue_url"] != f"https://github.com/{RUNNER_REPO}/issues/3"):
            raise ValueError("Report does not match the pinned invoice issue")
        if (patch_bytes != worker["patch"].encode("utf-8") or browser["patch"] != worker["patch"]
                or sha256(patch_bytes).hexdigest() != worker["patch_sha256"]):
            raise ValueError("Exact patch download or checksum does not match")
        spec = IssueSpec.from_dict(worker["proposal"])
        if spec.patch != worker["patch"] or set(patch_targets(spec.patch)) != {"checkout.py", "pricing.py"}:
            raise ValueError("Invoice proposal must match the exact two-file patch")
        verification = worker["verification_report"]
        regression = worker["independent_regression"]
        if (verification["proposal_sha256"] != proposal_digest(spec)
                or not all(report.get("patch_sha256") == worker["patch_sha256"] for report in (verification, regression))
                or any(verification[key] != worker[summary] for key, summary in
                       (("baseline", "baseline"), ("before", "before_tests"), ("after", "after_tests")))):
            raise ValueError("Tests are not bound to the same proposal and patch")
        for report in (verification, regression):
            check_verification_report(report, module=reproduction_module(spec.test_path))
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Missing or malformed hosted evidence fields") from exc
    return {"workflow_run_id": run_id, "base_sha": worker["base_sha"],
            "patch_sha256": worker["patch_sha256"], "worker_report_sha256": worker_sha}


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("worker", type=Path)
    parser.add_argument("patch", type=Path)
    args = parser.parse_args()
    try:
        result = verify_download(json.loads(args.report.read_bytes()), args.worker.read_bytes(), args.patch.read_bytes())
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
