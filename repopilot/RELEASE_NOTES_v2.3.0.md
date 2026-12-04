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
