"""Search a local wiki and extracted Markdown, emitting cited JSON lines."""

import argparse
import json
import re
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


def matches(root: Path, page: Path, query: str):
    source = page.with_suffix("")
    citation = {"page": page.relative_to(root).as_posix()}
    if source.suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".csv", ".xlsx"}:
        if local(source) and source.is_file():
            citation["source"] = source.relative_to(root).as_posix()
    heading = ""
    with page.open(encoding="utf-8-sig", errors="replace") as stream:
        for number, line in enumerate(stream, 1):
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
    parser.add_argument("query")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    root = args.wiki.resolve()
    query = args.query.strip().lower()
    if not query or not 1 <= args.limit <= 100:
        parser.error("Provide a search term and a limit between 1 and 100.")
    if not local(root / "index.md") or not (root / "index.md").is_file():
        parser.error("Select a wiki containing a local index.md.")
    remaining = args.limit
    try:
        for page in pages(root):
            for hit in matches(root, page, query):
                print(json.dumps(hit))
                remaining -= 1
                if remaining == 0:
                    return
    except OSError as exc:
        parser.error(f"Incomplete search ({exc.strerror}). Check wiki access.")


if __name__ == "__main__":
    main()
