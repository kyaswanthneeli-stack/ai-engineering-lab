"""Bounded, operator-authorized jobs for public Python repositories."""
from __future__ import annotations

from dataclasses import replace
from functools import partial
from hashlib import sha256
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
from stat import S_ISDIR, S_ISREG
from tempfile import TemporaryDirectory
from urllib.parse import quote
from urllib.request import Request
from zipfile import ZipFile

from .engine import execute, VerificationError
from .github_issue import fetch_public_issue, ISSUE_URL
from .inference_resilience import build_safe_opener
from .planner import propose, ProposalError, ProviderError
from .review import review_proposal
from .sandbox import run_tests
from .security import redact_secrets, redact_secrets_recursive
from .spec import IssueSpec

_SHA = re.compile(r"[0-9a-f]{40}")
_COMMAND = ("python", "-m", "unittest", "discover", "-s", "tests", "-v")
_MAX_ARCHIVE = 8 * 1024 * 1024
_MAX_EXPANDED = 32 * 1024 * 1024
_MAX_ENTRIES = 2500


class Cancelled(Exception):
    pass


class SetupError(ValueError):
    pass


def load_authorizations(path: Path) -> dict[tuple[str, str, int], str | None]:
    """Map authorized issue URLs to an optional operator-reviewed historical pin."""
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not 1 <= len(config) <= 50:
        raise ValueError("Authorize 1 to 50 exact public issue URLs")
    result = {}
    for url, revision in config.items():
        match = ISSUE_URL.fullmatch(url)
        if not match or len(url) > 250 or (revision is not None and (
                not isinstance(revision, str) or not _SHA.fullmatch(revision))):
            raise ValueError("Authorization requires a GitHub issue URL and null or a full commit SHA")
        owner, repo, number = match.groups()
        if owner in (".", "..") or repo in (".", "..") or len(number) > 8:
            raise ValueError("Invalid repository or issue in authorization")
        key = owner.lower(), repo.lower(), int(number)
        if key in result:
            raise ValueError("Duplicate authorized issue")
        result[key] = revision
    return result


def _download(url: str, limit: int) -> bytes:
    req = Request(url, headers={"User-Agent": "RepoPilot operator", "Accept": "application/vnd.github+json"})
    client = build_safe_opener(allow_env_proxy=True)
    with client.open(req, timeout=15) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise SetupError("GitHub response exceeded the configured size limit")
    return data


def resolve_public_source(owner: str, repo: str, approved_pin: str | None) -> str:
    endpoint = f"https://api.github.com/repos/{owner}/{repo}"
    info = json.loads(_download(endpoint, 100_000))
    if (info.get("private") is not False or info.get("visibility") != "public"
            or str(info.get("full_name", "")).lower() != f"{owner}/{repo}".lower()):
        raise SetupError("Repository is not the authorized public GitHub repository")
    if approved_pin:
        return approved_pin
    branch = info.get("default_branch")
    if not isinstance(branch, str) or not branch:
        raise SetupError("Public repository has no default branch to pin")
    ref = json.loads(_download(f"{endpoint}/git/ref/heads/{quote(branch, safe='/')}", 50_000))
    pin = ref.get("object", {}).get("sha")
    if not isinstance(pin, str) or not _SHA.fullmatch(pin):
        raise SetupError("GitHub did not provide a full source commit")
    return pin


