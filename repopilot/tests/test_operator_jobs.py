"""Operator admission, verification, cancellation, and retained evidence."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from repopilot.operator_jobs import OperatorRunner, SetupError, inspect_python_layout
from repopilot.planner import ProposalError
from repopilot.sandbox import RunResult
from repopilot.spec import IssueSpec

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hf_space"))
import app

URL = "https://github.com/example/small-python/issues/14"
KEY = ("example", "small-python", 14)
PIN = "a" * 40
TOKEN = "operator-test-credentials-12345"
COMMAND = ("python", "-m", "unittest", "discover", "-s", "tests", "-v")


def fixture(_owner, _repo, _pin, root):
    (root / "tests").mkdir(parents=True)
    for module in ("first", "second"):
        (root / f"{module}.py").write_text("def adjust(n):\n    return n - 1\n")
    (root / "tests/test_existing.py").write_text(
        "import unittest\nfrom first import adjust\nclass Existing(unittest.TestCase):\n"
        "    def test_type(self): self.assertIsInstance(adjust(1), int)\n"
    )


def proposal(*_):
    diff = "".join(f"diff --git a/{module}.py b/{module}.py\n--- a/{module}.py\n+++ b/{module}.py\n"
                   "@@ -1,2 +1,2 @@\n def adjust(n):\n-    return n - 1\n+    return n + 1\n"
                   for module in ("first", "second"))
    reproduction = ("import unittest\nimport first, second\nclass Reproduction(unittest.TestCase):\n"
                    "    def test_first(self): self.assertEqual(first.adjust(4), 5)\n"
                    "    def test_second(self): self.assertEqual(second.adjust(4), 5)\n")
    return IssueSpec("example", "Fix both adjustments", "tests/test_reproduction.py",
                     reproduction, diff, COMMAND), {"model": "known-test-provider"}


def trusted_fixture_test(root, command, *, timeout):
    # Used only for these test-owned fixtures when Docker is unavailable.
    result = subprocess.run([sys.executable, "-B", *command[1:]], cwd=root, timeout=timeout,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return RunResult(result.returncode, 0, result.stdout)


@contextmanager
def service(path, runner):
    with patch.dict(os.environ, {"REPOPILOT_ACCESS_TOKEN": TOKEN, "REPOPILOT_MODEL": "test-model",
                                 "REPOPILOT_BASE_URL": "http://127.0.0.1:11434/v1"}):
        store = app.JobStore(state_path=path / "jobs.sqlite3")
        handler = app.make_handler(store, app.RateLimiter(max_requests=20), app.PersistentDailyQuota(path / "quota.json"),
                                   max_concurrent_jobs=1, operator_runner=runner)
        with app.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}"
            finally:
                server.shutdown()
                thread.join()
                store.close()


def call(host, pathname, *, token=TOKEN, body=None):
    encoded = None if body is None else json.dumps(body).encode()
    req = Request(host + pathname, data=encoded, headers={
        "X-RepoPilot-Token": token, "Content-Type": "application/json",
    })
    try:
        response = urlopen(req, timeout=3)
    except HTTPError as error:
        response = error
    with response:
        return response.code, response.read()


def await_result(host, job):
    end = time.monotonic() + 45
    while time.monotonic() < end:
        status, body = call(host, f"/api/jobs/{job}")
        if status == 200:
            report = json.loads(body)
            if report["status"] in ("failed", "completed"):
                return report
        time.sleep(0.05)
    raise AssertionError("Operator test job did not complete")


class OperatorTests(unittest.TestCase):
    def test_unsupported_layout_is_diagnosed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "test_module.py").write_text("def test_example(): pass")
            with self.assertRaisesRegex(SetupError, "Unsupported test layout"):
                inspect_python_layout(root)

    def test_authorized_http_repair_and_restart(self):
        kwargs = {} if os.getenv("REPOPILOT_OPERATOR_TEST_DOCKER") == "1" else {"sandbox": trusted_fixture_test}
        runner = OperatorRunner({KEY: PIN}, resolver=lambda *_: PIN, archive=fixture,
                                issue_reader=lambda _: {"title": "Example behavior", "text": "Fix both adjustments"},
                                proposer=proposal, **kwargs)
        with TemporaryDirectory() as directory:
            state = Path(directory)
            with service(state, runner) as host:
                self.assertEqual(call(host, "/api/jobs", token="", body={"issue_url": URL})[0], 401)
                self.assertEqual(call(host, "/api/jobs", body={"issue_url": URL})[0], 403)
                self.assertEqual(call(host, "/api/jobs", body={"issue_url": URL[:-2] + "15", "authorized": True})[0], 403)
                status, body = call(host, "/api/jobs", body={"issue_url": URL, "authorized": True})
                self.assertEqual(status, 202)
                job = json.loads(body)["job_id"]
                result = await_result(host, job)
                self.assertEqual(result["status"], "completed", result)
                self.assertEqual(result["base_sha"], PIN)
                self.assertEqual([result["evidence"][key]["exit_code"] for key in ("baseline", "before", "after")], [0, 1, 0])
            with service(state, runner) as host:
                self.assertEqual(call(host, "/api/jobs", token="incorrect")[0], 401)
                status, body = call(host, "/api/jobs")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["jobs"][0]["job_id"], job)
                status, body = call(host, f"/api/jobs/{job}/report?format=diff")
                self.assertEqual(status, 200)
                self.assertEqual(hashlib.sha256(body).hexdigest(), result["evidence"]["patch_sha256"])

    def test_retry_uses_the_first_proposal_rejection(self):
        prompts = []

        def retry_proposer(_source, prompt, *_):
            prompts.append(prompt)
            if len(prompts) == 1:
                raise ProposalError("malformed patch shape")
            return proposal()

        runner = OperatorRunner({KEY: PIN}, resolver=lambda *_: PIN, archive=fixture,
                                issue_reader=lambda _: {"title": "Example behavior", "text": "Fix both adjustments"},
                                proposer=retry_proposer, sandbox=trusted_fixture_test)
        report = runner({"repo": "example/small-python", "issue_number": 14, "issue_url": URL},
                        lambda **_: None, lambda: False)
        self.assertEqual(report["outcome"], "verified_in_sandbox")
        self.assertEqual(len(report["attempts"]), 2)
        self.assertIn("malformed patch shape", prompts[1])

    def test_cancel_does_not_allow_concurrent_runs(self):
        reached = Event()

        class SlowRunner:
            authorizations = {KEY: PIN}

            def __call__(self, job, update, cancelled):
                reached.set()
                end = time.monotonic() + 3
                while not cancelled() and time.monotonic() < end:
                    time.sleep(0.02)
                return {"outcome": "cancelled" if cancelled() else "failed"}

        with TemporaryDirectory() as directory, service(Path(directory), SlowRunner()) as host:
            status, body = call(host, "/api/jobs", body={"issue_url": URL, "authorized": True})
            self.assertEqual(status, 202)
            self.assertTrue(reached.wait(3))
            job = json.loads(body)["job_id"]
            self.assertEqual(call(host, "/api/jobs", body={"issue_url": URL, "authorized": True})[0], 503)
            self.assertEqual(call(host, f"/api/jobs/{job}/cancel", body={})[0], 202)
            self.assertEqual(await_result(host, job)["outcome"], "cancelled")
