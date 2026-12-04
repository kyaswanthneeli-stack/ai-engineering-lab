# RepoPilot deployment guide

Use a trusted Linux cloud worker for full CLI repairs. The operator-hosted
candidate interface delegates both supported fixtures to GitHub Actions.
See the [hosted guide](../hf_space/README.md) for credentials and deployment.

## Deployment modes

| Mode | Can do | Must not do |
|---|---|---|
| OCI / GHCR CLI image | Show help, static Python indexing, static import graph, render offline evidence | No Docker socket, no live repair verification, no unattended PRs |
| Host Python wheel + trusted Docker worker | `doctor --live`, public issue retrieval, pinned checkout, real model proposal, restricted Docker verification, human-approved draft PR | Never run user/model commands or automatically merge PRs |
| Hosted Docker web service | Authenticate an operator, dispatch the calculator or invoice case, and download evidence | Keep the Docker socket and PR credentials out of this service |
| GitHub Pages | Existing static recruiter dashboard and examples | No backend API, no model inference, no writable storage |

### Prerequisites

* Trusted Linux or macOS operator machine with Python 3.11+ (3.12 tested),
  Git, Docker with a healthy daemon, and access to an approved model endpoint.
* For local Ollama, keep `http://127.0.0.1:11434/v1` on loopback and explicitly
  install the selected model. Never expose the Ollama endpoint unauthenticated.
* Docker sandbox image `python:3.12-alpine` must be pre-pulled by the operator.
  Optional candidate smoke requires building
  `ci/Dockerfile.candidate-smoke` using developer-maintained dependencies.
* A public GitHub issue URL and the exact 40-character pinned base commit.
  Public repositories are cloned; never reuse a workspace containing secrets.

## A. Read-only container (deployable demonstration)

The release workflow publishes an **immutable-commit-tagged image** to GHCR
only after Python tests and actual Docker checks pass. Find the exact image
tag and digest in the release workflow summary; do not assume a `latest` tag
or that a newly published GitHub package is public. An authenticated pull
may be required until package visibility is explicitly configured.

Build the same image locally without needing a registry:

```bash
cd repopilot
docker build -f container/Dockerfile.cli -t repopilot-cli:2.2.0 .
docker run --rm --read-only --network none --cap-drop ALL \
  --security-opt no-new-privileges --pids-limit 64 --memory 512m \
  --cpus 1 --user 65532:65532 \
  -v "$PWD/examples/calculator:/workspace/example:ro" \
  repopilot-cli:2.2.0 index /workspace/example
```

Docker Compose v2 runs the same read-only example from `repopilot/`:

```bash
docker compose build cli
docker compose run --rm cli
docker compose down
```

The default command lists Python symbols from the bundled calculator example
and exits. To inspect its import graph, use
`docker compose run --rm cli graph /workspace/example`.

This read-only image intentionally does **not** include Docker access, a model
or a GitHub token; therefore `doctor --live` will not report readiness for
end-to-end repair. **Never mount `/var/run/docker.sock`** into this image.
For a full repair run, use the separate worker mode below.

The published v2.2.0 image is `ghcr.io/kyaswanthneeli-stack/repopilot:sha-5669ea72162c`, digest `sha256:52bae5592314f51e2bf860a98d6ebb8e49ad92142fb7c3e331c26f72c7deade6`. See [release evidence](RELEASE_EVIDENCE_v2.2.0.md) for provenance. Authenticate if registry visibility requires it. Do not assume a mutable `latest` tag.

## B. Full, human-supervised repair on a trusted operator worker

```bash
git clone https://github.com/kyaswanthneeli-stack/ai-engineering-lab.git
cd ai-engineering-lab/repopilot
git checkout --detach REVIEWED_COMMIT
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --no-deps .
docker pull python:3.12-alpine
# Optional: build the trusted preinstalled dependencies for model candidate smoke
docker build -t repopilot-candidate-deps:py310 \
  -f ci/Dockerfile.candidate-smoke ci
```

Set credentials and endpoints through your OS credential manager. RepoPilot
reads settings from the process environment. The read-only Compose demo needs
none of these variables.

| Variable | Operator setting |
| --- | --- |
| `REPOPILOT_MODEL` | Identifier installed on your local model server or supported by your configured provider |
| `REPOPILOT_BASE_URL` | Approved model endpoint, including its API prefix |
| `REPOPILOT_OLLAMA_NATIVE` | Set to `1` for the local Ollama native benchmark client |
| `REPOPILOT_API_KEY` | Model provider credential when the endpoint requires one |
| `GITHUB_TOKEN` | Scoped token for the separately approved draft PR command |

Local Ollama example:

```bash
export REPOPILOT_MODEL=qwen2.5-coder:3b
export REPOPILOT_BASE_URL=http://127.0.0.1:11434/v1
export REPOPILOT_OLLAMA_NATIVE=1
python -m repopilot.cli doctor --live
```

The live preflight must report `ready_for_verified_workflow: true` before
trying the full supported workflow. Then use a human-selected public issue
and pinned SHA; examples in README are seeded integration exercises:

```bash
python -m repopilot.cli run-pinned \
  https://github.com/kyaswanthneeli-stack/ai-engineering-lab/issues/1 \
  FULL_PINNED_COMMIT_SHA \
  --repo-subdir repopilot/fixtures/calculator-buggy \
  --output .runs/run-001
```

