"""Rank tracked source locations for one identifier without building an index."""

import argparse
import re
import subprocess
from pathlib import Path


SOURCE = ("py", "js", "ts", "tsx", "jsx", "rs", "go", "java", "rb", "cpp", "c", "h", "cs")


def locations(symbol):
    declaration = re.compile(
        r"\b(?:def|class|function|interface|enum|type|struct|fn|func|trait|const)\s+"
        + re.escape(symbol) + r"\b"
    )
    command = ["git", "grep", "--no-color", "-n", "-z", "-I", "-w", "-F", "-e", symbol,
               "--", *(f"*.{ext}" for ext in SOURCE)]
    # One best location per file keeps generated and repetitive callers from
    # crowding out the files that define the symbol.
    best = {}
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        assert process.stdout is not None
        for raw in process.stdout:
            path, number, line = raw.decode("utf8", errors="replace").split("\0", 2)
            if not path.isprintable():
                continue
            rank = 0 if declaration.search(line) else 1
            candidate = (rank, int(number))
            if path not in best or candidate < best[path]:
                best[path] = candidate
    if process.returncode not in (0, 1):
        raise SystemExit(process.returncode)
    return sorted((rank, len(Path(path).parts), path, number) for path, (rank, number) in best.items())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol")
    parser.add_argument("--chars", type=int, default=2000)
    args = parser.parse_args()
    if not args.symbol.isidentifier() or args.chars < 80:
        parser.error("Use a single identifier and a budget of at least 80 characters.")
    rows = locations(args.symbol)
    remaining = args.chars
    for index, (rank, _, path, number) in enumerate(rows):
        kind = "definition?" if rank == 0 else "reference?"
        line = f"{path}:{number} {kind}"
        if len(line) + 2 > remaining - 40:
            print(f"{len(rows) - index} more files omitted")
            return
        print(line)
        remaining -= len(line) + 2
    if not rows:
        print("No matching tracked source files.")


if __name__ == "__main__":
    main()
