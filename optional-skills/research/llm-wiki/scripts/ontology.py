"""Turn a local CSV into a searchable Markdown sidecar using Ontology Anything."""

import argparse
import json
import subprocess
from pathlib import Path


def facts(graph):
    meta = graph["meta"]
    if meta["provider"] != "offline" or meta["ai_calls"] != 0:
        raise ValueError("Expected offline extraction with zero model calls")
    for group in ("entities", "relations"):
        for item in graph[group]:
            for proof in item["provenance"]:
                if proof.get("verified") is not True or not proof.get("evidence"):
                    continue
                # Keep source text inert even when it contains Markdown or HTML.
                data = {key: item[key] for key in ("id", "type", "source_id", "target_id") if key in item}
                data["evidence"] = proof["evidence"]
                yield "    " + json.dumps(data, ensure_ascii=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--schema", required=True, type=Path)
    args = parser.parse_args()
    if args.csv.suffix.lower() != ".csv" or not args.csv.is_file() or not args.schema.is_file():
        parser.error("Provide a CSV file and an existing schema file.")
    target = args.csv.with_suffix(args.csv.suffix + ".md")
    if target.exists():
        parser.error(f"Refusing to overwrite {target}")
    try:
        raw = subprocess.check_output(
            ["ontology-anything", "extract", str(args.csv.resolve()), "--schema", str(args.schema.resolve()),
             "--offline", "--verifier", "exact", "-f", "property_graph"], stdin=subprocess.DEVNULL, timeout=90,
        )
        lines = list(facts(json.loads(raw)))
        if not lines:
            parser.error("No verified evidence found. Check the schema and column names.")
        with target.open("x", encoding="utf-8") as output:
            output.write("## Verified source excerpts\n\n" + "\n".join(lines) + "\n")
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    print(target)


if __name__ == "__main__":
    main()
