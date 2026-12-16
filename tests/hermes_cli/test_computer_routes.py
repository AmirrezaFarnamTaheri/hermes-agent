import argparse
import json

import pytest

from hermes_cli.subcommands.computer_use import build_computer_use_parser


def test_routes_discovers_adapter_without_running_it(tmp_path, monkeypatch, capsys):
    parser = argparse.ArgumentParser()
    build_computer_use_parser(parser.add_subparsers())
    with pytest.raises(SystemExit):
        parser.parse_args(["computer-use", "routes", "../invalid"])
    args = parser.parse_args(["computer-use", "routes", "demo", "--json"])
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path))
    for name in ("demo", "cli-anything-demo"):
        for suffix in ("", ".exe"):
            command = tmp_path / (name + suffix)
            command.write_bytes(b"fixture")
            command.chmod(0o755)
    assert args.func(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["commands_on_path"] == ["demo", "cli-anything-demo"]
    assert "desktop_backend" in result and "browser_harness" in result


def test_routes_reports_selected_voice_without_exposing_credentials(monkeypatch, capsys):
    parser = argparse.ArgumentParser()
    build_computer_use_parser(parser.add_subparsers())
    args = parser.parse_args(["computer-use", "routes", "demo", "--voice", "--json"])
    monkeypatch.setattr("hermes_cli.config.load_config", lambda: {"voice": {"voice_chat_mode": "auto"}})

    def status(voice):
        assert voice["voice_chat_mode"] == "auto"
        return {"mode": "gemini-live", "available": True, "engines": {"private": "details"}}

    monkeypatch.setattr("speech.voice.live_engines.resolve_voice_live_status", status)
    assert args.func(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["voice_mode"] == "gemini-live" and result["live_voice_available"]
    assert "engines" not in result
