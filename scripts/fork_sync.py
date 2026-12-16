"""Report divergence between two local refs without fetching or changing the checkout."""

import argparse
import json
from pathlib import Path

from utils.git import run_git

_REVIEW = {
    "dependencies": ("pyproject.toml", "uv.lock", "pnpm-lock.yaml", "package.json", "Cargo.lock", "Cargo.toml"),
    "configuration": ("hermes_cli/config", "hermes_cli/tools_config", "pm/", "migrations/"),
    "desktop": ("apps/desktop/", "apps/bootstrap-installer/"),
    "authority": ("approval/", "tools/connectors/", "hermes_cli/auth", "gateway/", "agent/subagents/"),
    "execution": ("agent/", "run_agent.py", "tools/", "cron/", "persistence/", "plugins/"),
}


def compare(root: Path, fork: str, upstream: str) -> dict:
    def git(*args: str) -> str:
        result = run_git(args, cwd=root, env=None, timeout=60)
        if result.returncode:
            raise ValueError(result.stderr.strip() or "No common Git ancestor found")
        return result.stdout

    left, right = (git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
                   for ref in (fork, upstream))
    base = git("merge-base", left, right).strip()
    ahead, behind = map(int, git("rev-list", "--left-right", "--count", left + "..." + right).split())

    def changed(tip: str) -> set[str]:
        # Include both names when a fork edit overlaps an upstream move.
        return set(git("diff", "--no-renames", "--name-only", "-z", base, tip).split("\0")) - {""}

    incoming = changed(right)
    review = {area: sorted(path for path in incoming if path.startswith(patterns) or Path(path).name in patterns)
              for area, patterns in _REVIEW.items()}
    return {"fork": left, "upstream": right, "merge_base": base, "ahead": ahead, "behind": behind,
            "incoming_files": len(incoming), "overlap": sorted(changed(left) & incoming), "review": review}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fork", default="HEAD")
    parser.add_argument("--upstream", default="upstream/main")
    args = parser.parse_args()
    try:
        report = compare(Path.cwd(), args.fork, args.upstream)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
