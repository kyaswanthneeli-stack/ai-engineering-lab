"""Hugging Face Spaces public web backend for RepoPilot (remote-only, zero local code exec)."""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

_REPO_SRC = Path(__file__).resolve().parents[1] / "src"
if _REPO_SRC.exists() and str(_REPO_SRC) not in sys.path:
    sys.path.insert(0, str(_REPO_SRC))

from repopilot.hosted_cases import CASE_BASES, CASE_SUBDIRS, RUNNER_REPO
from repopilot.inference_resilience import build_safe_opener
from repopilot.security import redact_secrets, redact_secrets_recursive
from repopilot.hosted_evidence import check_worker_report
from repopilot.test_evidence import test_count

_ISSUE_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/issues/([1-9][0-9]{0,7})/?$"
)
_JOB_ID_RE = re.compile(r"^[a-f0-9]{16}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_STATIC_DIR = Path(__file__).resolve().parent / "static"

DEMO_TARGET = (*RUNNER_REPO.split("/"), 1)
DEMO_TARGETS = frozenset((*RUNNER_REPO.split("/"), number) for number in CASE_SUBDIRS)
GITHUB_VERSION = "2026-03-10"
WORKFLOW = "repopilot-remote-issue-agent.yml"
MODEL = "qwen2.5-coder:3b"


def parse_github_issue_url(url: str) -> tuple[str, str, int]:
    """Validate and parse a public GitHub issue URL."""
    if not isinstance(url, str) or len(url) > 250:
        raise ValueError("Issue URL must be a string <= 250 characters")
    match = _ISSUE_URL_RE.match(url.strip())
    if not match:
        raise ValueError("Invalid GitHub issue URL (expected https://github.com/owner/repo/issues/123)")
    owner, repo, num_str = match.group(1), match.group(2), match.group(3)
    if owner in (".", "..") or repo in (".", ".."):
        raise ValueError("Invalid repository owner or name")
    return owner, repo, int(num_str)


class RateLimiter:
    """Thread-safe per-IP sliding-window rate limiter."""

    def __init__(self, max_requests: int = 5, window_seconds: int = 600) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, *, now: float | None = None) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_seconds
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                retry_after = max(1, int(q[0] + self.window_seconds - ts))
                return False, retry_after
            q.append(ts)
            return True, 0


class PersistentDailyQuota:
    """File-backed daily global execution quota that fails closed on storage errors."""

    def __init__(self, state_path: Path, max_daily_jobs: int = 50) -> None:
        self.state_path = state_path
        self.max_daily_jobs = max_daily_jobs
        self._lock = threading.Lock()

    def consume(self, *, now: float | None = None) -> tuple[bool, int]:
        today = int((time.time() if now is None else now) // 86400)
        with self._lock:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self.state_path.with_suffix(".lock")
            with open(lock_path, "a+", encoding="utf-8") as lock_fp:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
                try:
                    data = {"day": today, "count": 0}
                    if self.state_path.exists():
                        loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
                        if not isinstance(loaded, dict) or "day" not in loaded or "count" not in loaded:
                            raise ValueError("Corrupt quota state")
                        if int(loaded["day"]) == today:
                            data["count"] = int(loaded["count"])
                    if data["count"] >= self.max_daily_jobs:
                        return False, 0
                    data["count"] += 1
                    tmp = self.state_path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(data), encoding="utf-8")
                    os.replace(tmp, self.state_path)
                    return True, self.max_daily_jobs - data["count"]
                finally:
                    fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)


