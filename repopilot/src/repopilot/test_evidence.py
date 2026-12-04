"""Evaluate unittest output without confusing import errors with reproduced bugs.

Unittest's process exit code alone is insufficient: syntax/import errors also
exit nonzero. A valid reproduction must add tests and produce an actual FAIL.
"""
from __future__ import annotations
import re
from pathlib import PurePosixPath

from .sandbox import RunResult

_COUNT = re.compile(r"(?m)^Ran (\d+) tests? in ")
_FAIL = re.compile(r"(?m)^FAIL: ")
_ERROR = re.compile(r"(?m)^ERROR: ")
_CASE = re.compile(r"^(?P<name>test\w* \((?P<id>[\w.]+)\))(?: \.\.\. (?P<status>.+))?$")
_SUFFIX = re.compile(r" \.\.\. (?P<status>ok|FAIL|ERROR|skipped.*|expected failure|unexpected success)$")


def reproduction_module(test_path: str) -> str:
    """Unittest discovery imports modules relative to its tests directory."""
    return ".".join(PurePosixPath(test_path).with_suffix("").parts[1:])


def _inventory(output: str) -> dict[str, str]:
    tests: dict[str, str] = {}
    pending = None
    for line in output.splitlines():
        if line.startswith(("======", "------")):
            break
        match = _CASE.fullmatch(line)
        if match:
            if pending is not None:
                raise ValueError("Unittest output contains an incomplete test result")
            pending = match["id"]
        suffix = _SUFFIX.search(line)
        if pending is None or suffix is None:
            continue
        if pending in tests:
            raise ValueError("Unittest output contains duplicate test identities")
        status = suffix["status"]
        tests[pending] = "skipped" if status.startswith("skipped") else status
        pending = None
    if not tests or pending is not None or len(tests) != test_count(output):
        raise ValueError("Unittest output lacks a complete verbose test inventory")
    return tests



def test_count(output: str) -> int | None:
    matches = _COUNT.findall(output)
    return int(matches[-1]) if matches else None


def check_reproduction_evidence(baseline, before, *, module: str | None = None) -> None:
    """Check that the unmodified suite passes and the new test fails an assertion."""
    if baseline.timed_out or before.timed_out:
        raise ValueError("Timed-out tests cannot establish a verified fix")
    if baseline.exit_code != 0 or before.exit_code != 1:
        raise ValueError("Expected a passing baseline and a failing reproduction without timeout")
    baseline_count, before_count = (test_count(stage.output) for stage in (baseline, before))
    if baseline_count is None or before_count is None:
        raise ValueError("Unittest output lacks a valid number of executed tests")
    if before_count <= baseline_count:
        raise ValueError("Reproduction did not add and retain executed tests")
    if _ERROR.search(before.output):
        raise ValueError("Import/runtime test errors do not count as a reproduced bug")
    if not _FAIL.search(before.output):
        raise ValueError("Expected a genuine unittest assertion failure, not another exit error")
    if _ERROR.search(baseline.output) or _FAIL.search(baseline.output):
        raise ValueError("Baseline output contains failed tests")

    if module is not None:
        original, reproduction = map(_inventory, (baseline.output, before.output))
        if any(reproduction.get(case) != status for case, status in original.items()):
            raise ValueError("An original test changed status or disappeared before applying the patch")
        added = reproduction.keys() - original.keys()
        if not all(case.startswith(module + ".") and reproduction[case] in {"ok", "FAIL"} for case in added):
            raise ValueError("Every added test must run from the submitted reproduction module")
        failed = {case for case in added if reproduction[case] == "FAIL"}
        summaries = set(re.findall(r"(?m)^FAIL: test\w* \(([\w.]+)\)$", before.output))
        if not failed or summaries != failed:
            raise ValueError("The failure summary must identify the failing reproduction tests")


def check_three_stage_evidence(baseline, before, after, *, module: str | None = None) -> None:
    """Raise ValueError unless a clean baseline, genuine test failure, and clean fix exist."""
    check_reproduction_evidence(baseline, before, module=module)
    if after.timed_out or after.exit_code != 0:
        raise ValueError("Expected a passing patched suite without timeout")
    after_count = test_count(after.output)
    if after_count is None or after_count < test_count(before.output):
        raise ValueError("Patched suite did not retain executed tests")
    if _ERROR.search(after.output) or _FAIL.search(after.output):
        raise ValueError("Patched test output contains failed tests")

    if module is not None:
        reproduction, patched = map(_inventory, (before.output, after.output))
        if patched != {case: "ok" if status == "FAIL" else status for case, status in reproduction.items()}:
            raise ValueError("The patched suite must retain the same tests and pass every failing reproduction")


def check_verification_report(report: dict, *, module: str | None = None) -> None:
    """Validate recorded unittest results before using a report as evidence."""
    if not isinstance(report, dict) or report.get("outcome") != "verified_in_sandbox":
        raise ValueError("Report does not record a verified outcome")
    results = []
    for stage in ("baseline", "before", "after"):
        entry = report.get(stage)
        if (not isinstance(entry, dict)
                or type(entry.get("exit_code")) is not int
                or not isinstance(entry.get("output"), str)
                or type(entry.get("timed_out")) is not bool):
            raise ValueError(f"Missing or invalid {stage} test result")
        results.append(RunResult(entry["exit_code"], 0, entry["output"], entry["timed_out"]))
    recorded_module = report.get("reproduction_module")
    if recorded_module is not None and (not isinstance(recorded_module, str)
                                        or not re.fullmatch(r"[\w.]+", recorded_module)):
        raise ValueError("Invalid reproduction module")
    if module is not None and recorded_module not in (None, module):
        raise ValueError("Report does not match the submitted reproduction module")
    check_three_stage_evidence(*results, module=module or recorded_module)
