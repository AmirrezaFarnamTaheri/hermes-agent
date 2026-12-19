"""Rank tracked source locations for one identifier without building an index."""

import argparse
import ast
import re
import subprocess
from pathlib import Path


SOURCE = ("py", "js", "ts", "tsx", "jsx", "rs", "go", "java", "rb", "cpp", "c", "h", "cs")


def python_calls(path, symbol):
    """Include explicit import aliases. Attribute matches remain candidates."""
    file = Path(path)
    if file.is_symlink() or file.resolve() != Path.cwd() / file:
        return []
    try:
        tree = ast.parse(file.read_bytes())
    except (OSError, SyntaxError, ValueError, RecursionError):
        return []
    names = {symbol}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(item.asname for item in node.names if item.name == symbol and item.asname)
    return sorted({
        node.lineno for node in ast.walk(tree)
        if isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Name) and node.func.id in names)
            or (isinstance(node.func, ast.Attribute) and node.func.attr == symbol)
        )
    })


def locations(symbol, callers=False):
    declaration = re.compile(
        r"\b(?:def|class|function|interface|enum|type|struct|fn|func|trait|const)\s+"
        + re.escape(symbol) + r"\b"
    )
    command = ["git", "grep", "--no-color", "-n", "-z", "-I", "-w", "-F", "-e", symbol,
               "--", *(f"*.{ext}" for ext in (("py",) if callers else SOURCE))]
    # One best location per file keeps generated and repetitive callers from
    # crowding out the files that define the symbol.
    best = {}
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as process:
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
    if callers:
        return sorted((2, len(Path(path).parts), path, line)
                      for path in best for line in python_calls(path, symbol))
    return sorted((rank, len(Path(path).parts), path, number) for path, (rank, number) in best.items())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol")
    parser.add_argument("--chars", type=int, default=2000)
    parser.add_argument("--callers", action="store_true", help="Python call sites including direct import aliases")
    args = parser.parse_args()
    if not args.symbol.isidentifier() or args.chars < 80:
        parser.error("Use a single identifier and a budget of at least 80 characters.")
    rows = locations(args.symbol, args.callers)
    remaining = args.chars
    for index, (rank, _, path, number) in enumerate(rows):
        kind = ("definition?", "reference?", "call?")[rank]
        line = f"{path}:{number} {kind}"
        if len(line) + 2 > remaining - 40:
            print(f"{len(rows) - index} more locations omitted")
            return
        print(line)
        remaining -= len(line) + 2
    if not rows:
        print("No matching tracked call sites." if args.callers else "No matching tracked source files.")


if __name__ == "__main__":
    main()
