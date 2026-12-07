"""Run the authorized operator UI on a trusted, Docker-capable machine."""
import argparse
import os
from pathlib import Path

from app import JobStore, PersistentDailyQuota, RateLimiter, ThreadingHTTPServer, make_handler
from repopilot.operator_jobs import OperatorRunner, load_authorizations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorize", type=Path, required=True, help="JSON mapping of issue URLs to optional pinned commits")
    parser.add_argument("--state-dir", type=Path, required=True, help="Persistent directory outside the checkout")
    parser.add_argument("--port", type=int, default=7860)
    args = parser.parse_args()
    if len(os.getenv("REPOPILOT_ACCESS_TOKEN", "")) < 24:
        parser.error("Set a separate random REPOPILOT_ACCESS_TOKEN with at least 24 characters")
    runner = OperatorRunner(load_authorizations(args.authorize))
    store = JobStore(state_path=args.state_dir / "jobs.sqlite3")
    handler = make_handler(store, RateLimiter(max_requests=6), PersistentDailyQuota(
        args.state_dir / "quota.json", max_daily_jobs=12), max_concurrent_jobs=1, operator_runner=runner)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
