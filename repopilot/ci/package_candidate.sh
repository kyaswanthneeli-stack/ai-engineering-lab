#!/usr/bin/env bash
set -euo pipefail

revision="$(git rev-parse HEAD)"
short_revision="$(git rev-parse --short=12 HEAD)"
output=".runs/candidate"
mkdir -p "$output"
python -m build --outdir "$output"
clean_env="$(mktemp -d)"
trap 'rm -rf "$clean_env"' EXIT
python -m venv "$clean_env"
"$clean_env/bin/python" -m pip install --no-index --no-deps "$output"/repopilot-*.whl
(
  cd "$clean_env"
  bin/python -m repopilot.cli --help
  bin/python -m repopilot.cli doctor
)
git -C .. archive --format=tar.gz --prefix=repopilot-candidate/ \
  --output="$PWD/$output/repopilot-hosted-source-$short_revision.tar.gz" "$revision" \
  render.yaml .github/workflows repopilot
tar -xzf "$output/repopilot-hosted-source-$short_revision.tar.gz" -C "$clean_env"
(
  cd "$clean_env/repopilot-candidate/repopilot"
  "$clean_env/bin/python" -m unittest discover -s tests -q
)
printf '%s\n' "$revision" > "$output/COMMIT"
(
  cd "$output"
  sha256sum COMMIT repopilot-*.whl repopilot-*.tar.gz > SHA256SUMS.txt
  sha256sum -c SHA256SUMS.txt
)
