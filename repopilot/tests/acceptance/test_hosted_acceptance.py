"""Loopback browser/HTTP acceptance. GitHub and the worker are simulated."""
from contextlib import contextmanager
from dataclasses import asdict, replace
import hashlib
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

from test_fixture_replay import archive_record, PROJECT
from repopilot.integrity import proposal_digest
from repopilot.spec import IssueSpec

sys.path.insert(0, str(PROJECT / "hf_space"))
import app

TOKEN = "qa-local-operator"
RUN_ID = 123
URL = f"https://github.com/{app.RUNNER_REPO}/issues/"


class Reply:
    def __init__(self, body):
        self.body = body

    def open(self, request, timeout):
        return io.BytesIO(self.body(request.full_url))


def actions_replay(repo, job_id, *, issue_number, base_sha, overrides=None, **kwargs):
    payload = dict(archive_record(issue_number), job_id=job_id, issue_number=issue_number,
                   base_sha=base_sha)
    if issue_number == 1:
        # The archived calculator log predates the proposal envelope. Wrap
        # its original logs with a matching proposal for this simulated worker.
        spec = IssueSpec.from_json(PROJECT / "examples/issue.json")
        original_test = spec.reproduction_test.replace("test_zero_division", "test_division_by_zero")
        original_test = original_test.replace("TestZeroDivision", "TestReproduction")
        spec = replace(spec, issue_id=f"{repo}#1", patch=payload["patch"],
                       reproduction_test=original_test)
        payload["proposal"] = dict(asdict(spec), test_command=list(spec.test_command))
        payload["verification_report"] = {
            "outcome": "verified_in_sandbox",
            "base_sha": base_sha, "issue_id": spec.issue_id, "proposal_sha256": proposal_digest(spec),
            "patch_sha256": payload["patch_sha256"], "baseline": payload["baseline"],
            "before": payload["before_tests"], "after": payload["after_tests"],
        }
    else:
        # Replay the archived outputs using the current worker's envelope.
        payload["verification_report"] = dict(payload["verification_report"], patch_sha256=payload["patch_sha256"])
        payload["independent_regression"] = dict(payload["independent_regression"], patch_sha256=payload["patch_sha256"])
    payload.update(overrides or {})
    run = {"display_title": f"RepoPilot demo {job_id}", "id": RUN_ID,
           "status": "completed", "conclusion": "success"}
    artifact = {"artifacts": [{"id": 456, "name": f"repopilot-result-{job_id}"}]}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr(f"repopilot-result-{job_id}.json", json.dumps(payload))
    metadata = Reply(lambda url: json.dumps(artifact if url.endswith("/artifacts") else run).encode())
    return app.poll_and_fetch_result(
        repo, job_id, issue_number=issue_number, base_sha=base_sha,
        opener=metadata, artifact_opener=Reply(lambda _: buffer.getvalue()),
        run_id=kwargs["run_id"], target_repo=repo, github_token="local-stub",
        on_progress=kwargs["on_progress"],
    )


def resolve(_owner, _repo, number):
    return f"QA issue #{number}", archive_record(number)["base_sha"]


def dispatch(*_):
    return True, f"https://github.com/{app.RUNNER_REPO}/actions/runs/{RUN_ID}"


@contextmanager
def service(state, poller=actions_replay, *, dispatcher=dispatch, secrets=True, operator=TOKEN):
    with patch.dict(os.environ, {"REPOPILOT_ACCESS_TOKEN": operator,
                                 "GITHUB_TOKEN": "local-stub" if secrets else ""}):
        store = app.JobStore(state_path=state / "jobs.sqlite3")
        handler = app.make_handler(
            store, app.RateLimiter(max_requests=100), app.PersistentDailyQuota(state / "quota.json"),
            max_concurrent_jobs=1, issue_resolver=resolve, verifier_dispatcher=dispatcher,
            result_poller=poller,
        )
        with app.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}"
            finally:
                server.shutdown()
                thread.join()
                store.close()


