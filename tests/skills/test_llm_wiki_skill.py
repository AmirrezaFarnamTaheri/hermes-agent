import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "optional-skills/research/llm-wiki/scripts/search.py"


def search(root, *args):
    result = subprocess.check_output([sys.executable, SCRIPT, root, "evidence", *args], text=True)
    return [json.loads(line) for line in result.splitlines()]


@pytest.mark.parametrize("filename", ["report.pdf", "plot.png", "results.csv"])
def test_search_cites_sidecar_and_source(tmp_path, filename):
    (tmp_path / "index.md").write_text("Evidence summary")
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / filename).write_bytes(b"evidence")
    (raw / (filename + ".md")).write_text("## Page 3\n| Evidence | 14 |\n")
    hits = search(tmp_path)
    assert hits[0]["page"] == "index.md"
    assert hits[1:] == [{"page": f"raw/{filename}.md", "line": 2, "section": "Page 3",
                         "excerpt": "| Evidence | 14 |", "source": f"raw/{filename}"}]
    assert search(tmp_path, "--limit", "1") == hits[:1]


def test_does_not_follow_redirected_directory(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "index.md").touch()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.md").write_text("evidence")
    link = wiki / "raw"
    if os.name == "nt":
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)], check=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    assert search(wiki) == []
