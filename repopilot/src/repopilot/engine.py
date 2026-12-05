"""Verifies user-reviewed proposals: fail before, pass after."""
from pathlib import Path
from dataclasses import asdict
from hashlib import sha256
import json
import subprocess
import tempfile
import time
from .context import index_python
from .patches import apply_patch, UnsafePatch, validate_repair_targets
from .sandbox import SandboxSetupError, run_tests
from .spec import IssueSpec
from .test_evidence import check_reproduction_evidence, check_three_stage_evidence, reproduction_module
from .integrity import proposal_digest
from .workspace import copy_workspace, WorkspaceError

class VerificationError(RuntimeError):
    pass

def execute(repo:Path,spec:IssueSpec,output:Path,timeout:int=30,runner=run_tests)->dict:
    repo=repo.resolve(strict=True)
    if not repo.is_dir():
        raise VerificationError("Repository must be directory")
    start=time.monotonic()
    module = reproduction_module(spec.test_path)
    report={
        "issue_id":spec.issue_id,
        "outcome":"failed",
        "model_called_during_verification":False,
        "draft_pr_created":False,
        "proposal_sha256":proposal_digest(spec),
        "patch_sha256":sha256(spec.patch.encode()).hexdigest(),
        "reproduction_module":module,
    }

    def save_report():
        report["elapsed_ms"]=round((time.monotonic()-start)*1000)
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")

    def failure(stage, message, category="candidate"):
        report.update(failed_stage=stage,error=message,failure_category=category)
        save_report()
        return VerificationError(message)

    def run_stage(work, stage, failed_stage):
        try:
            result = runner(work, spec.test_command, timeout=timeout)
        except SandboxSetupError as exc:
            raise failure(failed_stage, str(exc), "setup") from exc
        report[stage] = asdict(result)
        if result.timed_out or result.exit_code in (125, 126, 127, 137):
            raise failure(failed_stage, "Docker runtime failed or exceeded its limits. Check the test log and image.", "setup")
        return result

    try:
        validate_repair_targets(spec.patch)
    except UnsafePatch as exc:
        raise failure("patch_validation", str(exc)) from exc

    with tempfile.TemporaryDirectory(prefix="repopilot-") as temp:
        work=Path(temp)/"repo"
        try:
            copy_workspace(repo, work)
        except (WorkspaceError, OSError) as exc:
            raise failure("workspace", "Could not copy a safe verification workspace", "setup") from exc
        baseline=run_stage(work, "baseline", "baseline_tests")
        if baseline.exit_code!=0:
            raise failure("baseline_tests", "Original suite failed. Check existing tests, imports and dependencies before attempting a patch.", "setup")
        target=work/spec.test_path
        if target.exists() or target.is_symlink() or not target.resolve().is_relative_to(work.resolve()):
            raise failure("reproduction_setup", "Unsafe or existing reproduction test")
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(spec.reproduction_test,encoding="utf-8")
        symbols=index_python(work)
        before=run_stage(work, "before", "reproduction_tests")
        try:
            check_reproduction_evidence(baseline, before, module=module)
        except ValueError as exc:
            raise failure("reproduction_tests", str(exc)) from exc
        try:
            apply_patch(work,spec.patch)
        except UnsafePatch as exc:
            raise failure("patch_application", "Candidate patch could not be applied") from exc
        except subprocess.TimeoutExpired as exc:
            raise failure("patch_application", "Git timed out while applying the patch", "setup") from exc
        except OSError as exc:
            raise failure("patch_application", "Git was unavailable while applying the patch", "setup") from exc
        after=run_stage(work, "after", "patched_tests")
        if after.exit_code!=0:
            raise failure("patched_tests", "Patched tests must pass")
        try:
            check_three_stage_evidence(baseline,before,after,module=module)
        except ValueError as exc:
            raise failure("evidence_validation", "Test evidence invalid: "+str(exc)) from exc
        report.update(outcome="verified_in_sandbox",symbol_count=len(symbols))
        save_report()
        return report