class JobStore:
    """Bounded report storage with hashed per-job tokens."""

    def __init__(self, max_jobs: int = 100, state_path: Path | None = None) -> None:
        self.max_jobs = max_jobs
        self._lock = threading.Lock()
        if state_path is not None:
            state_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            fd = os.open(state_path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        self._db = sqlite3.connect(state_path or ":memory:", check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, token_hash TEXT, record TEXT)"
        )

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def pending(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT record FROM jobs ORDER BY rowid").fetchall()
        return [record for (raw,) in rows
                if (record := json.loads(raw))["status"] not in ("completed", "failed")]

    def summaries(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT record FROM jobs ORDER BY rowid DESC").fetchall()
        fields = ("job_id", "issue_number", "repo", "status")
        return [{key: record[key] for key in fields} for (raw,) in rows
                if (record := json.loads(raw)).get("verification_mode") == "operator_docker"]

    def create(self, issue_url: str, owner: str, repo: str, issue_number: int) -> tuple[dict, str]:
        job_id = uuid.uuid4().hex[:16]
        job_secret = secrets.token_urlsafe(24)
        record = {
            "job_id": job_id,
            "issue_url": issue_url,
            "repo": f"{owner}/{repo}",
            "issue_number": issue_number,
            "base_sha": "",
            "status": "queued",
            "progress": 5,
            "stage": "queued",
            "issue_title": "",
            "patch": "",
            "outcome": "",
            "failed_stage": "",
            "baseline_exit_code": None,
            "model_generated_proposal": False,
            "before_tests": {"status": "not_run", "summary": "Awaiting remote GitHub Actions verification"},
            "after_tests": {"status": "not_run", "summary": "Awaiting remote GitHub Actions verification"},
            "verification_mode": "remote_github_actions_only",
            "workflow_dispatched": False,
            "workflow_run_id": None,
            "workflow_url": "",
            "error": "",
            "created_at": int(time.time()),
            "updated_at": int(time.time()),
        }
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO jobs VALUES (?, ?, ?)",
                (job_id, hashlib.sha256(job_secret.encode()).hexdigest(), json.dumps(record)),
            )
        return record, job_secret

    def authorize(self, job_id: str, provided_secret: str) -> bool:
        if not provided_secret:
            return False
        with self._lock:
            row = self._db.execute("SELECT token_hash FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return bool(row) and hmac.compare_digest(row[0], hashlib.sha256(provided_secret.encode()).hexdigest())

    def update(self, job_id: str, **fields) -> dict | None:
        with self._lock, self._db:
            row = self._db.execute("SELECT record FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            record = json.loads(row[0])
            record.update(redact_secrets_recursive(fields), updated_at=int(time.time()))
            if record["status"] in ("completed", "failed") and "finished_at_ns" not in record:
                record["finished_at_ns"] = time.time_ns()
            self._db.execute("UPDATE jobs SET record = ? WHERE id = ?", (json.dumps(record), job_id))
            if record["status"] in ("completed", "failed"):
                self._db.execute(
                    "DELETE FROM jobs WHERE id IN (SELECT id FROM jobs "
                    "WHERE json_extract(record, '$.status') IN ('completed','failed') "
                    "ORDER BY COALESCE(json_extract(record, '$.finished_at_ns'), "
                    "json_extract(record, '$.updated_at') * 1000000000) DESC, "
                    "rowid DESC LIMIT -1 OFFSET ?)", (self.max_jobs,)
                )
            return record

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT record FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return json.loads(row[0]) if row else None


def verify_access_token(headers, expected_token: str | None = None) -> bool:
    """Check X-RepoPilot-Token or Bearer token when REPOPILOT_ACCESS_TOKEN is set."""
    expected = expected_token if expected_token is not None else os.getenv("REPOPILOT_ACCESS_TOKEN", "")
    if not expected:
        return False
    provided = headers.get("X-RepoPilot-Token", "")
    if not provided:
        auth = headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            provided = auth[7:].strip()
    return bool(provided) and hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


_GITHUB_ERROR_MESSAGES = {
    "Bad credentials",
    "Not Found",
    "Resource not accessible by personal access token",
    "Resource not accessible by integration",
    "Validation Failed",
    "Workflow does not have 'workflow_dispatch' trigger",
}


class GitHubRequestError(RuntimeError):
    """Safe diagnostic for an HTTP failure in a known GitHub operation."""

    def __init__(self, operation: str, error: urllib.error.HTTPError):
        self.operation = operation
        self.status_code = error.code
        self.request_id = (error.headers or {}).get("X-GitHub-Request-Id", "")
        if not re.fullmatch(r"[0-9A-Fa-f:]{1,96}", self.request_id):
            self.request_id = ""
        message = ""
        try:
            payload = json.loads(error.read(4096))
            if isinstance(payload, dict) and isinstance(payload.get("message"), str):
                candidate = payload["message"]
                if candidate in _GITHUB_ERROR_MESSAGES:
                    message = candidate
                elif candidate.startswith("API rate limit exceeded"):
                    message = "API rate limit exceeded"
        except (ValueError, OSError):
            pass
        finally:
            error.close()
        details = f"GitHub {operation} failed (HTTP {self.status_code})"
        super().__init__(f"{details}. {message}." if message else f"{details}.")


def _open_github(client, request, *, operation: str, timeout: int):
    try:
        return client.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise GitHubRequestError(operation, exc) from None


def resolve_issue_and_base_sha(
    owner: str,
    repo: str,
    number: int,
    *,
    github_token: str | None = None,
    opener=None,
) -> tuple[str, str]:
    """Fetch public issue title (rejecting PRs) and immutable default-branch HEAD SHA."""
    client = opener or build_safe_opener()
    token = github_token if github_token is not None else os.getenv("GITHUB_TOKEN", "")
    base_headers = {"Accept": "application/vnd.github+json", "User-Agent": "RepoPilot-Space/2.3"}
    if token:
        base_headers["Authorization"] = f"Bearer {token}"

    issue_req = urllib.request.Request(
        f"https://api.github.com/repos/{owner}/{repo}/issues/{number}",
        headers=base_headers,
        method="GET",
    )
    with _open_github(client, issue_req, operation="issue_lookup", timeout=12) as resp:
        issue_raw = resp.read(150_001)
    if len(issue_raw) > 150_000:
        raise ValueError("Issue payload exceeded 150 KB")
    issue_data = json.loads(issue_raw.decode("utf-8"))
    if "pull_request" in issue_data:
        raise ValueError("Target URL is a Pull Request, not an Issue")
    title = redact_secrets(str(issue_data.get("title") or "")[:200])
    if (owner, repo, number) in DEMO_TARGETS and number in CASE_BASES:
        return title, CASE_BASES[number]

    repo_req = urllib.request.Request(
        f"https://api.github.com/repos/{owner}/{repo}",
        headers=base_headers,
        method="GET",
    )
    with _open_github(client, repo_req, operation="repository_lookup", timeout=12) as resp:
        repo_data = json.loads(resp.read(100_000).decode("utf-8"))
    branch = str(repo_data.get("default_branch") or "main")

    ref_req = urllib.request.Request(
        f"https://api.github.com/repos/{owner}/{repo}/git/ref/heads/{branch}",
        headers=base_headers,
        method="GET",
    )
    with _open_github(client, ref_req, operation="branch_lookup", timeout=12) as resp:
        ref_data = json.loads(resp.read(50_000).decode("utf-8"))
    sha = str(ref_data["object"]["sha"])
    if not _SHA_RE.match(sha):
        raise ValueError(f"Invalid commit SHA resolved: {sha!r}")
    return title, sha


def dispatch_remote_verification(
    owner: str,
    repo: str,
    number: int,
    base_sha: str,
    job_id: str,
    *,
    github_token: str | None = None,
    opener=None,
    workflow_ref: str = "main",
) -> tuple[bool, str]:
    """Dispatch GitHub Actions workflow with target_repo, issue_number, base_sha, and job_id."""
    token = github_token if github_token is not None else os.getenv("GITHUB_TOKEN", "")
    if ((owner, repo, number) not in DEMO_TARGETS or not _SHA_RE.fullmatch(base_sha)
            or not _JOB_ID_RE.fullmatch(job_id)):
        raise ValueError("The hosted demo only runs the calculator fixture and invoice fixture")
    if base_sha != CASE_BASES.get(number, base_sha):
        raise ValueError("The invoice fixture must use its original buggy commit")
    runner_repo = RUNNER_REPO
    workflow = WORKFLOW
    if not token:
        raise RuntimeError("GITHUB_TOKEN is required to dispatch remote GitHub Actions verification")

    url = f"https://api.github.com/repos/{runner_repo}/actions/workflows/{workflow}/dispatches"
    body = json.dumps({
        "ref": workflow_ref,
        "inputs": {
            "provider": "ollama",
            "target_repo": f"{owner}/{repo}",
            "issue_number": str(number),
            "base_sha": base_sha,
            "job_id": job_id,
        },
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "RepoPilot-Space/2.3",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": GITHUB_VERSION,
        },
        method="POST",
    )
    client = opener or build_safe_opener()
    with _open_github(client, req, operation="workflow_dispatch", timeout=15) as resp:
        if resp.status == 200:
            payload = json.loads(resp.read(16_384))
            run_id = payload.get("workflow_run_id") if isinstance(payload, dict) else None
            if type(run_id) is int and run_id > 0:
                return True, f"https://github.com/{runner_repo}/actions/runs/{run_id}"
        if resp.status in (200, 204):
            return True, f"https://github.com/{runner_repo}/actions/workflows/{workflow}"
    raise RuntimeError("GitHub Actions dispatch failed")


class _ArtifactRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or not host.endswith((".blob.core.windows.net", ".githubusercontent.com"))):
            raise ValueError("Unexpected artifact download destination")
        redirect = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirect is not None:
            redirect.remove_header("Authorization")
        return redirect


def poll_and_fetch_result(
    runner_repo: str,
    job_id: str,
    *,
    target_repo: str = "",
    base_sha: str = "",
    issue_number: int | None = None,
    run_id: int | None = None,
    github_token: str,
    opener=None,
    artifact_opener=None,
    deadline_seconds: int = 1800,
    poll_interval: float = 5.0,
    on_progress: Callable[[str, int], None] | None = None,
    on_run: Callable[[int], None] | None = None,
) -> dict:
    """Fetch the dispatched run and validate its associated evidence bundle."""
    client = opener or build_safe_opener()
    dl_client = artifact_opener or urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _ArtifactRedirect()
    )
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {github_token}",
        "User-Agent": "RepoPilot-Space/2.3",
    }
    api_root = f"https://api.github.com/repos/{runner_repo}/actions"
    artifact_name = f"repopilot-result-{job_id}"
    started = time.monotonic()
    end_time = started + deadline_seconds
    completed_at = None

    def read(url, operation, client, *, size, timeout):
        # Retry only idempotent reads. Dispatch is a POST and may already
        # have succeeded when a network failure occurs.
        for attempt in range(3):
            remaining = end_time - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("GitHub Actions exceeded the polling deadline")
            request = urllib.request.Request(url, headers=headers)
            try:
                with _open_github(client, request, operation=operation,
                                  timeout=min(timeout, remaining)) as response:
                    return response.read(size)
            except GitHubRequestError as exc:
                if exc.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt == 2:
                    raise
            time.sleep(min(poll_interval, max(0, end_time - time.monotonic())))

    def get_json(url, operation):
        return json.loads(read(url, operation, client, size=500_000, timeout=15))

    while time.monotonic() < end_time:
        if run_id is None:
            url = f"{api_root}/workflows/{WORKFLOW}/runs?event=workflow_dispatch&per_page=15"
            candidates = get_json(url, "workflow_runs").get("workflow_runs", [])
        else:
            try:
                candidates = [get_json(f"{api_root}/runs/{run_id}", "workflow_run")]
            except GitHubRequestError as exc:
                if exc.status_code != 404 or time.monotonic() - started >= 30:
                    raise
                # The dispatch response may precede the run becoming readable.
                candidates = []
        run = next((entry for entry in candidates
                    if entry.get("display_title") == f"RepoPilot demo {job_id}"
                    and type(entry.get("id")) is int
                    and (run_id is None or entry["id"] == run_id)), None)
        if run:
            if run_id is None and on_run:
                on_run(run["id"])
                run_id = run["id"]
            status = run.get("status")
            if status == "completed":
                if on_progress:
                    on_progress("downloading_evidence", 90)
                artifacts = get_json(f"{api_root}/runs/{run['id']}/artifacts", "workflow_artifacts")
                matching = [item for item in artifacts.get("artifacts", [])
                            if item.get("name") == artifact_name and not item.get("expired")]
                if not matching:
                    if completed_at is None:
                        completed_at = time.monotonic()
                    remaining = min(completed_at + 30, end_time) - time.monotonic()
                    if remaining <= poll_interval:
                        raise FileNotFoundError("GitHub Actions finished without a retained report")
                    time.sleep(poll_interval)
                    continue
                artifact_id = matching[0].get("id")
                if type(artifact_id) is not int or artifact_id <= 0:
                    raise ValueError("Invalid artifact id")
                zip_bytes = read(f"{api_root}/artifacts/{artifact_id}/zip", "artifact_download",
                                 dl_client, size=2_000_001, timeout=30)
                if len(zip_bytes) > 2_000_000:
                    raise ValueError("Verification artifact exceeded 2 MB cap")
                digest = matching[0].get("digest")
                if digest and digest != "sha256:" + hashlib.sha256(zip_bytes).hexdigest():
                    raise ValueError("GitHub Actions archive checksum does not match")
                with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
                    target_name = f"{artifact_name}.json"
                    if target_name not in archive.namelist():
                        raise ValueError("Missing verification result inside archive")
                    info = archive.getinfo(target_name)
                    if info.file_size > 1_000_000:
                        raise ValueError("Uncompressed result exceeded size cap")
                    worker_json = archive.read(info)
                    payload = json.loads(worker_json)
                if (not isinstance(payload, dict) or payload.get("job_id") != job_id
                        or (base_sha and payload.get("base_sha") != base_sha)
                        or (target_repo and payload.get("target_repo") != target_repo)
                        or (issue_number is not None and payload.get("issue_number") != issue_number)):
                    raise ValueError("Artifact does not match the submitted issue, commit and run")
                patch = payload.get("patch")
                if not isinstance(patch, str) or hashlib.sha256(patch.encode()).hexdigest() != payload.get("patch_sha256"):
                    raise ValueError("Artifact patch integrity mismatch")
                if payload.get("outcome") == "verified_in_sandbox":
                    if (run.get("conclusion") != "success"
                            or payload.get("model_generated_proposal") is not True or not patch):
                        raise ValueError("Artifact could not establish a verified model repair")
                    check_worker_report(payload)
                payload["worker_report_sha256"] = hashlib.sha256(worker_json).hexdigest()
                payload["workflow_run_id"] = run["id"]
                payload["workflow_url"] = f"https://github.com/{runner_repo}/actions/runs/{run['id']}"
                return redact_secrets_recursive(payload)
            if on_progress:
                on_progress(f"github_actions_{status}", 75 if status == "in_progress" else 60)
        if time.monotonic() + poll_interval >= end_time:
            break
        time.sleep(poll_interval)

    raise TimeoutError("GitHub Actions exceeded the polling deadline")


