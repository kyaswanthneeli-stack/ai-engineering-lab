# RepoPilot independent completion review

**Reviewed 5 December 2026.** Production revision tested: `558d53d7836c38a7050285ead4f15c55efe8b23d` (`main` at checkout). QA branch: `qa/repopilot-completion`. The separate historical checkout at `a732ed2090e4c3188c2642f721cc48d9938d2f51` passed 384 tests. The current checkout passed 375 existing tests and 11 independent acceptance tests. Both counts are from fresh Python 3.12.16 editable installs followed by `python -m unittest discover -s tests -q`. The counts are specific to their revisions.

## Findings from the independent baseline

| Priority | Reproduction | Expected | Observed and evidence |
| --- | --- | --- | --- |
| P1 | Archive the invoice fixture at `a5fe9d8ce292d1283ee12dea9e8f950861004e7c`. Run the independent invoice suite in `tests/acceptance/test_fixture_replay.py` with the reference patch from `examples/invoice-multifile-issue.json`. | A valid one-shot iterator produces the same total as its list equivalent. | `invoice_total(iter([10, 5]), 0.1)` returns `0.0` instead of `16.5`. The reference patch traverses the iterator for validation before summing it. Fresh exits were 0/1/1. Substituting the archived worker patch gave 0/1/0 with all six tests passing. Correct the reference patch and add iterator coverage to its reproduction. |
| P2 | Open a completed browser job and download both report formats. Compare the printed base SHA and patch evidence. | A portable report identifies the exact patch by SHA-256. A reviewer can save the exact bytes from the report or a patch download. | JSON contains `evidence.patch_sha256` and exact `patch` bytes. The runtime Markdown has the base SHA and displayed diff but omits the patch checksum. The UI has Markdown and JSON download buttons and a patch preview. For an exact `.patch`, extract the JSON field as bytes. Print the checksum in runtime Markdown. A dedicated download is secondary to preserving exact bytes. |
| P2 | Run the timeout case in `test_worker_timeout_failure_and_successful_retry`. Open the timed-out run again after the worker would have finished. | The terminal report identifies the failed stage and the operator can reconcile a late result against the original run ID. | Local replay confirmed a terminal `setup` error with a workflow ID but an empty `failed_stage`. The handler only resumes pending jobs from SQLite, so reopening a terminal timeout polls the stored failure. A new submission succeeds in the test. Set the timeout stage and either support late reconciliation or explicitly document manual retrieval and review from Actions. |
| P3 | Start `python hf_space/app.py` with no environment secrets and read `/health`. Follow `hf_space/README.md` when a wrong token is used to reopen a stored run. | Health flags and troubleshooting explain how the service responds. | `/health` returned 200, `status: ok`, and `auth_required: false`, while submission still returned 401 because the service fails closed. With an operator token configured, wrong-token submission gives 401 and unauthorized report or job retrieval gives 403. Clarify the health field and add the history/report case to troubleshooting. |

### Integration follow-up

The corrected invoice reference patch consumes each item once and tests a
valid iterator. CI verifies the corrected reference patch in restricted
Docker against the pinned buggy fixture even though the fixture at HEAD has
already been repaired. Hosted Markdown includes patch and worker hashes,
and the exact patch has its own download. Timeout and missing-artifact
reports identify the failed stage and retain the workflow link for manual
reconciliation. Health reports `operator_token_configured` and the API
continues to require authorization for submissions and job downloads.

### Verification evidence

