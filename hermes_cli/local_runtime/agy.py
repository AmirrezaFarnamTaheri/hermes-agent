"""Use the same private CLI home for Google sign-in and the ACP process."""

import os
import re
import subprocess
import sys
from pathlib import Path


PROVIDERS = {"antigravity-acp", "antigravity-acp-replay"}


def available_models() -> list[str]:
    """Read the official CLI's tab-separated catalog if the ACP probe returned nothing."""
    from hermes_cli.auth_external_process import resolve_external_process_command

    binary = resolve_external_process_command("agy")
    if not binary:
        return []
    try:
        result = subprocess.run(
            [binary, "models"], stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace", timeout=20, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    models = []
    for line in result.stdout.splitlines():
        model, sep, title = line.partition("\t")
        if sep and title.strip() and model and all(c.isalnum() or c in "._-" for c in model):
            models.append(model)
    return list(dict.fromkeys(models))


def unified_session(home: Path | None = None) -> bool:
    root = home / ".gemini" if home else Path(os.environ.get("GEMINI_HOME") or Path.home() / ".gemini")
    return (root / "antigravity-unified-session").is_file()


def account_env(directory: str) -> dict[str, str]:
    home = Path(directory).resolve(strict=True)
    if not home.is_dir():
        raise NotADirectoryError(directory)
    return {"HOME": str(home), "USERPROFILE": str(home), "GEMINI_HOME": str(home / ".gemini")}


def acp_command(binary: str, directory: str) -> list[str]:
    return [binary, "acp", "--gemini-dir", ".gemini", "--app-data-dir", Path(directory).name]


def account_label(directory: str) -> str:
    """Ask the CLI for the signed-in identity only when registering a new account."""
    from hermes_cli.auth_external_process import resolve_external_process_command

    binary = resolve_external_process_command("agy")
    if not binary:
        return ""
    from terminal_backends.local import build_subprocess_env  # health: allow PLC0415 -- this file also launches ACP as a standalone script

    env = build_subprocess_env(scrub_secrets=False, inherit_profile_home=False,
                               extra=account_env(directory) if directory else None)
    try:
        status = subprocess.run(
            [binary, "login", "--status"], env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    match = re.search(r"Signed in as ([^@\s]+)@([\w.-]+)", status.stdout + status.stderr)
    if not match:
        return ""
    name, domain = match.groups()
    return name if domain.lower() == "gmail.com" else f"{name}@{domain}"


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
    command = acp_command(sys.argv[2], sys.argv[1])
    if os.name == "nt":
        raise SystemExit(subprocess.Popen(command).wait())  # ACP lifetime follows the client stream.
    os.execv(command[0], command)