def summarize_test(result: dict) -> dict:
    output = str(result.get("output") or "")
    code = result.get("exit_code")
    return {"status": f"exit_{code}" if code is not None else "not_run",
            "summary": output, "count": test_count(output)}


def format_markdown_report(job: dict) -> str:
    """Render a sanitized downloadable Markdown engineering report."""
    lines = [
        "# RepoPilot repair report", "",
        f"- Job ID: `{job['job_id']}`",
        f"- Issue: {job['issue_url']}",
        f"- Base commit: `{job.get('base_sha') or 'N/A'}`",
        f"- Status: `{job['status']}` (`{job['stage']}`)",
        f"- Workflow: {job.get('workflow_url') or 'N/A'}",
        f"- Model: {job.get('evidence', {}).get('model', 'N/A')}",
    ]
    evidence = job.get("evidence", {})
    for label, field in (("Patch SHA-256", "patch_sha256"), ("Worker report SHA-256", "worker_report_sha256")):
        if evidence.get(field):
            lines.append(f"- {label}: `{evidence[field]}`")
    if job.get("failed_stage"):
        lines.append(f"- Failure: {job.get('failure_category', '')} / {job['failed_stage']}")
    if job.get("error"):
        lines.append(f"- Diagnostic: {job['error']}")

    def append_block(title, body, language="text"):
        fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", body)), default=0))
        lines.extend(("", f"## {title}", "", fence + language, body or "No output", fence))

    for name, key in (("Original suite", "baseline_tests"), ("Failing reproduction", "before_tests"),
                      ("Patched suite and regressions", "after_tests")):
        test = job.get(key, {})
        append_block(name, f"{test.get('status', 'not_run')}\n{test.get('summary', '')}")
    independent = job.get("evidence", {}).get("independent_regression")
    if independent:
        for title, key in (("Independent original suite", "baseline"),
                           ("Independent failing reproduction", "before"),
                           ("Independent patched suite", "after")):
            if key in independent:
                append_block(title, independent[key].get("output", ""))
    append_block("Model diff", job.get("patch") or "", "diff")
    return redact_secrets("\n".join(lines) + "\n")


