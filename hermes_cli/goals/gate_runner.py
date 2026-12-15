"""Bounded subprocess capture for goal checks."""
from __future__ import annotations

import contextlib
import subprocess
import time
from typing import TYPE_CHECKING, Any, Optional

from agent.memory_provider import spawn_context_thread

if TYPE_CHECKING:
    from .manager import GoalGate


def capture_gate(gate: GoalGate, cwd: Optional[str], env, *, cap: int) -> tuple[bool, int, str]:
    """Drain both pipes concurrently. Keep enough bytes for a full UTF-8 tail per stream."""
    from hermes_cli._subprocess_compat import IS_WINDOWS, kill_process_tree, windows_hide_flags

    tails = [b"", b""]
    failures = []

    def drain(pipe, index):
        try:
            with pipe:
                while chunk := pipe.read1(65536):
                    tails[index] = (tails[index] + chunk)[-4 * cap:]
        except OSError as exc:
            failures.append(exc)

    # detached-spawn: ok — awaited gate, kill_process_tree terminates its group on timeout or interruption.
    options: dict[str, Any] = {"creationflags": windows_hide_flags()} if IS_WINDOWS else {"process_group": 0}
    proc = subprocess.Popen(  # noqa: S602 -- operator-authored gate
        gate.command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=cwd or None, env=env, **options,
    )
    deadline = time.monotonic() + max(1, int(gate.timeout_seconds))
    readers = []
    timed_out = False
    try:
        for index, pipe in enumerate((proc.stdout, proc.stderr)):
            reader = spawn_context_thread(drain, args=(pipe, index), name=f"goal-gate-{index}")
            reader.start()
            readers.append(reader)
        for reader in readers:
            reader.join(max(0, deadline - time.monotonic()))
            if reader.is_alive():
                raise subprocess.TimeoutExpired(gate.command, gate.timeout_seconds)
        proc.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        if proc.returncode is None:
            kill_process_tree(proc)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=1)
            for reader in readers:
                reader.join(0.5)
    stdout, stderr = (data.decode("utf-8", "replace") for data in tails)
    if timed_out:
        return False, -1, (stdout + stderr + f"\n[gate timed out after {gate.timeout_seconds}s]")[-cap:]
    if failures:
        raise failures[0]
    combined = stdout + ("\n" + stderr if stderr else "")
    return proc.returncode == 0, proc.returncode, combined.replace("\r\n", "\n").replace("\r", "\n")[-cap:]
