import json
import subprocess
import sys
from pathlib import Path

import pytest

from approval.skill_versions import list_skill_versions, rollback_skill, snapshot_skill
from tools.skill_manager_tool import apply_skill_pending


def test_interrupted_publish_restores_entire_live_tree(tmp_path, monkeypatch):
    root = tmp_path / "demo"
    root.mkdir()
    (root / "SKILL.md").write_bytes(b"old")
    (root / "helper").write_bytes(b"original")
    snapshot_skill("demo", root)
    (root / "SKILL.md").write_bytes(b"current")
    (root / "helper").write_bytes(b"new")
    rename = Path.rename

    def interrupt(path, target):
        if target == root and path.name == "candidate":
            raise KeyboardInterrupt
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", interrupt)
    with pytest.raises(KeyboardInterrupt):
        rollback_skill("demo", root)
    assert (root / "SKILL.md").read_bytes() == b"current"
    assert (root / "helper").read_bytes() == b"new"


def test_approved_edit_has_restorable_baseline(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    root = tmp_path / "skills" / "demo"
    root.mkdir(parents=True)
    before = "---\nname: demo\ndescription: Example skill\n---\n# Original\n"
    (root / "SKILL.md").write_bytes(before.encode())
    result = apply_skill_pending({"action": "edit", "name": "demo", "content": before + "Changed\n"})
    assert json.loads(result)["success"], result
    assert list_skill_versions("demo")[0]["reason"] == "pre-approval:edit"
    rollback_skill("demo", root)
    assert (root / "SKILL.md").read_bytes() == before.encode()


@pytest.mark.parametrize("published", [False, True])
def test_next_approved_write_recovers_after_process_exit(tmp_path, monkeypatch, published):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    root = tmp_path / "skills" / "demo"
    root.mkdir(parents=True)
    before = "---\nname: demo\ndescription: Example skill\n---\n# Original\n"
    (root / "SKILL.md").write_text(before, encoding="utf-8")
    snapshot_skill("demo", root)
    (root / "SKILL.md").write_text(before + "Edited\n", encoding="utf-8")
    child = """
import os, sys
from pathlib import Path
from approval import skill_versions as v
rename = v._rename_tree
def terminate(source, dest):
    rename(source, dest)
    if dest.name == sys.argv[2]:
        os._exit(79)
v._rename_tree = terminate
v.rollback_skill("demo", Path(sys.argv[1]))
"""
    process = subprocess.run([sys.executable, "-c", child, str(root), "demo" if published else "previous"],
                             cwd=Path(__file__).resolve().parents[2], timeout=60, check=False)
    assert process.returncode == 79
    assert root.exists() == published
    result = apply_skill_pending({"action": "write_file", "name": "demo", "file_path": "references/new.md",
                                  "file_content": "recovered"})
    assert json.loads(result)["success"], result
    assert (root / "SKILL.md").read_text(encoding="utf-8") == before + ("" if published else "Edited\n")
    assert not list(root.parent.glob(".skill-restore-*"))


def test_repeated_recovery_does_not_restore_rejected_version(tmp_path):
    root = tmp_path / "demo"
    root.mkdir()
    skill = root / "SKILL.md"
    skill.write_bytes(b"baseline")
    snapshot_skill("demo", root)
    skill.write_bytes(b"rejected")
    rollback_skill("demo", root)
    rollback_skill("demo", root)
    assert skill.read_bytes() == b"baseline"
    assert len(list_skill_versions("demo")) == 2


def test_trial_without_oracle_is_quarantined(tmp_path, monkeypatch):
    from approval import write_approval as wa
    from hermes_cli import write_approval_commands as cmd

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    row = wa.stage_write("skills", {"action": "create", "name": "demo"}, summary="trial", origin="foreground")
    row["trial"] = {"digest": wa.skill_candidate_digest(row), "verified": 1, "cases": 1}
    wa.atomic_json_write(wa._pending_path("skills", row["id"]), row)
    assert "quarantined" in cmd.handle_pending_subcommand("skills", ["pending"])
    assert "Approved 0" in cmd.handle_pending_subcommand("skills", ["approve", row["id"]])
