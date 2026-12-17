import subprocess
import sys
from pathlib import Path


def test_context_prioritizes_declarations_and_excludes_untracked_files(tmp_path):
    script = Path(__file__).resolve().parents[2] / "optional-skills/software-development/code-wiki/scripts/context.py"
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "caller.py").write_text("from core import resolve\nresolve()\n")
    (tmp_path / "core.py").write_text("def resolve():\n    return 'private body'\n")
    (tmp_path / "secret.py").write_text("def resolve(): pass")
    subprocess.run(["git", "add", "caller.py", "core.py"], cwd=tmp_path, check=True)
    result = subprocess.check_output([sys.executable, script, "resolve", "--chars", "300"], cwd=tmp_path, text=True)
    assert result.index("core.py:1") < result.index("caller.py")
    assert "secret" not in result and "private body" not in result
    assert len(result) <= 300


def test_callers_follow_direct_aliases_and_ignore_comments(tmp_path):
    script = Path(__file__).resolve().parents[2] / "optional-skills/software-development/code-wiki/scripts/context.py"
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "use.py").write_text("from core import search as lookup\n# search()\nlookup()\nobj.search()\n")
    subprocess.run(["git", "add", "use.py"], cwd=tmp_path, check=True)
    result = subprocess.check_output([sys.executable, script, "search", "--callers"], cwd=tmp_path, text=True)
    assert result.splitlines() == ["use.py:3 call?", "use.py:4 call?"]
