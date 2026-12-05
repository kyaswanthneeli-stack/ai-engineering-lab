"""Validate verified worker evidence before it reaches the UI or release gate."""

from hashlib import sha256

from .integrity import proposal_digest
from .patches import patch_targets, validate_repair_targets
from .spec import IssueSpec
from .test_evidence import check_verification_report, reproduction_module


def check_worker_report(worker: dict) -> None:
    """Bind the original tests and independent results to the same exact diff."""
    try:
        if worker["outcome"] != "verified_in_sandbox" or worker["model_generated_proposal"] is not True:
            raise ValueError("Worker did not record a verified model repair")
        spec = IssueSpec.from_dict(worker["proposal"])
        issue = worker["issue_number"]
        if type(issue) is not int or issue not in (1, 3) or spec.issue_id != f"{worker['target_repo']}#{issue}":
            raise ValueError("Verified proposal does not match the worker issue")
        patch = worker["patch"]
        patch_sha = sha256(spec.patch.encode("utf-8")).hexdigest()
        if patch != spec.patch or worker["patch_sha256"] != patch_sha:
            raise ValueError("Worker proposal does not match the exact patch and checksum")
        validate_repair_targets(patch)
        module = reproduction_module(spec.test_path)
        verification = worker["verification_report"]
        if (verification["issue_id"] != spec.issue_id
                or verification["proposal_sha256"] != proposal_digest(spec)
                or verification["patch_sha256"] != patch_sha
                or verification["base_sha"] != worker["base_sha"]
                or any(verification[key] != worker[summary] for key, summary in
                       (("baseline", "baseline"), ("before", "before_tests"), ("after", "after_tests")))):
            raise ValueError("Worker verification does not match the original issue, tests and patch")
        check_verification_report(verification, module=module)
        if issue == 3:
            if set(patch_targets(patch)) != {"checkout.py", "pricing.py"}:
                raise ValueError("Invoice proposal must match the exact two-file patch")
            regression = worker["independent_regression"]
            if regression["patch_sha256"] != patch_sha or regression["issue_id"] != spec.issue_id:
                raise ValueError("Independent regression does not match the same proposal and patch")
            check_verification_report(regression, module=module)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Missing or malformed verified worker evidence") from exc