def request(host, path, data=None, *, token=TOKEN, job_token=""):
    headers = {"X-RepoPilot-Token": token, "X-Job-Token": job_token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    try:
        response = urlopen(Request(host + path, data=data, headers=headers), timeout=3)
    except HTTPError as error:
        response = error
    with response:
        return response.code, response.read()


def submit(host, number=1, *, token=TOKEN):
    return request(host, "/api/jobs", json.dumps({"issue_url": URL + str(number)}).encode(), token=token)


def wait_for_job(host, job):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        code, body = request(host, f"/api/jobs/{job['job_id']}", job_token=job["job_token"])
        if code != 200:
            raise AssertionError(f"Job GET returned {code}")
        record = json.loads(body)
        if record["status"] in ("completed", "failed"):
            return record
        time.sleep(0.03)
    raise AssertionError("QA job did not reach a terminal state")


class HostedAcceptance(unittest.TestCase):
    def test_operator_auth_and_invalid_requests(self):
        with TemporaryDirectory() as directory, service(Path(directory)) as host:
            for token in ("", "wrong-local-token"):
                self.assertEqual(submit(host, token=token)[0], 401)
            for invalid in (b"{", b"[]", b'{"issue_url":123}', b'{"issue_url":"https://example.org"}'):
                with self.subTest(invalid=invalid):
                    self.assertEqual(request(host, "/api/jobs", invalid)[0], 400)
            self.assertEqual(submit(host, number=999)[0], 403)
            status, body = submit(host)
            self.assertEqual(status, 202)
            job = json.loads(body)
            path = f"/api/jobs/{job['job_id']}"
            self.assertEqual(request(host, path)[0], 403)
            self.assertEqual(request(host, path + "/report", job_token="wrong")[0], 403)
            self.assertEqual(request(host, path, token="wrong", job_token=job["job_token"])[0], 403)
            self.assertEqual(wait_for_job(host, job)["status"], "completed")

    def test_missing_server_token(self):
        with TemporaryDirectory() as directory, service(Path(directory), secrets=False) as host:
            self.assertFalse(json.loads(request(host, "/health")[1])["github_actions_configured"])
            self.assertEqual(submit(host)[0], 503)

    def test_health_reports_missing_operator_secret_and_auth_fails_closed(self):
        with TemporaryDirectory() as directory, service(Path(directory), operator="") as host:
            health = json.loads(request(host, "/health")[1])
            self.assertFalse(health["operator_token_configured"])
            self.assertEqual(submit(host)[0], 401)

    def test_worker_timeout_failure_and_successful_retry(self):
        def poller(*args, **kwargs):
            attempts.append(kwargs["issue_number"])
            if len(attempts) == 1:
                return app.poll_and_fetch_result(
                    app.RUNNER_REPO, args[1], github_token="local-stub", run_id=RUN_ID,
                    deadline_seconds=1, poll_interval=2,
                    opener=Reply(lambda _: b'{"display_title":"another job","status":"queued"}'),
                )
            if len(attempts) == 2:
                raise FileNotFoundError("simulated missing artifact")
            return actions_replay(*args, **kwargs)

        attempts = []
        with TemporaryDirectory() as directory, service(Path(directory), poller) as host:
            for stage, expected in (("workflow_polling", "polling deadline"),
                                    ("workflow_artifacts", "without a retained artifact")):
                code, body = submit(host)
                self.assertEqual(code, 202)
                result = wait_for_job(host, json.loads(body))
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["failure_category"], "setup")
                self.assertEqual(result["failed_stage"], stage)
                self.assertIn(expected, result["error"])
                self.assertEqual(result["workflow_run_id"], RUN_ID)
            code, body = submit(host)
            self.assertEqual(code, 202)
            self.assertEqual(wait_for_job(host, json.loads(body))["status"], "completed")

    def test_artifacts_reject_mismatched_commit_and_hash(self):
        for overrides, error in (
            ({"base_sha": "0" * 40}, "does not match"),
            ({"patch_sha256": "0" * 64}, "integrity mismatch"),
        ):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, error):
                actions_replay(
                    app.RUNNER_REPO, "0" * 16, issue_number=3, base_sha=app.CASE_BASES[3],
                    overrides=overrides, run_id=RUN_ID, on_progress=None,
                )

    def test_worker_failure_preserves_reported_diagnostic(self):
        def poller(*args, **kwargs):
            return actions_replay(
                *args, **kwargs, overrides={"outcome": "failed_verification",
                "error": "QA worker ran out of time while testing the patched suite",
                "failed_stage": "patched_tests", "failure_category": "setup",
                "after_tests": {"exit_code": 124, "timed_out": True, "output": "QA timeout"}},
            )

        with TemporaryDirectory() as directory, service(Path(directory), poller) as host:
            code, body = submit(host)
            self.assertEqual(code, 202)
            job = json.loads(body)
            result = wait_for_job(host, job)
            path = f"/api/jobs/{job['job_id']}/report"
            status, report = request(host, path, job_token=job["job_token"])
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed_stage"], "patched_tests")
        self.assertTrue(result["evidence"]["after_tests"]["timed_out"])
        self.assertIn(b"ZeroDivisionError not raised", report)
        self.assertIn(b"QA worker ran out of time", report)

    def test_restart_reconnects_to_dispatched_job(self):
        with TemporaryDirectory() as directory:
            state = Path(directory)
            store = app.JobStore(state_path=state / "jobs.sqlite3")
            owner, repo = app.RUNNER_REPO.split("/")
            job, job_token = store.create(URL + "3", owner, repo, 3)
            store.update(job["job_id"], status="verifying", base_sha=app.CASE_BASES[3],
                         workflow_dispatched=True, workflow_run_id=RUN_ID)
            store.close()

            def no_dispatch(*_):
                raise AssertionError("Stored workflow must be resumed without dispatch")
            with service(state, dispatcher=no_dispatch) as host:
                job["job_token"] = job_token
                self.assertEqual(wait_for_job(host, job)["status"], "completed")

    @unittest.skipUnless(os.getenv("REPOPILOT_QA_CHROMIUM"), "set REPOPILOT_QA_CHROMIUM to opt in")
    def test_browser_progress_errors_history_and_report_downloads(self):
        from playwright.sync_api import expect, sync_playwright

        cleared = Event()
        fail_worker = Event()

        def poller(*args, **kwargs):
            if fail_worker.is_set():
                raise FileNotFoundError("simulated missing artifact")
            kwargs["on_progress"]("github_actions_in_progress", 75)
            if not cleared.wait(timeout=12):
                raise TimeoutError("QA browser did not observe progress")
            return actions_replay(*args, **kwargs)

        with TemporaryDirectory() as directory, service(Path(directory), poller) as host, sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ["REPOPILOT_QA_CHROMIUM"])
            page = browser.new_page(viewport={"width": 395, "height": 840}, accept_downloads=True)
            page.goto(host)
            issue = page.get_by_label("GitHub issue URL", exact=False)
            operator = page.get_by_label("Operator access token")
            button = page.get_by_role("button", name="Run Remote Verification")
            issue.fill(URL + "3")
            operator.fill("wrong-local-token")
            button.click()
            expect(page.get_by_role("alert")).to_contain_text("Valid X-RepoPilot-Token required")
            operator.fill(TOKEN)
            for number in (3, 1):
                cleared.clear()
                issue.fill(URL + str(number))
                button.click()
                expect(page.locator("#stage-text")).to_have_text("GitHub Actions is generating and testing the fix")
                self.assertEqual(page.locator("#progress").evaluate("(el) => el.value"), 75)
                cleared.set()
                expect(page.locator("#status-text")).to_have_text("completed")
                expect(page.locator("#before-text")).to_contain_text("AssertionError")
                expect(page.locator("#after-text")).to_contain_text("Exit 0")
                expect(page.locator("#patch-preview")).to_contain_text("diff --git")
                expect(page.get_by_role("link", name="View the GitHub Actions run")).to_be_visible()
                with page.expect_download() as json_download:
                    page.get_by_role("button", name="Download JSON Report").click()
                data = json.loads(json_download.value.path().read_text())
                source = archive_record(number)
                self.assertEqual(data["base_sha"], source["base_sha"])
                self.assertEqual(data["evidence"]["patch_sha256"], hashlib.sha256(data["patch"].encode()).hexdigest())
                self.assertEqual(data["patch"], source["patch"])
                for stage in ("before_tests", "after_tests"):
                    self.assertEqual(data[stage]["summary"], source[stage]["output"])
                self.assertNotIn("job_token", data)
                with page.expect_download() as md_download:
                    page.get_by_role("button", name="Download Markdown Report").click()
                report = md_download.value.path().read_text()
                self.assertIn(source["base_sha"], report)
                self.assertIn(source["patch_sha256"], report)
                self.assertIn("AssertionError", report)
                self.assertIn("diff --git", report)
                with page.expect_download() as patch_download:
                    page.get_by_role("button", name="Download Exact Patch").click()
                self.assertEqual(patch_download.value.path().read_bytes(), source["patch"].encode("utf-8"))
            fail_worker.set()
            button.click()
            expect(page.locator("#status-text")).to_have_text("failed")
            expect(page.get_by_role("alert")).to_contain_text("without a retained artifact")
            expect(page.get_by_role("button", name="Download JSON Report")).to_be_enabled()
            page.reload()
            operator.fill(TOKEN)
            page.get_by_label("Recent runs in this tab").select_option(data["job_id"])
            page.get_by_role("button", name="Open run").click()
            expect(page.locator("#status-text")).to_have_text("completed")
            browser.close()
