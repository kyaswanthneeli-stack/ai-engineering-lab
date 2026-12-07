"""Exercise explicitly listed behavioral issues and save every terminal outcome."""
import argparse
import json
from pathlib import Path
import re

from repopilot.operator_jobs import load_authorizations, OperatorRunner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--authorize", type=Path, default=Path("examples/operator-public-issues.json"))
    args = parser.parse_args()
    runner = OperatorRunner(load_authorizations(args.authorize))
    args.output.mkdir(parents=True, exist_ok=False)
    for owner, repo, number in runner.authorizations:
        issue_url = f"https://github.com/{owner}/{repo}/issues/{number}"
        slug = re.sub(r"[^a-z0-9-]", "-", f"{owner}-{repo}-{number}")
        events = []

        def update(**fields):
            events.append(fields)
            (args.output / f"{slug}-progress.json").write_text(json.dumps(events, indent=2) + "\n")
            print(f"{slug}: {fields['stage']}", flush=True)

        result = runner({"repo": f"{owner}/{repo}", "issue_number": number, "issue_url": issue_url}, update, lambda: False)
        result.update(issue_url=issue_url, events=events)
        (args.output / f"{slug}.json").write_text(json.dumps(result, indent=2) + "\n")
        print(f"{slug}: {result['outcome']} ({result.get('failed_stage', 'verified')})", flush=True)


if __name__ == "__main__":
    main()
