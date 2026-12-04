"""Evaluate unittest output without confusing import errors with reproduced bugs.

Unittest's process exit code alone is insufficient: syntax/import errors also
exit nonzero. A valid reproduction must add tests and produce an actual FAIL.
"""
from __future__ import annotations
import re

from .sandbox import RunResult

_COUNT = re.compile(r"(?m)^Ran (\d+) tests? in ")
_FAIL = re.compile(r"(?m)^FAIL: ")
_ERROR = re.compile(r"(?m)^ERROR: ")


def test_count(output: str) -> int | None:
    matches = _COUNT.findall(output)
    return int(matches[-1]) if matches else None


def check_reproduction_evidence(baseline, before) -> None:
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


def check_three_stage_evidence(baseline, before, after) -> None:
    """Raise ValueError unless a clean baseline, genuine test failure, and clean fix exist."""
    check_reproduction_evidence(baseline, before)
    if after.timed_out or after.exit_code != 0:
        raise ValueError("Expected a passing patched suite without timeout")
    after_count = test_count(after.output)
    if after_count is None or after_count < test_count(before.output):
        raise ValueError("Patched suite did not retain executed tests")
    if _ERROR.search(after.output) or _FAIL.search(after.output):
        raise ValueError("Patched test output contains failed tests")


def check_verification_report(report: dict) -> None:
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
    check_three_stage_evidence(*results)