def checkout_archive(owner: str, repo: str, pin: str, destination: Path) -> None:
    """Extract a bounded immutable GitHub archive without links or special files."""
    if not _SHA.fullmatch(pin):
        raise SetupError("A full immutable source commit is required")
    data = _download(f"https://codeload.github.com/{owner}/{repo}/zip/{pin}", _MAX_ARCHIVE)
    with ZipFile(io.BytesIO(data)) as bundle:
        entries = bundle.infolist()
        if len(entries) > _MAX_ENTRIES or sum(e.file_size for e in entries) > _MAX_EXPANDED:
            raise SetupError("Repository archive exceeds file-count or expanded-size limits")
        seen = set()
        root = None
        destination.mkdir()
        for entry in entries:
            path = PurePosixPath(entry.filename)
            if (path.is_absolute() or "\\" in entry.filename or not path.parts
                    or any(part in ("..", ".git") for part in path.parts)):
                raise SetupError("Repository archive contains an unsafe path")
            mode = entry.external_attr >> 16
            if mode & 0o170000 and not (S_ISDIR(mode) if entry.is_dir() else S_ISREG(mode)):
                raise SetupError("Repository archive contains a link or special file")
            root = root or path.parts[0]
            if root != path.parts[0] or (len(path.parts) == 1 and not entry.is_dir()):
                raise SetupError("Repository archive does not contain one project root")
            if len(path.parts) == 1:
                continue
            if path in seen:
                raise SetupError("Repository archive contains duplicate entries")
            seen.add(path)
            output = destination.joinpath(*path.parts[1:])
            if entry.is_dir():
                output.mkdir(parents=True, exist_ok=True)
            else:
                output.parent.mkdir(parents=True, exist_ok=True)
                with output.open("xb") as file:
                    file.write(bundle.read(entry))


def _has_unittest(path: Path) -> bool:
    with path.open("rb") as file:
        return b"unittest" in file.read(65536)


def inspect_python_layout(source: Path) -> dict:
    tests = source / "tests"
    paths = sorted(tests.rglob("test*.py")) if tests.is_dir() else []
    files = sum(1 for _ in source.rglob("*.py"))
    if files > 300:
        raise SetupError("Public operator mode supports up to 300 Python files")
    if not files or not paths:
        raise SetupError("Unsupported test layout: expected Python source and tests/test*.py")
    if not any(_has_unittest(path) for path in paths):
        raise SetupError("Unsupported test runner: this mode currently supports unittest discovery; pytest and tox require a separately supported runner")
    metadata = [name for name in ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "tox.ini")
                if (source / name).is_file()]
    return {"framework": "unittest", "test_command": list(_COMMAND),
            "python_files": files, "test_files": len(paths), "dependency_metadata": metadata}