| Check | Status | Fresh observation |
| --- | --- | --- |
| Clean install, CLI startup, package gate | Pass | Editable install succeeded. The existing `ci/package_candidate.sh` built wheel/source artifacts, installed the wheel in a new environment with `--no-index --no-deps`, ran CLI help and doctor, and verified all package checksums. The calculator index command ran. Doctor identified absent Docker/provider configuration. |
| Host startup and unauthenticated submission | Pass | Ran the image entry point directly as a Python process. Home page served the repair UI, `GET /health` returned 200, and unauthenticated `POST /api/jobs` returned 401. Container build and launch were outside the local environment's Docker capabilities. |
| Calculator #1 | Pass | Exact archived patch SHA-256 `92663a15eb52479a3da8b7b111a926e23f6e51a294b4d2072f6da8c7d53e0b5d`. Fresh local execution against both the QA revision and original source `6d8f12a9a1a5dad50d077e21c5dfe4b11879ea52` produced exits 0/1/0. Before showed `ZeroDivisionError not raised`. |
| Invoice #3 | Pass for archived worker patch. Fail for bundled reference patch. | Fresh local execution against `a5fe9d8ce292d1283ee12dea9e8f950861004e7c`. Baseline passed. The independent suite reproduced floating-point differences `0.33000000000000007 != 0.33` and `0.30000000000000004 != 0.3` plus the missing `ValueError`. The exact archived two-file patch passed all six tests. The bundled reference diff failed the iterator test. |
| Real bug vs. environment error | Pass | In the fresh calculator replay an injected missing dependency produced `ModuleNotFoundError`. The verifier recorded it, rejected it as reproduction evidence, and did not execute the after stage. The original fixture assertions passed after the archived diffs. |
| Browser progress, error, history, reports | Pass, simulated worker | Desktop Linux Chromium at a mobile viewport exercised both URLs. It showed 75% workflow progress and terminal success, wrong-token and missing-artifact errors, same-tab history after reload, diff display, and JSON/Markdown downloads. The existing `ci/browser_repair.py` simulated response check also ran in Chromium. |
| Auth and validation | Pass, local HTTP | Missing/wrong operator token: 401. Malformed payloads: 400. Unsupported issue: 403. Missing/wrong job token on protected reads: 403. Authorized request without a server GitHub token: 503. |
| Worker failures, timeout, retry, restart | Pass for exercised paths, simulated worker | Missing artifact and polling timeout went terminal with the Actions run ID retained. A failed worker report preserved the original assertion and timeout diagnostic. New run succeeded after failure. SQLite restart resumed a previously dispatched job without dispatching it again. Late-result reconciliation remains open. |
| Source and patch integrity | Pass for JSON, gap in Markdown | Downloaded JSON reproduced exact before/after output and pinned commit for both cases. Both downloaded patch hashes matched the exact archived patch bytes. The production artifact reader rejected a mismatched commit and checksum from fake Actions responses. Markdown retained before/after logs and the commit. |
| Deployed operator-token flow, live GitHub dispatch, new Ollama generation, live restricted Docker, private draft publication | Unverified in this review | No deployed operator secrets or Docker daemon were available. There was no fresh cloud job, inference, deployment, or publication. |

The invoice archived patch SHA-256 is `77c7fc82aa12dfc447485cf2348fa7126f04223b9af0552ae57a17031f540060` and is recorded in [the checked-in JSON](../../evidence/v2.3-hosted-invoice.json) at `evidence.patch_sha256`. The acceptance suite recomputes it from the exact UTF-8 diff.

### Archived CI and Actions

- [Current-revision CI](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47346486782) records a successful regular check, including restricted Docker and candidate packaging. Its ordinary hosted browser step uses a simulated response. On a revision where the invoice fixture already contains its regression test, the invoice CI step only checks the patched suite.
- [Current-revision hosted workflow](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47346486111) reports successful calculator worker and invoice browser-dispatch jobs. The browser runs against a CI-local web process and the actual Actions API, distinct from the Render URL.
- The earlier [calculator worker](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/45926620971) and [invoice worker](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47335455199) both report successful verification. The archived invoice reports describe a 7B model, three model-suite assertion failures before and five passing tests after. A separate archived independent suite records five failures before and seven passing tests after. These counts describe those recorded test sets, which differ from this review's six-test replay.
- [Historical-checkpoint CI](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47342773224) also reported success. The 384 count above is from this review's fresh local execution.

### Re-run locally

Run from `repopilot/` in a full-history clone. Use a new Python 3.12 environment.

