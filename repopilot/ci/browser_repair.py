"""Exercise hosted submission, report download and history in Chromium."""
import argparse
import hashlib
from functools import partial
import json
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from threading import Thread

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hf_space"))
from app import (  # noqa: E402
    CASE_BASES, RUNNER_REPO, JobStore, PersistentDailyQuota, RateLimiter,
    ThreadingHTTPServer, dispatch_remote_verification, make_handler,
)
from repopilot.pr import patch_targets  # noqa: E402
from repopilot.test_evidence import check_verification_report  # noqa: E402

FIXTURE_PATCH = """diff --git a/pricing.py b/pricing.py
--- a/pricing.py
+++ b/pricing.py
@@ -1 +1 @@
-x = 1
+x = 2
"""


def simulated_result(*args, **kwargs):
    return {
        "outcome": "verified_in_sandbox", "patch": FIXTURE_PATCH, "workflow_run_id": 123,
        "context_files": ["pricing.py", "checkout.py"],
        "baseline": {"exit_code": 0, "output": "Ran 1 test in 0.1s"},
        "before_tests": {"exit_code": 1, "output": "AssertionError: 0.33000000000000007 != 0.33"},
        "after_tests": {"exit_code": 0, "output": "Ran 5 tests in 0.1s"},
    }


def browser_check(*, live: bool, executable: str | None) -> None:
    token = secrets.token_urlsafe(24)
    os.environ["REPOPILOT_ACCESS_TOKEN"] = token
    if live:
        handlers = {"verifier_dispatcher": partial(
            dispatch_remote_verification, workflow_ref=os.environ["REPOPILOT_TEST_WORKFLOW_REF"]
        )}
    else:
        os.environ["GITHUB_TOKEN"] = "browser-test-local"
        handlers = {
            "issue_resolver": lambda *args: ("Invoice bug", CASE_BASES[3]),
            "verifier_dispatcher": lambda *args: (True, f"https://github.com/{RUNNER_REPO}/actions/runs/123"),
            "result_poller": simulated_result,
        }
    artifact_dir = Path(".runs/browser-repair")
    artifact_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as directory:
        state = Path(directory)
        store = JobStore(state_path=state / "history.sqlite3")
        handler = make_handler(store, RateLimiter(), PersistentDailyQuota(state / "quota.json"), **handlers)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            background = Thread(target=server.serve_forever, daemon=True)
            background.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(executable_path=executable)
                    page = browser.new_page(viewport={"width": 395, "height": 840})
                    page.goto(f"http://127.0.0.1:{server.server_port}")
                    page.get_by_label("GitHub issue URL", exact=False).fill(f"https://github.com/{RUNNER_REPO}/issues/3")
                    page.get_by_label("Operator access token").fill(token)
                    page.get_by_role("button", name="Run Remote Verification").click()
                    page.locator("#status-text").filter(has_text=r"completed").or_(
                        page.locator("#status-text").filter(has_text=r"failed")
                    ).wait_for(timeout=29 * 60 * 1000 if live else 10_000)
                    with page.expect_download() as download:
                        page.get_by_role("button", name="Download JSON Report").click()
                    result = artifact_dir / "invoice-report.json"
                    download.value.save_as(result)
                    with page.expect_download() as download:
                        page.get_by_role("button", name="Download Markdown Report").click()
                    download.value.save_as(artifact_dir / "invoice-report.md")
                    with page.expect_download() as download:
                        page.get_by_role("button", name="Download Exact Patch").click()
                    patch_file = artifact_dir / "invoice.patch"
                    download.value.save_as(patch_file)
                    record = json.loads(result.read_text())
                    assert patch_file.read_bytes() == record["patch"].encode()
                    if live:
                        assert hashlib.sha256(patch_file.read_bytes()).hexdigest() == record["evidence"]["patch_sha256"]
                        assert len(record["evidence"]["worker_report_sha256"]) == 64
                    assert "job_token" not in record
                    assert record["base_sha"] == CASE_BASES[3]
                    assert record["status"] == "completed", (
                        record.get("failed_stage"), record.get("error"), record.get("workflow_url")
                    )
                    expect(page.get_by_text("Verified in restricted Docker")).to_be_visible()
                    expect(page.locator("#before-text")).to_contain_text("AssertionError")
                    expect(page.get_by_role("link", name="View the GitHub Actions run")).to_be_visible()
                    if live:
                        evidence = record["evidence"]
                        assert set(patch_targets(evidence["patch"])) == {"pricing.py", "checkout.py"}
                        check_verification_report(evidence["independent_regression"])
                        print("Verified invoice run:", record["workflow_url"])
                    page.reload()
                    page.get_by_label("Operator access token").fill(token)
                    page.get_by_label("Recent runs in this tab").select_option(record["job_id"])
                    page.get_by_role("button", name="Open run").click()
                    expect(page.locator("#status-text")).to_have_text("completed")
                    # Clear the access-token field before preserving the screenshot.
                    page.get_by_label("Operator access token").fill("")
                    page.screenshot(path=artifact_dir / "invoice-mobile.png", full_page=True)
                    browser.close()
            finally:
                server.shutdown()
                background.join()
                store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--chromium")
    arguments = parser.parse_args()
    browser_check(live=arguments.live, executable=arguments.chromium)
