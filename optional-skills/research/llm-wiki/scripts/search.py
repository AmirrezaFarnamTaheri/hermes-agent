"""Search a local wiki and extracted Markdown, emitting cited JSON lines."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path


def local(path: Path) -> bool:
    """Reject symlinks, directory junctions and broken redirects."""
    try:
        return path.resolve(strict=True) == path and not path.is_symlink()
    except (OSError, RuntimeError):
        return False


def pages(folder: Path):
    for path in sorted(folder.iterdir()):
        if path.name.startswith(".") or not local(path):
            continue
        if path.is_file() and path.suffix.lower() == ".md":
            yield path
        elif path.is_dir():
            yield from pages(path)


def digest(source):
    with source.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def attach(root, relative, text):
    source = root / relative
    if not source.is_relative_to(root) or not local(source) or not source.is_file():
        raise ValueError("Choose a local file inside this wiki.")
    if source.suffix.lower() not in SOURCES or not text.strip():
        raise ValueError("Provide a supported source and nonempty UTF-8 evidence.")
    target = source.with_name(source.name + ".md")
    fingerprint = digest(source)
    with target.open("x", encoding="utf8") as output:
        output.write(f"<!-- source-sha256: {fingerprint} -->\n{text}")


SOURCES = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".csv", ".xlsx"}


def matches(root: Path, page: Path, query: str):
    source = page.with_suffix("")
    citation = {"page": page.relative_to(root).as_posix()}
    if source.suffix.lower() in SOURCES:
        if local(source) and source.is_file():
            citation["source"] = source.relative_to(root).as_posix()
    heading = ""
    with page.open(encoding="utf-8-sig", errors="replace") as stream:
        for number, line in enumerate(stream, 1):
            if number == 1 and line.startswith("<!-- source-sha256: "):
                if "source" not in citation or line.strip() != f"<!-- source-sha256: {digest(source)} -->":
                    print(f"Skipped stale evidence: {citation['page']}", file=sys.stderr)
                    return
                continue
            if re.match(r"^#{1,6}\s", line):
                heading = line.lstrip("#").strip()[:120]
            position = line.lower().find(query)
            if position >= 0:
                start = max(position - 80, 0)
                yield {**citation, "line": number, "section": heading,
                       "excerpt": line[start:start + 260].strip()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wiki", type=Path)
    parser.add_argument("query", nargs="?")
    parser.add_argument("--attach", type=Path, help="Save reviewed UTF-8 stdin beside a wiki source")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    root = args.wiki.resolve()
    query = (args.query or "").strip().lower()
    if bool(query) == bool(args.attach) or not 1 <= args.limit <= 100:
        parser.error("Provide a search term and a limit between 1 and 100.")
    if not local(root / "index.md") or not (root / "index.md").is_file():
        parser.error("Select a wiki containing a local index.md.")
    remaining = args.limit
    try:
        if args.attach:
            attach(root, args.attach, sys.stdin.buffer.read().decode("utf-8-sig"))
            return
        for page in pages(root):
            for hit in matches(root, page, query):
                print(json.dumps(hit))
                remaining -= 1
                if remaining == 0:
                    return
    except ValueError as exc:
        parser.error(str(exc))
    except OSError as exc:
        parser.error(f"Incomplete search ({exc.strerror}). Check wiki access.")


if __name__ == "__main__":
    main()