class OperatorRunner:
    """Keep every attempt in the report and execute only the fixed Docker test command."""

    def __init__(self, authorizations, *, resolver=resolve_public_source, archive=checkout_archive,
                 issue_reader=fetch_public_issue, proposer=partial(propose, max_attempts=1),
                 sandbox=partial(run_tests, output_limit=100_000, source_layout=True)):
        self.authorizations = authorizations
        self.resolver, self.archive, self.issue_reader = resolver, archive, issue_reader
        self.proposer, self.sandbox = proposer, sandbox

    def __call__(self, job, update, cancelled):
        owner, repo = job["repo"].split("/")
        report = {"outcome": "failed", "attempts": [], "issue_id": f"{job['repo']}#{job['issue_number']}",
                  "draft_pr_created": False, "model_generated_proposal": False}
        stage = "issue_lookup"

        def checkpoint():
            if cancelled():
                raise Cancelled

        def test(source, command, *, timeout):
            checkpoint()
            try:
                return self.sandbox(source, command, timeout=timeout)
            finally:
                checkpoint()

        try:
            checkpoint()
            pin = self.resolver(owner, repo, self.authorizations[(owner.lower(), repo.lower(), job["issue_number"])])
            report["base_sha"] = pin
            issue = self.issue_reader(job["issue_url"])
            update(stage="inspecting_repository", progress=20, base_sha=pin, issue_title=issue["title"])
            stage = "inspect_repository"
            with TemporaryDirectory(prefix="repopilot-operator-") as temp:
                root = Path(temp)
                source = root / "source"
                checkpoint()
                self.archive(owner, repo, pin, source)
                report["setup"] = inspect_python_layout(source)
                stage = "baseline_tests"
                update(stage=stage, progress=30)
                baseline = test(source, _COMMAND, timeout=30)
                report["baseline"] = vars(baseline)
                if (baseline.exit_code or baseline.timed_out
                        or not re.search(r"(?m)^Ran [1-9][0-9]* tests? in ", baseline.output)):
                    if "can't start new thread" in baseline.output:
                        raise SetupError("Original suite could not start required threads under restricted Docker (64 process/thread ceiling). The patch was not attempted.")
                    raise SetupError("Original suite did not pass with discovered tests. Review baseline output for dependencies, runtime or discovery issues.")
                feedback, seen = "", set()
                evidence_failure = False
                for number in (1, 2):
                    stage = "model_proposal"
                    update(stage=stage, progress=40 if number == 1 else 70)
                    attempt = {"number": number}
                    report["attempts"].append(attempt)
                    checkpoint()
                    try:
                        spec, meta = self.proposer(source, issue["text"] + feedback, os.getenv("REPOPILOT_MODEL", ""),
                                                   os.getenv("REPOPILOT_BASE_URL", ""), os.getenv("REPOPILOT_API_KEY"))
                        spec = IssueSpec.from_dict({**vars(spec), "test_command": list(spec.test_command)})
                        spec = replace(spec, issue_id=report["issue_id"])
                        payload = {**vars(spec), "test_command": list(spec.test_command)}
                        if redact_secrets_recursive(payload) != payload:
                            raise ProposalError("A proposal contained redacted material and cannot be verified verbatim")
                        report.update(model_generated_proposal=True)
                        attempt.update(model=str(meta.get("model", ""))[:100], proposal=payload,
                                       context_files=meta.get("context_files", []))
                        digest = sha256(spec.patch.encode()).hexdigest()
                        if digest in seen:
                            raise ProposalError("Duplicate source patch")
                        seen.add(digest)
                        if review_proposal(spec)["status"] == "blocked":
                            raise ProposalError("Static proposal review blocked execution")
                        report.update(patch=spec.patch, patch_sha256=digest, proposal=payload,
                                      model=attempt["model"], context_files=attempt["context_files"])
                        stage = "sandbox_verification"
                        update(stage=stage, progress=60 if number == 1 else 85)
                        verification_path = root / f"attempt-{number}.json"
                        verification = execute(source, spec, verification_path, runner=test)
                    except ProviderError as exc:
                        attempt.update(error=redact_secrets(str(exc))[:350], failure_category="provider")
                        report.update(failed_stage=stage, failure_category="provider", error=attempt["error"])
                        break
                    except (ProposalError, VerificationError) as exc:
                        attempt["error"] = str(exc)[:350]
                        if isinstance(exc, VerificationError) and verification_path.is_file():
                            evidence_failure = True
                            verification = json.loads(verification_path.read_bytes())
                            attempt["verification"] = verification
                            report.update({k: v for k, v in verification.items() if k != "issue_id"})
                            if verification.get("failure_category") == "setup":
                                break
                            log = verification.get("after", verification.get("before", {})).get("output", "")
                            feedback = "\n\nEarlier candidate failed verification. Diagnostic excerpt:\n" + redact_secrets(log)[-850:]
                        else:
                            feedback = ("\n\nEarlier candidate was rejected. Correct its proposal format and create "
                                        "a different source patch if verification failed. Diagnostic: "
                                        + redact_secrets(str(exc))[:300])
                            if not evidence_failure:
                                report.update(error=str(exc)[:350], failed_stage=stage, failure_category="candidate")
                        continue
                    attempt["verification"] = verification
                    report.update(verification)
                    break
        except Cancelled:
            report.update(outcome="cancelled", failed_stage=stage, error="Cancelled by the operator")
        except Exception as exc:
            report.update(failed_stage=stage, failure_category="setup",
                          error=str(exc)[:350] if isinstance(exc, SetupError) else
                          f"{type(exc).__name__}: {stage.replace('_', ' ')} failed; check public source access, Docker or the configured provider.")
        return redact_secrets_recursive(report)
