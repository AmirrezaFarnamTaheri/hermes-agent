"""Interpreter for workflow steps run in isolated Bash test environments."""

import shlex
import sys
from pathlib import Path


def provide_python3(directory: Path) -> None:
    python = directory / "python3"
    executable = shlex.quote(Path(sys.executable).as_posix())
    python.write_text(f'#!/bin/sh\nexec {executable} "$@"\n', encoding="utf-8", newline="\n")
    python.chmod(0o755)
