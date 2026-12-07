# RepoPilot v2.3.0

RepoPilot verifies proposed Python repairs with a pinned source revision, a failing reproduction, and a passing patched suite in restricted Docker. Reports preserve the original failure, test results, exact diff, and SHA-256 checksums.

## Verified hosted scope

The [production runner](https://repopilot-cloud-93yw.onrender.com/) supports two controlled issues from this repository and requires an operator token.

| Fixture | Production verification |
| --- | --- |
| Calculator #1 | The one-test baseline passed. The new test failed because division by zero did not raise `ZeroDivisionError`. Both tests passed after the patch. [Worker run](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47723218749) |
| Invoice #3 | The one-test baseline passed. Before the patch, rounding and negative-price assertions failed. The patch changed `checkout.py` and `pricing.py`. All five model-suite tests and all seven independent regression tests passed after the patch. [Worker run](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/47723753923) |

Both production browser downloads matched their raw worker reports and exact patches. The [production evidence manifest](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/blob/057adb9a066dfd82d62a16551fb91e3998534934/repopilot/evidence/v2.3-render-verification.json) links each saved report, names the pinned source revisions, and records their checksums. These fixture runs did not measure a new general benchmark score.

The free Render instance uses ephemeral storage. The same browser tab can keep its run list across a redeploy, while server-side job records can disappear. Download the reports and exact patch before a redeploy, and save the Actions run link to recover the worker artifact while it is retained.

## Install and use the CLI

Use Python 3.11 or newer. Download the wheel and `SHA256SUMS.txt` from the release assets, then run:

```sh
sha256sum --ignore-missing --check SHA256SUMS.txt
python -m venv .venv
. .venv/bin/activate
python -m pip install ./repopilot-2.3.0-py3-none-any.whl
python -m repopilot.cli --help
python -m repopilot.cli doctor
```

The CLI supports repository indexing and graph inspection, proposals and supervised verification, local reports and dashboards, and pinned runs for supported public Python issues. Model generation requires a configured provider, and local verification requires Docker. Verify and review the evidence before using the separate, explicitly approved draft PR command. See the [CLI guide](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/tree/main/repopilot) and [deployment guide](https://github.com/kyaswanthneeli-stack/ai-engineering-lab/blob/main/repopilot/docs/DEPLOYMENT.md).
