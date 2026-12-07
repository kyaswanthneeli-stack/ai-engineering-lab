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