def make_handler(
    store: JobStore,
    limiter: RateLimiter,
    quota: PersistentDailyQuota,
    *,
    max_concurrent_jobs: int = 3,
    allowed_target: tuple[str, str, int] | None = None,
    issue_resolver: Callable = resolve_issue_and_base_sha,
    verifier_dispatcher: Callable = dispatch_remote_verification,
    result_poller: Callable = poll_and_fetch_result,
    allowed_targets: frozenset | None = DEMO_TARGETS,
    operator_runner=None,
):
    """Build HTTP request handler with bounded concurrency and per-job authorization."""
    concurrency_sem = threading.BoundedSemaphore(value=max_concurrent_jobs)
    cancellations = {}
    cancellation_lock = threading.Lock()

    def apply_result(job_id, evidence, workflow_url=""):
        outcome = evidence.get("outcome", "")
        store.update(
            job_id, status="completed" if outcome == "verified_in_sandbox" else "failed",
            stage=outcome or "verification_finished", progress=100, outcome=outcome,
            base_sha=evidence.get("base_sha") or (store.get(job_id) or {}).get("base_sha", ""),
            failed_stage=evidence.get("failed_stage", ""), failure_category=evidence.get("failure_category", ""),
            error=evidence.get("error", ""), patch=evidence.get("patch", ""),
            baseline_exit_code=evidence.get("baseline", {}).get("exit_code"),
            baseline_tests=summarize_test(evidence.get("baseline", {})),
            before_tests=summarize_test(evidence.get("before_tests", evidence.get("before", {}))),
            after_tests=summarize_test(evidence.get("after_tests", evidence.get("after", {}))),
            model_generated_proposal=evidence.get("model_generated_proposal") is True,
            workflow_run_id=evidence.get("workflow_run_id"),
            workflow_url=evidence.get("workflow_url") or workflow_url, evidence=evidence,
        )

    def work(job: dict, resume: bool = False) -> None:
        job_id = job["job_id"]
        owner, repo = job["repo"].split("/")
        number = job["issue_number"]
        workflow_url = job["workflow_url"]
        try:
            if operator_runner is not None:
                def progress(**fields):
                    store.update(job_id, status="running", **fields)

                progress(stage="resolving_base_sha", progress=10)
                evidence = operator_runner(job, progress, cancellations[job_id].is_set)
                apply_result(job_id, evidence)
                return
            if resume:
                base_sha, run_id = job["base_sha"], job["workflow_run_id"]
            else:
                store.update(job_id, status="running", stage="resolving_base_sha", progress=15)
                title, base_sha = issue_resolver(owner, repo, number)
                store.update(job_id, issue_title=title, base_sha=base_sha,
                             stage="dispatching_github_actions", progress=35)
                dispatched, workflow_url = verifier_dispatcher(owner, repo, number, base_sha, job_id)
                if not dispatched:
                    raise RuntimeError("GitHub Actions did not accept the dispatch")
                run_url = f"https://github.com/{RUNNER_REPO}/actions/runs/"
                match = re.fullmatch(re.escape(run_url) + r"([1-9][0-9]*)", workflow_url)
                run_id = int(match[1]) if match else None
                store.update(job_id, status="verifying", stage="polling_github_actions", progress=55,
                             workflow_dispatched=True, workflow_url=workflow_url, workflow_run_id=run_id)

            def remember_run(identified_run):
                store.update(job_id, workflow_run_id=identified_run,
                             workflow_url=f"https://github.com/{RUNNER_REPO}/actions/runs/{identified_run}")

            evidence = result_poller(
                RUNNER_REPO, job_id, target_repo=job["repo"], base_sha=base_sha, issue_number=number,
                run_id=run_id, github_token=os.getenv("GITHUB_TOKEN", ""),
                deadline_seconds=int(os.getenv("REPOPILOT_JOB_DEADLINE_SECONDS", "1800")),
                on_progress=lambda stage, percent: store.update(job_id, stage=stage, progress=percent),
                on_run=remember_run,
            )
            apply_result(job_id, evidence, workflow_url)
        except GitHubRequestError as exc:
            print(json.dumps({"event": "github_request_failed", "job_id": job_id,
                              "operation": exc.operation, "status_code": exc.status_code,
                              "github_request_id": exc.request_id}), file=sys.stderr, flush=True)
            hint = ""
            if exc.status_code == 401:
                hint = " Replace the expired or invalid server GitHub token."
            elif exc.status_code in (403, 404):
                hint = " Check repository access, Issues/Contents read, and Actions read/write on the server token."
            elif exc.status_code == 422:
                hint = " Check that the workflow is enabled on main and accepts this fixture's inputs."
            store.update(job_id, status="failed", stage="error", progress=100,
                         failed_stage=exc.operation, failure_category="setup", error=str(exc) + hint)
        except TimeoutError:
            store.update(job_id, status="failed", stage="error", progress=100,
                         failed_stage="workflow_polling", failure_category="setup",
                         error="GitHub Actions polling deadline reached (TimeoutError). Check the workflow run for late results.")
        except FileNotFoundError:
            store.update(job_id, status="failed", stage="error", progress=100,
                         failed_stage="workflow_artifacts", failure_category="setup",
                         error="GitHub Actions finished without a retained artifact. Check the workflow logs.")
        except Exception as exc:
            store.update(job_id, status="failed", stage="error", progress=100,
                         failed_stage="operator_verification" if operator_runner else "remote_verification",
                         failure_category="setup",
                         error=f"Verification could not load evidence ({type(exc).__name__}). Review the worker logs.")
        finally:
            with cancellation_lock:
                cancellations.pop(job_id, None)
            concurrency_sem.release()

    for pending in store.pending():
        if operator_runner is None and pending["workflow_dispatched"] and concurrency_sem.acquire(blocking=False):
            threading.Thread(target=work, args=(pending, True), daemon=True).start()
        else:
            store.update(pending["job_id"], status="failed", stage="interrupted", progress=100,
                         failure_category="setup", error="The service restarted. Check GitHub Actions before retrying.")

    class RepoPilotHandler(BaseHTTPRequestHandler):
        server_version = "RepoPilotSpace/2.3"

        def log_message(self, format, *args) -> None:  # noqa: A002
            return

        def _send_security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; frame-ancestors 'self' https://huggingface.co; style-src 'self' 'unsafe-inline'; script-src 'self'",
            )

        def _send_json(self, code: int, payload: dict, extra_headers: dict | None = None) -> None:
            body = json.dumps(redact_secrets_recursive(payload)).encode("utf-8")
            self.send_response(code)
            self._send_security_headers()
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _client_ip(self) -> str:
            # Never trust X-Forwarded-For unless explicitly enabled behind a trusted proxy
            if os.getenv("REPOPILOT_TRUST_PROXY") == "1" and self.client_address[0] in ("127.0.0.1", "::1"):
                forwarded = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
                if forwarded:
                    return forwarded
            return self.client_address[0]

        def _authorize_job(self, job_id: str) -> bool:
            if not verify_access_token(self.headers):
                return False
            if operator_runner is not None:
                return True
            job_tok = self.headers.get("X-Job-Token", "")
            return store.authorize(job_id, job_tok)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html", "/static/repair.js"):
                script = path == "/static/repair.js"
                content = (_STATIC_DIR / ("repair.js" if script else "index.html")).read_bytes()
                self.send_response(200)
                self._send_security_headers()
                self.send_header("Content-Type", ("text/javascript" if script else "text/html") + "; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return

            if path == "/health":
                operator_token_configured = bool(os.getenv("REPOPILOT_ACCESS_TOKEN"))
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "model": MODEL,
                        "github_actions_configured": bool(os.getenv("GITHUB_TOKEN")),
                        "auth_required": operator_token_configured,
                        "operator_token_configured": operator_token_configured,
                        "sandbox_mode": "operator_restricted_docker" if operator_runner else "remote_only_no_local_exec",
                        **({"operator_mode": True, "model_configured": bool(
                            os.getenv("REPOPILOT_MODEL") and os.getenv("REPOPILOT_BASE_URL")
                        )} if operator_runner else {}),
                    },
                )
                return

            if path == "/api/jobs" and operator_runner is not None:
                if not verify_access_token(self.headers):
                    self._send_json(401, {"error": "Valid X-RepoPilot-Token required"})
                    return
                self._send_json(200, {"jobs": store.summaries()})
                return

            if path.startswith("/api/jobs/"):
                parts = path.strip("/").split("/")
                if len(parts) not in (3, 4) or not _JOB_ID_RE.match(parts[2]):
                    self._send_json(404, {"error": "Job not found"})
                    return
                job_id = parts[2]
                qs = parse_qs(parsed.query)
                if not self._authorize_job(job_id):
                    self._send_json(403, {"error": "Valid access and X-Job-Token required"})
                    return
                job = store.get(job_id)
                if job is None:
                    self._send_json(404, {"error": "Job not found"})
                    return
                if len(parts) == 4 and parts[3] == "report":
                    fmt = qs.get("format", ["md"])[0]
                    if fmt == "json":
                        self._send_json(
                            200,
                            job,
                            {"Content-Disposition": f'attachment; filename="repopilot-{job_id}.json"'},
                        )
                        return
                    if fmt not in ("md", "diff"):
                        self._send_json(400, {"error": "Report format must be md, json or diff"})
                        return
                    if fmt == "diff":
                        patch = job.get("patch") or ""
                        if not patch:
                            self._send_json(404, {"error": "This run has no downloadable patch"})
                            return
                        data = patch.encode("utf-8")
                        expected = job.get("evidence", {}).get("patch_sha256")
                        if expected and hashlib.sha256(data).hexdigest() != expected:
                            self._send_json(409, {"error": "Patch checksum does not match the recorded evidence"})
                            return
                    else:
                        data = format_markdown_report(job).encode("utf-8")
                    media_type = "text/plain" if fmt == "diff" else "text/markdown"
                    self.send_response(200)
                    self._send_security_headers()
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Type", f"{media_type}; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="repopilot-{job_id}.{fmt}"')
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if len(parts) == 3:
                    self._send_json(200, job)
                    return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            match = re.fullmatch(r"/api/jobs/([a-f0-9]{16})/cancel", path)
            if operator_runner is not None and match:
                job_id = match[1]
                if not self._authorize_job(job_id):
                    self._send_json(403, {"error": "Valid operator token required"})
                    return
                with cancellation_lock:
                    event = cancellations.get(job_id)
                    if event is not None:
                        event.set()
                self._send_json(202 if event is not None else 409, {
                    "message": "Cancellation requested" if event is not None else "Job is no longer active"
                })
                return
            if path != "/api/jobs":
                self._send_json(404, {"error": "Not found"})
                return
            if not verify_access_token(self.headers):
                self._send_json(401, {"error": "Valid X-RepoPilot-Token required"})
                return
            if operator_runner is None and not os.getenv("GITHUB_TOKEN"):
                self._send_json(503, {"error": "Configure the server GitHub Actions token before requesting a run"})
                return
            allowed, retry_after = limiter.allow(self._client_ip())
            if not allowed:
                self._send_json(
                    429,
                    {"error": f"Rate limit exceeded; retry after {retry_after}s"},
                    {"Retry-After": str(retry_after)},
                )
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 8192:
                    raise ValueError("Request body must be 1..8192 bytes")
                self.connection.settimeout(10)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("Expected a JSON object")
                owner, repo, number = parse_github_issue_url(body.get("issue_url", ""))
            except (ValueError, OSError, RecursionError):
                self._send_json(400, {"error": "Invalid issue request"})
                return

            target = (owner, repo, number)
            if operator_runner is not None:
                if body.get("authorized") is not True or (
                        owner.lower(), repo.lower(), number) not in operator_runner.authorizations:
                    self._send_json(403, {"error": "Confirm authorization and register this exact issue in the operator allowlist"})
                    return
                if not (os.getenv("REPOPILOT_MODEL") and os.getenv("REPOPILOT_BASE_URL")):
                    self._send_json(503, {"error": "Configure the operator model before running repairs"})
                    return
            elif ((allowed_targets is not None and target not in allowed_targets)
                  or (allowed_target is not None and target != allowed_target)):
                self._send_json(403, {"error": "Hosted repairs support calculator issue #1 and invoice issue #3"})
                return
            if not concurrency_sem.acquire(blocking=False):
                self._send_json(503, {"error": "Server at max concurrent job capacity; retry shortly"})
                return
            try:
                ok_quota, _ = quota.consume()
            except (OSError, ValueError, TypeError):
                concurrency_sem.release()
                self._send_json(503, {"error": "Persistent quota storage unavailable; failing closed"})
                return
            if not ok_quota:
                concurrency_sem.release()
                self._send_json(429, {"error": "Daily global execution quota reached"})
                return

            try:
                job, job_secret = store.create(
                    f"https://github.com/{owner}/{repo}/issues/{number}", owner, repo, number
                )
            except sqlite3.Error:
                concurrency_sem.release()
                self._send_json(503, {"error": "Run history storage is unavailable"})
                return
            job_id = job["job_id"]

            if operator_runner is not None:
                job = store.update(job_id, verification_mode="operator_docker",
                                   before_tests={"status": "not_run", "summary": "Awaiting restricted Docker verification"},
                                   after_tests={"status": "not_run", "summary": "Awaiting restricted Docker verification"})
                with cancellation_lock:
                    cancellations[job_id] = threading.Event()

            threading.Thread(target=work, args=(job,), daemon=True).start()
            response_payload = dict(job)
            response_payload["job_token"] = job_secret
            self._send_json(202, response_payload)

    return RepoPilotHandler


def main() -> None:
    port = int(os.getenv("PORT", "7860"))
    state_dir = Path(os.getenv("REPOPILOT_STATE_DIR", "/tmp/repopilot"))
    store = JobStore(max_jobs=100, state_path=state_dir / "jobs.sqlite3")
    limiter = RateLimiter(
        max_requests=int(os.getenv("REPOPILOT_RATE_LIMIT_MAX", "5")),
        window_seconds=int(os.getenv("REPOPILOT_RATE_LIMIT_WINDOW", "600")),
    )
    quota = PersistentDailyQuota(
        state_path=Path(os.getenv("REPOPILOT_QUOTA_PATH", str(state_dir / "quota.json"))),
        max_daily_jobs=int(os.getenv("REPOPILOT_DAILY_QUOTA", "50")),
    )
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(store, limiter, quota))
    server.serve_forever()


if __name__ == "__main__":
    main()