Inspect `.runs/run-001/run.json`, `proposal.json`, `verification.json` and
`patch.diff` and `dashboard.html`. Compare `sha256sum .runs/run-001/patch.diff`
with `patch_sha256` in `run.json`. Check before/after test logs; a model's self-assessment is
not verification. Only after **human review** of the exact proposal and
verification evidence should a restricted-scope token be supplied to the
separate `draft-pr --approve I_APPROVE_DRAFT_PR` command. Never give GitHub
write credentials to the Docker test container. The base commit in a pinned
report must still match the default branch at publication time. Rerun
verification if it moved. The historical invoice demo is already fixed on
`main`; its archived report serves as a replay and a draft PR is unnecessary.

To publish an eligible reviewed proposal from its clean, pinned checkout:

```bash
python -m repopilot.cli draft-pr /path/to/verified/source \
  .runs/run-001/proposal.json .runs/run-001/run.json \
  --remote kyaswanthneeli-stack/ai-engineering-lab \
  --repo-subdir PATH_INSIDE_REPOSITORY \
  --approve I_APPROVE_DRAFT_PR
```

Set the publisher's `GITHUB_TOKEN` separately with Contents and Pull requests
write access on the target repository. The hosted service uses a narrower
token without those permissions. For hosted bundles, extract
`evidence.proposal` and `evidence.verification_report` into separate files
after checking the report's outcome and patch digest.

## C. CI, registry publishing and provenance

* `.github/workflows/repopilot.yml` provides Python, Docker, and fixture gates.
* `.github/workflows/repopilot-v2-2-stable-release.yml` published the stable distribution from main after verification; it refuses existing release or image tags. `.github/workflows/repopilot-v2-2-stable-preflight.yml` provides read-only PR packaging checks.
* [Stable release notes](../RELEASE_NOTES_v2.2.0.md) and [published evidence](RELEASE_EVIDENCE_v2.2.0.md) describe the shipped scope.
* Full SWE-bench accuracy remains **1/12 officially resolved (8.3%)** from v10. v11 was unscored; the human-assisted Django subset cannot improve the full-cohort numerator.

The [operator validation guide](OPERATOR_VALIDATION.md) covers a local Mac
worker and live draft publication in a private calculator fixture repository.

## D. Rollback and incident response

1. Stop model-driven runs and disable GitHub write tokens if unsafe or
   unexpected changes appear. Do not merge any generated PR.
2. Preserve immutable local reports and GitHub workflow artifacts while
   redacting credentials before sharing.
3. Roll back the read-only CLI image to the previously verified **SHA tag**
   or the published v2.1.1 wheel. Do not overwrite the old image/tag.
4. Rerun `doctor --live` and the restricted Docker fixture before restoring
   the trusted worker workflow.
5. Investigate failures using `docs/OPERATIONS.md`. A passing build, image
   startup, or fixture test never constitutes official bug-resolution proof.

## What remains before declaring a general production service

Authenticated API / tenant isolation, queue durability, rate limits, supply
chain scanning, observability, disaster recovery drills, live deployment
availability measurements, and a higher independent real-issue solve rate
are **not** demonstrated by this stable CLI release. Do not claim these exist.

## Next-phase production checklist

1. Review the development CI, real invoice replay, and draft release PR.
   Record the exact approved code commit. Check that the hosted worker's
   `main` dispatch ref contains the reviewed verifier before any promotion.
2. Reuse the existing free service. Confirm its assigned hostname in the
   Render dashboard and record the successful deploy commit. Check HTTPS
   `/health` for authentication, configured GitHub Actions, and remote-only
   execution. An unauthenticated job POST should return HTTP 401.
3. Start a fresh invoice issue #3 run from the production UI with the
   operator token. Download the JSON report, exact patch and Markdown. Save
   the matching raw worker result from the Actions run linked in the UI.
4. Verify the matching artifacts from the `repopilot/` directory:

   ```bash
   python ci/check_hosted_download.py browser.json repopilot-result-JOB_ID.json invoice.patch
   ```

   Check that the original tests passed, only submitted reproduction tests
   failed before patching, the same tests passed afterward, and the
   independent invoice suite passed on the identical patch.
5. Preserve the production URL, deployed commit, fresh run ID, and exact
   downloads as release evidence. In the release PR, save the browser JSON
   as `evidence/v2.3-render-browser.json` and the base64-encoded downloaded
   diff as `evidence/v2.3-render-invoice.patch.b64`. Save a JSON record at
   `evidence/v2.3-render-verification.json` with `url`, `deployed_commit`,
   `workflow_run_id` (number), and `job_id`. The release workflow downloads
   the original result from GitHub Actions and checks it against these files.
   Confirm the release gate accepts the production evidence before manually
   starting a stable release. The CI
   browser replay runs on an Actions runner and does not establish the
   production deployment's behavior. The release gate checks the retained
   production record and GitHub metadata. The operator must verify the
   deployed commit and actual origin in Render.
6. Publish a generated repair draft only after reviewing the exact test and
   patch and supplying explicit approval. The invoice fixture is already
   fixed upstream, so use its replay as evidence without opening a duplicate
   repair.
