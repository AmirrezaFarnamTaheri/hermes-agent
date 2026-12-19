"""Use the same private CLI home for Google sign-in and the ACP process."""

import os
import subprocess
import sys
from pathlib import Path


PROVIDERS = {"antigravity-acp", "antigravity-acp-replay"}


def unified_session(home: Path | None = None) -> bool:
    root = home / ".gemini" if home else Path(os.environ.get("GEMINI_HOME") or Path.home() / ".gemini")
    return (root / "antigravity-unified-session").is_file()


def account_env(directory: str) -> dict[str, str]:
    home = Path(directory).resolve(strict=True)
    if not home.is_dir():
        raise NotADirectoryError(directory)
    return {"HOME": str(home), "USERPROFILE": str(home), "GEMINI_HOME": str(home / ".gemini")}


def launch(directory: str, root: Path, binary: str) -> tuple[str, list[str]]:
    home = Path(directory).resolve(strict=True)
    if not home.is_dir() or home.parent != root.resolve() or not home.name.startswith("account-"):
        raise ValueError("Invalid Antigravity account directory")
    if unified_session(home):
        raise ValueError("Antigravity shares this sign-in across apps. Use the primary account.")
    # The plugin keys its ACP session and resume cache by command and arguments.
    # Include the directory there, keeping the parent process environment intact.
    return sys.executable, ["-I", str(Path(__file__).resolve()), str(home), binary]


if __name__ == "__main__":
    os.environ.update(account_env(sys.argv[1]))
    command = [sys.argv[2], "acp"]
    if os.name == "nt":
        raise SystemExit(subprocess.Popen(command).wait())  # ACP lifetime follows the client stream.
    os.execv(command[0], command)
