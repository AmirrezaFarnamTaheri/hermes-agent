import json

import pytest

from hermes_cli.market_translation import translate_staged_markdown


def test_translates_package_prose_only(tmp_path, monkeypatch):
    header = "---\r\nname: 茶\r\n---\r\n"
    code = "\r\n```py\r\nprint('中文')\r\n```\r\n`中文` https://example.com/中文"
    skill = tmp_path / "SKILL.md"
    skill.write_bytes((header + "保存してください" + code).encode())
    plugin = tmp_path / "README.md"
    plugin.write_bytes("파일을 확인하세요".encode())
    script = tmp_path / "plugin.py"
    script.write_bytes(b"print(1)" + "# 中文".encode())

    def translate(**kwargs):
        translations = {"保存してください": "Please save", "파일을 확인하세요": "Check the file"}
        return json.dumps([translations[item] for item in json.loads(kwargs["user_input"])])

    monkeypatch.setattr("agent.oneshot.run_oneshot", translate)
    assert translate_staged_markdown(tmp_path)
    assert skill.read_bytes() == (header + "Please save" + code).encode()
    assert plugin.read_bytes() == b"Check the file"
    assert script.read_bytes() == "print(1)# 中文".encode()
    assert not translate_staged_markdown(tmp_path)


@pytest.mark.parametrize("reply", ["[]", '["中文"]', '["<script>"]', "invalid"])
def test_invalid_translation_never_applied(tmp_path, monkeypatch, reply):
    path = tmp_path / "README.md"
    path.write_bytes("安装说明".encode())
    monkeypatch.setattr("agent.oneshot.run_oneshot", lambda **kwargs: reply)
    with pytest.raises(ValueError):
        translate_staged_markdown(tmp_path)
    assert path.read_bytes() == "安装说明".encode()
