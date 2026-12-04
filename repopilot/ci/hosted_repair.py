"""Run one allowlisted issue and package report evidence for the hosted UI."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from repopilot.checkout import pinned_checkout
from repopilot.checkout_scope import resolve_repo_subdir
from repopilot.engine import execute, VerificationError
from repopilot.pipeline import run_issue
from repopilot.pr import patch_targets
from repopilot.security import redact_secrets, redact_secrets_recursive
from repopilot.spec import IssueSpec
from repopilot.test_evidence import check_verification_report

CASES = {"1": "calculator-buggy", "3": "invoice-multifile"}
TARGET_REPO = "kyaswanthneeli-stack/ai-engineering-lab"


def read_record(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def validate_invoice(repo: Path, proposal: dict, output: Path) -> dict:
    """Run independently authored acceptance tests on the exact same diff."""
    if set(patch_targets(proposal["patch"])) != {"pricing.py", "checkout.py"}:
        raise ValueError("Invoice repair must change both pricing.py and checkout.py")
    reference = read_record(Path("examples/invoice-multifile-issue.json"))
    spec = replace(IssueSpec.from_dict(proposal), reproduction_test=reference["reproduction_test"])
    try:
        return execute(repo, spec, output)
    except VerificationError:
        return read_record(output)


def repair() -> tuple[dict, dict, dict]:
    report_dir = Path(".runs/cloud-run")
    stage = "provider_setup"
    try:
        if os.environ["REPOPILOT_MODEL"].startswith("gemini-") and not os.getenv("REPOPILOT_API_KEY"):
            raise ValueError("Missing free-tier Gemini key in Actions secrets")
        stage = "checkout"
        issue = os.environ["ISSUE_NUMBER"]
        issue_url = f"https://github.com/{TARGET_REPO}/issues/{issue}"
        with tempfile.TemporaryDirectory(prefix="repopilot-hosted-") as directory:
            checkout = pinned_checkout(issue_url, os.environ["BASE_SHA"], Path(directory) / "repo")
            repo = resolve_repo_subdir(checkout, "repopilot/fixtures/" + CASES[issue])
            stage = "pipeline"
            report = run_issue(repo, issue_url, report_dir, base_sha=os.environ["BASE_SHA"])
            proposal = read_record(report_dir / "proposal.json")
            if report.get("outcome") != "verified_in_sandbox":
                return report, proposal, {}
            stage = "independent_invoice_regression"
            regression = validate_invoice(repo, proposal, report_dir / "invoice-regression.json") if issue == "3" else {}
            return report, proposal, regression
    except (OSError, ValueError, RuntimeError) as exc:
        report = read_record(report_dir / "run.json")
        report.update(
            outcome="failed", failed_stage=stage,
            failure_category="candidate" if stage == "independent_invoice_regression" else "setup",
            error=redact_secrets(str(exc))[:300] if isinstance(exc, ValueError) else type(exc).__name__,
        )
        return report, read_record(report_dir / "proposal.json"), {}


def package(report: dict, proposal: dict, regression: dict) -> bool:
    patch = proposal.get("patch", "")
    verified = False
    try:
        check_verification_report(report)
        if os.environ["ISSUE_NUMBER"] == "3":
            check_verification_report(regression)
        verified = bool(patch) and redact_secrets(patch) == patch and report.get("model_generated_proposal") is True
    except ValueError:
        pass
    safe_patch = redact_secrets(patch)
    if safe_patch != patch:
        safe_patch = ""
        report.update(failed_stage="artifact_sanitization", failure_category="candidate",
                      error="Patch contains credential-like text and was withheld")
    result = redact_secrets_recursive({
        "job_id": os.environ["JOB_ID"], "base_sha": os.environ["BASE_SHA"],
        "target_repo": os.environ["TARGET_REPO"], "issue_number": int(os.environ["ISSUE_NUMBER"]),
        "model": os.environ["REPOPILOT_MODEL"],
        "model_generated_proposal": report.get("model_generated_proposal", False),
        "outcome": "verified_in_sandbox" if verified else "failed_verification",
        "failed_stage": report.get("failed_stage") or ("independent_invoice_regression" if regression and not verified else ""),
        "failure_category": report.get("failure_category") or (regression.get("failure_category", "") if not verified else ""),
        "error": report.get("error") or (regression.get("error", "") if not verified else ""),
        "baseline": report.get("baseline", {}), "before_tests": report.get("before", {}),
        "after_tests": report.get("after", {}), "independent_regression": regression,
        "context_files": report.get("model_metadata", {}).get("context_files", []),
        "patch": safe_patch, "patch_sha256": hashlib.sha256(safe_patch.encode()).hexdigest(),
        "proposal": proposal if safe_patch else {}, "verification_report": report,
    })
    output = Path(".runs/cloud-evidence") / f"repopilot-result-{result['job_id']}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("Verified real model repair:", verified)
    return verified


if __name__ == "__main__":
    if "--fallback" in sys.argv:
        if not Path(".runs/cloud-evidence").exists():
            stage = ("docker_setup" if os.getenv("DOCKER_OUTCOME") == "failure"
                     else "provider_setup" if os.getenv("MODEL_OUTCOME") == "failure" else "worker_setup")
            package({"failed_stage": stage, "failure_category": "setup",
                     "error": "GitHub Actions could not prepare the worker. Review the workflow steps."}, {}, {})
    else:
        if not package(*repair()):
            raise SystemExit(1)
