---
title: RepoPilot Cloud Runner
emoji: 🧪
colorFrom: blue
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
license: mit
---

# RepoPilot Cloud Runner

The operator interface supports the project's calculator issue #1 and
invoice issue #3. Both run in GitHub Actions on a disposable worker. The
invoice uses the buggy commit `a5fe9d8ce292d1283ee12dea9e8f950861004e7c`
because its original repair already shipped on `main`. The host verifies
the issue, commit and report before showing a verified result.

## Configuration

Use a fine-grained GitHub token restricted to
`kyaswanthneeli-stack/ai-engineering-lab` as the host's `GITHUB_TOKEN` secret.
Grant Actions write, Issues read and Contents read. Set a separate strong
random `REPOPILOT_ACCESS_TOKEN` secret for the operator. The host uses
GitHub's default branch, so merge the matching web and workflow changes
before deploying. The hosted Docker container needs no Docker daemon or
model credentials.

From the `repopilot/` directory build the image and start it with secrets
already injected in the host environment:

```bash
docker build -t repopilot-space -f hf_space/Dockerfile .
docker run --rm -p 127.0.0.1:7860:7860 \
  -e GITHUB_TOKEN -e REPOPILOT_ACCESS_TOKEN repopilot-space
```

Use a free Render Docker web service with the root `render.yaml` blueprint,
or apply the existing Hugging Face deployment workflow to a CPU Basic Space.
For Hugging Face, set `REPOPILOT_HF_SPACE_ID` and the scoped upload secret
`REPOPILOT_HF_TOKEN` in GitHub, then give the deployed Space its own runtime
secrets. Use the URL shown by the provider. A successful `/health` only
confirms startup and reports whether the operator and GitHub tokens are
configured. Operator access is always required and submission fails closed
when the token is absent. The legacy `auth_required` field mirrors
`operator_token_configured` for existing clients. Keep a successful authenticated browser
run and its matching artifact for release evidence.

## Read and retain evidence

Submit the issue URL and the operator token. Watch for a GitHub Actions run
link, then inspect the original suite, failing reproduction, patched suite,
diff, and independent invoice test output. Download Markdown for review or
JSON for exact evidence and the proposed test. Run history reopens jobs from
the same browser tab after a reload. Enter the operator token again.

The recent 100 jobs are saved in SQLite. Set `REPOPILOT_STATE_DIR` to a
writable persistent mount for state across container replacements. An
interrupted app can reconnect to dispatched jobs when the state survives.
On the current free Render service, the same browser tab kept its run list
after redeploy, but the replaced container's SQLite job record could no
longer be opened. Download the report and exact patch before redeploying.
For a run that reached GitHub Actions, retain its run link so you can recover
the worker artifact independently of the web service. GitHub
Actions artifacts are retained for 90 days under the repository's retention
policy. Download a copy for longer-term retention. These runs use public
fixtures, and their GitHub Actions artifacts are public.

## Troubleshooting

| Symptom | Action |
|---|---|
| Host URL returns 404 | Find the service's actual URL in its hosting dashboard and confirm the correct branch and Docker root. |
| Operator request returns 401 | Enter the exact configured operator token. |
| Reopening a run or downloading a report returns 403 | Re-enter the configured operator token in the tab that submitted the job. The run also requires the job token stored in that tab. |
| GitHub request returns 401 | Rotate the host GitHub token in the host's secret settings. |
| GitHub request returns 403 or 404 | Verify the GitHub account and repository, token scopes above, workflow status, and GitHub's request ID in the server log. |
| Dispatch returns 422 | Ensure the current workflow is enabled on `main` and accepts the requested fixture and immutable base. |
| Failure category is setup | Inspect the failing worker step. Baseline failure, missing dependencies, provider errors and Docker setup are recorded separately from candidate problems. The test image must be pulled before offline execution. |
| Failure category is candidate | Review the reproduction or patch application output and the failed assertions before requesting another proposal. |
| Missing artifact or polling deadline | Open the Actions link in the terminal report. Wait for the original run to finish, then download the artifact named `repopilot-result-<job-id>` from its Summary and check the job ID, pinned source and patch hash. The web report remains terminal. Check whether the original job is still running before submitting again. |

The worker uses local Ollama on GitHub Actions. Free and public runner limits
still apply. A manual Gemini worker mode requires an independently configured
key from a billing-disabled project. The hosted UI is scoped to the two
controlled examples. Arbitrary dependencies, private repository checkout,
and multi-tenant hosting are outside this candidate's support.

### Troubleshooting verification and downloads

- A baseline failure, Docker startup error, or timeout requires checking the
  runner environment and workflow logs before retrying. An assertion failure
  in an existing test cannot substitute for a failure in the submitted
  reproduction module.
- If unittest output is too large or its cases cannot be attributed
  unambiguously, run against a smaller supported fixture. The verifier uses
  bounded output and requires the same test identities after patching.
- GitHub can finish a workflow just before its artifact listing catches up.
  RepoPilot retries that lookup within the job deadline. An expired or missing
  artifact cannot yield a verified result. Use the workflow URL to diagnose it.
- Use **Download Exact Patch** for the original diff bytes and the JSON
  report for both checksums. Markdown is for review. The separate
  `ci/check_hosted_download.py` check compares the browser artifacts to the
  raw worker result.
