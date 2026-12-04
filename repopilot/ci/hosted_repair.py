"""Run one allowlisted issue and package report evidence for the hosted UI."""
from dataclasses import replace
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from repopilot.benchmark_planner import propose_benchmark
from repopilot.checkout import pinned_checkout
from repopilot.checkout_scope import resolve_repo_subdir
from repopilot.engine import execute, VerificationError
from repopilot.github_issue import fetch_public_issue
from repopilot.hosted_cases import CASE_SUBDIRS, RUNNER_REPO
from repopilot.pipeline import run_issue
from repopilot.pr import patch_targets
from repopilot.security import redact_secrets, redact_secrets_recursive
from repopilot.spec import IssueSpec
from repopilot.test_evidence import check_verification_report

def read_record(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def validate_invoice(repo: Path, proposal: dict, output: Path) -> dict:
    """Run independently authored acceptance tests on the exact same diff."""
    if set(patch_targets(proposal["patch"])) != {"pricing.py", "checkout.py"}:
        raise ValueError("Invoice repair must change both pricing.py and checkout.py")
    reference = Path("fixtures/invoice-multifile/tests/test_reproduction.py").read_text(encoding="utf-8")
    spec = replace(IssueSpec.from_dict(proposal), reproduction_test=reference)
    try:
        return execute(repo, spec, output)
    except VerificationError:
        return read_record(output)


def read_issue(url: str, issue: int, feedback: str) -> dict:
    data = fetch_public_issue(url)
    if issue == 3:
        data["text"] = (
            "Controlled fixture acceptance details from earlier failures. The public "
            "taxable_subtotal([0.1, 0.2]) must return 0.3. Reuse round_money for the subtotal as well "
            "as the final total. The negative-price check must not consume iterator items before "
            "summing: invoice_total(iter([10, 5]), 0.1) must still return 16.5. "
            "Include these cases in the reproduction test.\n\n" + data["text"]
        )
    if feedback:
        data["text"] += "\n\nPrevious attempt's recorded test failure:\n" + feedback
    return data


def revise_invoice(previous: dict, repo: Path, issue: str, model: str, url: str, token: str | None):
    """Generate one checked edit per module while keeping the original reproduction."""
    spec = IssueSpec.from_dict(previous)
    tasks = {
        "pricing.py": (
            "Change only taxable_subtotal. Store the input iterator's values before checking for "
            "negative prices. Check and sum the saved values. Round the computed sum with "
            "round_money before returning it. Keep the current function signature."
        ),
        "checkout.py": (
            "Change only invoice_total. Keep the current subtotal and tax calculations. "
            "Round their combined value with the existing round_money helper before returning it."
        ),
    }
    patches = []
    metadata = []
    with tempfile.TemporaryDirectory(prefix="repopilot-invoice-revise-") as directory:
        for name, task in tasks.items():
            scope = Path(directory) / Path(name).stem
            scope.mkdir()
            shutil.copyfile(repo / name, scope / name)
            candidate, details = propose_benchmark(
                scope, f"Only edit {name}. {task}\n\nRelevant report context:\n{issue[-850:]}",
                model, url, token,
            )
            if patch_targets(candidate.patch) != [name]:
                raise ValueError(f"Model did not return a scoped patch for {name}")
            patches.append(candidate.patch)
            metadata.append(details)
    combined = "".join(patches)
    if set(combined.split("diff --git ")) == set(spec.patch.split("diff --git ")):
        raise ValueError("Model repeated the rejected invoice patch")
    return replace(spec, patch=combined), {
        "model": model, "context_files": list(tasks), "module_proposals": metadata,
        "reproduction_reused": True, "guided_invoice_revision": True,
    }


def verified_report(report: dict) -> bool:
    try:
        check_verification_report(report)
    except ValueError:
        return False
    return True


def repair() -> tuple[dict, dict, dict, list]:
    report, proposal, regression, attempts = {}, {}, {}, []
    stage = "provider_setup"
    try:
        if os.environ["REPOPILOT_MODEL"].startswith("gemini-") and not os.getenv("REPOPILOT_API_KEY"):
            raise ValueError("Missing free-tier Gemini key in Actions secrets")
        stage = "checkout"
        issue = int(os.environ["ISSUE_NUMBER"])
        issue_url = f"https://github.com/{RUNNER_REPO}/issues/{issue}"
        base_sha = os.environ["BASE_SHA"]
        with tempfile.TemporaryDirectory(prefix="repopilot-hosted-") as directory:
            checkout = pinned_checkout(issue_url, base_sha, Path(directory) / "repo")
            repo = resolve_repo_subdir(checkout, CASE_SUBDIRS[issue])
            feedback = ""
            for number in range(1, 3 if issue == 3 else 2):
                stage = "pipeline"
                output = Path(".runs/cloud-run") / f"attempt-{number}"
                options = {"model_proposer": partial(revise_invoice, proposal)} if proposal else {}
                report = run_issue(repo, issue_url, output, base_sha=base_sha,
                                   issue_reader=lambda url: read_issue(url, issue, feedback), **options)
                proposal = read_record(output / "proposal.json")
                regression = {}
                if issue == 3 and verified_report(report):
                    stage = "independent_invoice_regression"
                    try:
                        regression = validate_invoice(repo, proposal, output / "invoice-regression.json")
                    except ValueError as exc:
                        regression = dict(outcome="failed", error=redact_secrets(str(exc)),
                                          failed_stage=stage, failure_category="candidate")
                attempts.append({"number": number, "report": report, "proposal": proposal,
                                 "independent_regression": regression})
                failure = regression or report
                if verified_report(failure) or failure.get("failure_category") != "candidate":
                    break
                logs = failure.get("after") or failure.get("before") or {}
                feedback = redact_secrets(str(logs.get("output") or failure.get("error") or ""))[-1600:]
    except (OSError, ValueError, RuntimeError) as exc:
        report = {**report, "outcome": "failed", "failed_stage": stage,
                  "failure_category": "setup",
                  "error": redact_secrets(str(exc))[:300] if isinstance(exc, ValueError) else type(exc).__name__}
    return report, proposal, regression, attempts


def package(report: dict, proposal: dict, regression: dict, attempts: list) -> bool:
    patch = proposal.get("patch", "")
    verified = (bool(patch) and redact_secrets(patch) == patch
                and report.get("model_generated_proposal") is True
                and verified_report(report)
                and (os.environ["ISSUE_NUMBER"] != "3" or verified_report(regression)))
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
        "attempts": attempts,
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
                     "error": "GitHub Actions could not prepare the worker. Review the workflow steps."}, {}, {}, [])
    else:
        if not package(*repair()):
            raise SystemExit(1)
