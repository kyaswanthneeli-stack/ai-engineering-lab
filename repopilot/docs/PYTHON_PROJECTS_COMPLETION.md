# Public Python operator preview

The published v2.3.0 release and the remote demo keep their existing scope. This development branch adds a supervised, loopback-only UI for approved public Python issues. Run it on a trusted Docker-capable Linux machine you control.

## Setup and walkthrough

Use Python 3.11+, Git, Docker, and a configured OpenAI-compatible model server. Ollama on an already available machine is one zero-cost option. Pull the test image before starting. RepoPilot does not install project dependencies, run project build hooks, or grant test code network access.

```sh
cd repopilot
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
docker pull python:3.12-alpine
export REPOPILOT_BASE_URL=http://127.0.0.1:11434/v1
export REPOPILOT_MODEL=qwen2.5-coder:3b
export REPOPILOT_ACCESS_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python hf_space/operator_app.py --authorize examples/operator-public-issues.json \
  --state-dir "$HOME/.local/share/repopilot"
```

Use a securely saved access token if you need the same credentials across restarts. For providers requiring a key, supply `REPOPILOT_API_KEY` through your environment or secret manager. Public issue text and selected source excerpts go to the configured provider. Keep both keys out of job files.

1. Open `http://127.0.0.1:7860`. Enter the operator token and one explicitly authorized public GitHub issue URL. Confirm permission to inspect the issue and run the tests.
2. The allowlist file maps exact issue URLs to either a reviewed 40-character commit or `null` to pin the default branch at submission time. Edit this file yourself and restart the server when authorizing additional issues.
3. Inspect the pinned source, test setup, progress, and final outcome. Successful jobs show the preserved original assertion output, patched test output, and exact diff. The original suite is the regression suite in this mode. Review the reproduction itself in the JSON report to decide whether it matches the issue. A passing automated check cannot establish semantic correctness for every issue.
4. Download JSON, Markdown and the exact diff. To reopen a run after a restart, enter the token and click **Load saved runs**. The operator preview stores completed reports in SQLite at the supplied state directory and retains the latest 100 terminal jobs. In-flight jobs interrupted by a restart are marked failed and can be submitted again. Back up the state directory before moving it.
5. Draft publication remains separate. Extract `.evidence.proposal` and `.evidence` from a successful JSON report, inspect them against the downloaded diff, and use the existing `draft-pr` CLI only when the maintainer has explicitly approved it and the default branch still matches the verified revision.

```sh
jq '.evidence.proposal' downloaded-report.json > proposal.json
jq '.evidence' downloaded-report.json > verification.json
# Review these files and the exact patch before the separately authorized CLI operation.
# python -m repopilot.cli draft-pr /path/to/pinned-checkout proposal.json verification.json \
#   --remote OWNER/REPO --approve I_APPROVE_DRAFT_PR
```

## Limits and troubleshooting

- The operator UI listens only on loopback. This mode requires a Docker-capable machine with owner-controlled storage. Render's existing free service remains remote-only and its previous server-side records did not survive container replacement.
- Jobs accept up to 8 MiB of GitHub archive data, 32 MiB expanded, 2,500 entries and 300 Python files. Only regular files and directories are extracted. The supported layout uses importable Python code and `unittest` discovery under `tests/`. Repositories that need other interpreters, pytest, missing packages, build hooks, or services may fail setup. The original test output is retained when available.
- One job runs at a time, with up to six submissions per 10 minutes and twelve per day. There are at most two model proposals, with duplicate source patches rejected. Each Docker test invocation has a 30-second timeout. Cancellation stops at the next checkpoint, so an active bounded Docker, model, or GitHub request can finish before cancellation takes effect.
- For `401`, use the operator token. For `403`, check the exact issue allowlist and authorization checkbox. For an unavailable model, check its URL and model name. For setup failures, inspect the reported stage before retrying. No repair or generalized benchmark score is guaranteed.

## Checklist

| Capability | Development status |
| --- | --- |
| Exact issue allowlist, per-run approval, loopback UI and quotas | Implemented. HTTP acceptance checks unauthorized and unlisted submissions. |
| Immutable source, bounded archive and test-layout inspection | Implemented. The external development workflow records each issue and revision. |
| Multi-file generation and baseline → failing reproduction → passing patch | Implemented for supported unittest layouts. Controlled integration uses a deterministic two-file model response. Live-model external outcomes are recorded separately. |
| Progress, bounded retry and cancellation | Implemented. Cancellation is cooperative across bounded stages. |
| Persistent SQLite and retained exact downloads | Implemented on the operator's own storage. The integration test reopens the report after restart. Free Render persistence remains unavailable. |
| Human-approved draft publication | Existing CLI gate remains in place. The UI supplies evidence and never publishes a PR. |
| Public repositories | Attempt log is generated by the development-only Actions workflow. These cases are not a benchmark cohort. |

## First public pass

The [first three pinned attempts](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47727903617/artifacts/16020676111) ran on commit `9f2640300eccc5a9217ccde61a5c310f0e425080` with Qwen2.5-Coder 3B. The archive SHA-256 was `c99cd5b7a44093bda5a3aca23a0ff83d40c7e4cd3bc7f9afa17b2f276446864f`.

| Issue | Pinned source | Observed result |
| --- | --- | --- |
| [more-itertools #1380](https://github.com/more-itertools/more-itertools/issues/1380) | `2fcba76555fe5dec0ccccc6b30e6dda584b288d2` | Baseline ran 940 tests and failed when the suite could not start threads. No patch attempted. |
| [uritemplate #169](https://github.com/python-hyper/uritemplate/issues/169) | `8e46228e5a1ad3f688b21c6b3917d15dd0f7c581` | Baseline passed all 39 tests. Two model replies failed the patch schema. |
| [sniffio #51](https://github.com/python-trio/sniffio/issues/51) | `6996e05d9b9debe32f42f709c8041e744f850478` | Unsupported test layout. No tests or patch attempted. |

The next pass supplies the previous rejection to the model and uses Qwen2.5-Coder 7B on the same free runner. The thread ceiling remains in place. An external repair is counted only when all three test stages pass the evidence gate.

## Second public pass and verified checklist

The [second public attempt archive](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47728415744/artifacts/16020064506) ran on `97b88cd1afd8b279d97d70c994c312ab17841087` with Qwen2.5-Coder 7B. Its SHA-256 was `ee17a88c3a60335fcb88ca18c2a8f5c7e8de1a83d2e1136bf1c07bcd07e4ddda`. The same commits were used for both passes.

| Issue | Second-pass result |
| --- | --- |
| more-itertools #1380 | Baseline ran 940 tests and failed. The report identifies the sandbox thread ceiling. |
| uritemplate #169 | All 39 baseline tests passed. The configured model provider returned an error during proposal generation. The run did not obtain a proposal or reproduce the issue. |
| sniffio #51 | Rejected at static inspection for unsupported test layout. |

**Verified:** 392 local Python tests, 13 acceptance tests with Chromium, and 17 JavaScript tests. The [regular CI run](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47728415755) passed. The [development runner](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47728415744) passed a controlled two-file operator repair in restricted Docker, the admission and cancellation checks, and reopening the report after restart. A separate mobile Chromium smoke test exercised authorization, completion, the JSON download and saved history on the controlled case.

**Blocked:** No verified external repair in these six target invocations across three repositories. No new benchmark was run. Broader test framework and dependency support, thread-heavy suites within the current resource profile, and model-provider reliability remain open. The present model report does not distinguish the provider's exact failure in the second uritemplate pass. Durable storage is available on the operator host. The public free Render demo still has ephemeral storage.
