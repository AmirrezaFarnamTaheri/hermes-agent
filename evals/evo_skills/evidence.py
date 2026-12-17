"""Hash a stopped skill's isolated output directory for a paired replay."""

import argparse
import hashlib
import json
import re
from pathlib import Path


def snapshot(folder: Path) -> dict[str, str]:
    if folder.is_symlink():
        raise ValueError("Expected a local output directory")
    root = folder.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Expected an output directory")
    pending = [root]
    files = {}
    while pending:
        for path in pending.pop().iterdir():
            if path.is_symlink() or path.resolve(strict=True) != path:
                raise ValueError("Redirected paths are not supported in output fixtures")
            if path.is_dir():
                pending.append(path)
            elif path.is_file():
                with path.open("rb") as stream:
                    files[path.relative_to(root).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
            else:
                raise ValueError("Expected only regular files in output fixtures")
    return files


def _manifest(row: dict) -> dict:
    files = row.get("workspace")
    if not isinstance(files, dict) or any(
        not name or "\\" in name or ":" in name or any(part in {"", ".", ".."} for part in name.split("/"))
        or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)
        for name, digest in files.items()
    ):
        raise ValueError("Expected workspace mapping of relative paths to SHA-256 digests")
    return files


def _ids(row: dict, field: str) -> set[str]:
    items = row.get(field)
    if not isinstance(items, list) or any(not isinstance(item, str) or not item.strip() for item in items):
        raise ValueError(f"Expected {field} list of opaque IDs")
    return set(items)


def failures(case: dict, run: dict) -> list[str]:
    errors = []
    if "workspace" in case and _manifest(case) != _manifest(run):
        errors.append("workspace")
    if "expected_claims" in case:
        expected = _ids(case, "expected_claims")
        claims = _ids(run, "claims")
        if claims - expected:
            errors.append("unsupported_claim")
        if expected - claims:
            errors.append("missing_claim")
    if any(field in case for field in ("required_memory", "forbidden_memory", "allowed_memory")):
        required = _ids(case, "required_memory") if "required_memory" in case else set()
        forbidden = _ids(case, "forbidden_memory") if "forbidden_memory" in case else set()
        if required & forbidden:
            raise ValueError("A memory cannot be both required and forbidden")
        observed = _ids(run, "recalled_memory")
        if "allowed_memory" in case:
            allowed = _ids(case, "allowed_memory")
            if required - allowed or forbidden & allowed:
                raise ValueError("Inconsistent memory allowlist")
            if observed - allowed - forbidden:
                errors.append("foreign_memory")
        if required - observed:
            errors.append("missing_memory")
        if forbidden & observed:
            errors.append("restricted_memory")
    return errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    print(json.dumps({"workspace": snapshot(args.folder)}, sort_keys=True))
