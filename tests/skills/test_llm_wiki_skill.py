import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "optional-skills/research/llm-wiki/scripts/search.py"


def test_offline_ontology_import_keeps_verified_relations_and_protects_notes(tmp_path, monkeypatch):
    source = tmp_path / "team.csv"
    source.write_text("person,organization\nAlice,Polar\n", encoding="utf8")
    schema = tmp_path / "schema.yaml"
    schema.touch()
    (tmp_path / "index.md").touch()
    script = SCRIPT.with_name("ontology.py")
    main = runpy.run_path(str(script))["main"]
    monkeypatch.setattr(sys, "argv", [str(script), str(source), "--schema", str(schema)])
    graph = {"meta": {"provider": "offline", "ai_calls": 0}, "entities": [], "relations": [
        {"id": "rel_1", "source_id": "a", "target_id": "b", "type": "WORKS_AT",
         "provenance": [{"verified": True, "evidence": "Alice | Polar"},
                        {"verified": False, "evidence": "unconfirmed"}]}]}

    def extract(argv, timeout):
        assert "--offline" in argv and timeout > 0
        return json.dumps(graph).encode()

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "check_output", extract)
        main()
    hit, = search(tmp_path)
    assert hit["source"] == "team.csv" and "WORKS_AT" in hit["excerpt"]
    target = tmp_path / "team.csv.md"
    assert "unconfirmed" not in target.read_text(encoding="utf8")
    target.write_text("hand edits")
    with pytest.raises(SystemExit):
        main()
    assert target.read_text() == "hand edits"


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


def test_reviewed_evidence_stops_matching_after_source_changes(tmp_path):
    (tmp_path / "index.md").touch()
    source = tmp_path / "chart.png"
    source.write_bytes(b"first")
    command = [sys.executable, SCRIPT, tmp_path, "--attach", source.name]
    subprocess.run(command, input=b"# Figure 3\nevidence", check=True)
    assert search(tmp_path)[0]["source"] == "chart.png"
    assert subprocess.run(command, input=b"replacement", capture_output=True, check=False).returncode
    source.write_bytes(b"changed")
    assert search(tmp_path) == []
    assert subprocess.run([*command[:-1], "../chart.png"], input=b"x", capture_output=True, check=False).returncode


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
