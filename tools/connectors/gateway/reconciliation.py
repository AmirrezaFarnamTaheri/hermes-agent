"""Read-only evidence for an operator-selected public GitHub merge receipt.

Never send connector arguments, tokens or authorization headers to the public API.
Only the explicitly supplied repository and pull number leave this process.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

import httpx

from tools.connectors.gateway import receipts
from tools.connectors.gateway.config import ConnectorDenied, require_connector
from tools.connectors.gateway.merge import PlannedCall, partition_calls
from utils.url_safety import SSRFConnectionBlocked, create_ssrf_safe_client


def _github_read(path: str) -> dict | None:
    with create_ssrf_safe_client(public_only=True, trust_env=False, follow_redirects=False) as client:
        with client.stream("GET", "https://api.github.com" + path, timeout=10) as response:
            if response.status_code != 200:
                return None
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > 1024 * 1024:
                    return None
                body.extend(chunk)
    data = json.loads(body)
    return data if isinstance(data, dict) else None


def _matches(data: dict, repo: str, number: int, sha: str) -> bool:
    head, base = data.get("head"), data.get("base")
    if not isinstance(head, dict) or not isinstance(base, dict) or not isinstance(base.get("repo"), dict):
        return False
    return (data.get("merged") is True and data.get("number") == number
            and str(base["repo"].get("full_name")).lower() == repo.lower()
            and head.get("sha") == sha
            and bool(re.fullmatch("[a-f0-9]{40}", str(data.get("merge_commit_sha")))))


def _unresolved(reason: str) -> dict[str, str]:
    return {"status": "unresolved", "reason": reason}


def check_public(key: str, plan: PlannedCall, *, saved_response: Path | None = None) -> dict[str, str]:
    """Corroborate a remote effect. A matching state alone cannot identify who caused it."""
    if plan.connector != "github" or plan.tool not in {"MERGE_PULL_REQUEST", "GITHUB_MERGE_PULL_REQUEST"}:
        return _unresolved("unsupported_operation")
    args = plan.arguments
    row = receipts._read(receipts._path("github")).get(key, {})
    if (row.get("state") != "unknown" or row.get("phase") != "dispatching"
            or row.get("fingerprint") != receipts._digest([plan.tool, args])):
        return _unresolved("receipt_mismatch")
    owner, repo = args.get("owner"), args.get("repo")
    number, sha = args.get("pull_number"), args.get("sha")
    if not all(isinstance(v, str) and re.fullmatch("[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,99}", v)
               for v in (owner, repo)):
        return _unresolved("invalid_repository")
    if type(number) is not int or number <= 0 or not isinstance(sha, str) or not re.fullmatch("[a-f0-9]{40}", sha):
        return _unresolved("missing_exact_identity")
    try:
        require_connector("github")
        if saved_response is None:
            data = _github_read(f"/repos/{owner}/{repo}/pulls/{number}")
        else:
            with saved_response.open("rb") as stream:
                raw = stream.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                return _unresolved("oversize_evidence")
            data = json.loads(raw)
        require_connector("github")
    except ConnectorDenied as exc:
        return _unresolved(exc.code)
    except (httpx.HTTPError, SSRFConnectionBlocked, UnicodeError, json.JSONDecodeError, OSError):
        return _unresolved("provider_unavailable")
    if not isinstance(data, dict) or not _matches(data, f"{owner}/{repo}", number, sha):
        return _unresolved("effect_unverified")
    if receipts._read(receipts._path("github")).get(key) != row:
        return _unresolved("receipt_changed")
    status = "effect_observed" if saved_response is None else "saved_evidence_matches"
    return {"status": status, "merge_commit_sha": data["merge_commit_sha"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-github", required=True, metavar="RECEIPT_ID")
    parser.add_argument("file", type=Path, help="Original single hosted call as a JSON object")
    parser.add_argument("--saved-response", type=Path, help="Check saved GitHub JSON offline, without fetching")
    args = parser.parse_args()
    parts = partition_calls([json.loads(args.file.read_text(encoding="utf-8-sig"))])
    if len(parts.remote) != 1:
        parser.error("Expected a single hosted call.")
    result = check_public(args.public_github, parts.remote[0], saved_response=args.saved_response)
    print(json.dumps(result))
    return 0 if result["status"] != "unresolved" else 1


if __name__ == "__main__":
    raise SystemExit(main())
