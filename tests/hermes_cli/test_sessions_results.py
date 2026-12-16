from argparse import ArgumentParser
import os
import subprocess

import pytest

from hermes_cli.sessions_cmd import _saved_result_lines, cmd_sessions
from hermes_cli.subcommands.sessions import build_sessions_parser
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_seed import seed_messages, seed_session


def test_recall_only_referenced_local_results(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    folder = tmp_path / "cache" / "pruned"
    folder.mkdir(parents=True)
    (folder / "test.txt").write_text("noise\nBuild Failed\x1b[31m\n", encoding="utf8")
    (folder / "other.txt").write_text("failed private", encoding="utf8")
    with open_persistence(profile_scope(home=tmp_path)) as store:
        seed_session(store, session_id="audit", source="cli", model="m")
        seed_messages(store, "audit",
                      dict(role="user", content="cache/pruned/other.txt"),
                      dict(role="tool", tool_call_id="call", content="stub — full result: cache/pruned/test.txt"),
                      dict(role="tool", tool_call_id="gone", content="stub — full result: cache/pruned/missing.txt"))
    parser = ArgumentParser()
    build_sessions_parser(parser.add_subparsers(), cmd_sessions=cmd_sessions)
    args = parser.parse_args(["sessions", "results", "audit", "failed"])
    assert cmd_sessions(args) == 0
    out = capsys.readouterr().out
    assert "test.txt:2" in out and "Build Failed" in out
    assert "private" not in out and "noise" not in out and "\x1b" not in out
    assert "1 unavailable" in out


def test_recall_rejects_redirected_archive_directory(tmp_path):
    home = tmp_path / "home"
    cache = home / "cache"
    cache.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "example.txt").write_text("private", encoding="utf8")
    link = cache / "spillover"
    if os.name == "nt":
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)], check=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(FileNotFoundError):
        list(_saved_result_lines(home, "cache/spillover/example.txt", "private"))
