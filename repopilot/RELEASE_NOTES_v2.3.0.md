# RepoPilot v2.3.0 release candidate

The candidate adds a supervised two-fixture web runner. It pins the source,
generates a model reproduction and patch, runs restricted Docker verification,
and returns the original assertion failure, the original and patched suite
results, and downloadable evidence. The invoice fixture also requires a
separate six-test validation of both affected modules. It can make one
additional source-only model attempt using recorded test failures and
fixture-specific diagnostic guidance while preserving the generated test. The CLI supports pinned
public Python issues and a separate, explicitly approved draft PR command.

Candidate CI artifacts include the wheel, Python source distribution,
GitHub-hosted source bundle, commit SHA and SHA-256 checksums. The
[deployment guide](docs/DEPLOYMENT.md) covers installation and
[the hosted guide](hf_space/README.md) covers troubleshooting.

The comparable v2.3 SWE-bench Lite result is **1/12 selected (8.3%)**.
Seven patches were submitted and evaluated, six remained unresolved, and
five tasks produced no submission. The hosted fixtures are outside this
cohort. [Official benchmark record](benchmarks/README.md)

Stable promotion requires an authenticated repair through the intended
production host, matching retained GitHub Actions evidence, and a clean
installation of the final distribution. The current published stable
release is [v2.2.0](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/releases/tag/v2.2.0).

## Verified cloud acceptance run

On December 4, 2026, Chromium submitted issue #3 through the operator UI
running on GitHub Actions. The worker pinned the original invoice fixture to
`a5fe9d8ce292d1283ee12dea9e8f950861004e7c`. The first Qwen2.5-Coder 7B
candidate failed two assertions. The second attempt kept its checkout edit
and model-generated reproduction while revising the pricing function.
The final patch changed `checkout.py` and `pricing.py`. Restricted Docker
recorded a passing one-test baseline, three failing assertions across five
tests before the patch, and five passing tests afterward. The separately
authored invoice suite passed all seven tests on the same patch.

[Browser run and report download](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47335271400/artifacts/15842190702) ·
[Dispatched worker](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47335455199) ·
[Markdown report](evidence/v2.3-hosted-invoice.md) ·
[Exact browser JSON](evidence/v2.3-hosted-invoice.json) ·
[Candidate distribution](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47335271262/artifacts/15840922950)

The downloaded browser report matched the worker result and patch SHA-256.
The packaged runtime is commit `b9076cf308570e2e201d648540148732d7e1756d`.
Production hosting remains a separate release gate.