```sh
python -m pip install -e .
python -m unittest discover -s tests -q
python -m unittest discover -s tests/acceptance -v
python -m pip install playwright
python -m playwright install chromium
REPOPILOT_QA_CHROMIUM=/absolute/path/to/chromium \
  python -m unittest discover -s tests/acceptance -v
```

The browser test is opt-in. This review used Chromium 158.0.8127.0 via a temporary browser package outside the checkout after the executor's system Chromium and the Playwright CDN were unavailable. Fixture replays run only repository-owned code and known patch bytes in temporary copies. Their test subprocesses run locally. The HTTP tests use fake Actions responses and local SQLite.

To extract a downloaded patch without adding a newline or changing its encoding, run `python -c 'import json,sys; sys.stdout.buffer.write(json.load(open(sys.argv[1],encoding="utf-8"))["patch"].encode("utf-8"))' REPORT.json > repair.patch`. Compare `sha256sum repair.patch` with `evidence.patch_sha256` before reviewing or applying it.

## Architecture in brief

1. The web process checks the operator token, allowlists calculator #1 and invoice #3, and resolves the source commit. Invoice pins the known buggy revision because the fixture on `main` is already repaired. Per-job tokens protect status and downloads.
2. GitHub Actions checks out that revision in a disposable worker. The model proposes a diff and a reproduction test. The verifier reviews the proposal and runs the original, failing reproduction, and patched suites in restricted Docker. Invoice also runs an independent regression suite on the same diff.
3. The worker packages the source commit, logs and SHA-256 of the patch into an Actions artifact. The web process polls Actions, checks artifact identity and evidence, stores job state in SQLite, and serves browser progress and downloadable reports. Draft PR publication uses a separately approved CLI operation.

## 90-second recording script

| Time | Screen and narration |
| --- | --- |
| 0–15s | Open the report and show the QA revision. “RepoPilot takes one of two supported GitHub issues, pins a source revision and records what happened before and after a proposed fix.” |
| 15–35s | Open the calculator replay or its local browser result. “The original suite passes. The new test fails with ‘ZeroDivisionError not raised.’ The archived diff changes one file, and the same test passes after applying it in a fresh checkout.” |
| 35–55s | Open the invoice report and scroll across the before log and diff. “The invoice reproduces rounding errors and accepts a negative price. The archived patch changes pricing and checkout. All six tests in this independent local replay pass, including a valid iterator.” |
| 55–75s | In the loopback browser show the progress step, Actions link and a reopened same-tab run. “This browser run uses a simulated worker response carrying archived evidence. Here is the historical GitHub Actions run for the actual worker.” |
| 75–90s | Download JSON and Markdown. Show the JSON source SHA and matched patch hash. “The JSON ties the original failure, the passing tests and the exact patch bytes to the pinned source. We review that evidence before considering a PR.” |

For the recording, use the archived run link or prepared footage for the historical worker and label it on screen. The localhost acceptance runner is available for browser capture without credentials.

## Deployment checklist for the next phase

- [ ] Review the final integration checks for the pinned invoice, Markdown and exact patch downloads, timeout diagnostics and the Actions recovery procedure.
- [ ] Record the host build SHA, worker workflow SHA and case source SHAs. Verify the host and Actions workflow agree on the release branch and artifact schema.
- [ ] Confirm the existing service plan, operator secret, and repository-scoped GitHub token permissions. Inject tokens only through the host's secret settings. Use standard public GitHub-hosted runners and check artifact storage before dispatching.
- [ ] Run calculator #1 and invoice #3 through the deployed HTTPS browser with an authorized operator. Capture progress, original errors, all exit codes, the exact source commits, both report formats and independently computed patch hashes. Archive the paired Actions run and reports.
- [ ] Exercise denied auth, worker failure, timeout and recovery on an approved staging path. Verify whether job history survives a restart with the chosen state storage.
- [ ] If publishing drafts is in the next phase, verify approval-gated draft creation in an authorized disposable repository and inspect the actual GitHub result.
- [ ] Record a known-good rollback revision and state retention expectations. Release sign-off requires evidence for the final revision and deployed configuration.
