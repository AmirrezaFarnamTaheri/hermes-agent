"""Compare committed histories without checking out or mutating either side."""

from scripts.fork_sync import compare
from utils.git import run_git


def test_divergence_includes_renames_and_preserves_checkout(tmp_path):
    def git(*args):
        return run_git(["-c", "user.name=Test", "-c", "user.email=t@example.org",
                        "-c", "commit.gpgsign=false", *args], cwd=tmp_path, env=None, timeout=15
                       ).check_returncode()

    git("init", "-q")
    shared = tmp_path / "shared file"
    shared.write_text("base")
    git("add", ".")
    git("commit", "-qm", "base")
    git("branch", "fork")
    git("mv", "shared file", "uv.lock")
    git("commit", "-qm", "rename")
    git("branch", "upstream-tip")
    git("switch", "fork")
    shared.write_text("fork")
    git("commit", "-qam", "edit")
    shared.write_text("uncommitted")
    result = compare(tmp_path, "HEAD", "upstream-tip")
    assert result["ahead"] == result["behind"] == 1
    assert result["overlap"] == ["shared file"]
    assert result["review"]["dependencies"] == ["uv.lock"]
    assert shared.read_text() == "uncommitted"
    assert compare(tmp_path, "HEAD", "HEAD")["behind"] == 0
