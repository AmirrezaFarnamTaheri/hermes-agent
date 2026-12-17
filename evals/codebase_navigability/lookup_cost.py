"""Compare returned text for tracked definition lookups. Run from repository root."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import tiktoken


SCRIPT = Path("optional-skills/software-development/code-wiki/scripts/context.py")
CASES = {
    "agent/insights.py": "InsightsEngine",
    "agent/tool_guardrails.py": "ToolCallGuardrailConfig ToolGuardrailDecision LoopCapConfig",
    "hermes_cli/kanban_swarm.py": "SwarmWorkerSpec SwarmCreated SwarmPolicy",
    "hermes_cli/subcommands/computer_use.py": "build_computer_use_parser",
    "hermes_cli/subcommands/insights.py": "build_insights_parser",
    "hermes_cli/subcommands/sessions.py": "build_sessions_parser",
    "agent/memory_manager.py": "MemoryManager",
    "agent/usage_pricing.py": "CanonicalUsage",
    "hermes_constants.py": "get_hermes_home display_hermes_home",
    "run_agent.py": "AIAgent",
    "cli.py": "HermesCLI",
    "gateway/status.py": "looks_like_gateway_command_line",
    "web/src/lib/cron-job.ts": "parseWorkflow buildCronJobPayload",
    "web/src/components/WorkflowSteps.tsx": "WorkflowSteps",
}


def main():
    encoder = tiktoken.get_encoding("cl100k_base")
    extensions = runpy.run_path(str(SCRIPT))["SOURCE"]
    totals = {"grep": 0, "context": 0}
    misses = []
    count = 0
    for path, symbols in CASES.items():
        for symbol in symbols.split():
            count += 1
            baseline = subprocess.check_output([
                "git", "grep", "--no-color", "-n", "-I", "-w", "-F", "-e", symbol,
                "--", *(f"*.{ext}" for ext in extensions),
            ], timeout=180).decode("utf8", errors="replace")
            compact = subprocess.check_output(
                [sys.executable, SCRIPT, symbol], timeout=180,
            ).decode("utf8")
            for name, result in (("grep", baseline), ("context", compact)):
                totals[name] += len(encoder.encode_ordinary(result))
            if not any(row.startswith(path + ":") and row.endswith(" definition?")
                       for row in compact.splitlines()):
                misses.append(symbol)
    print(json.dumps({"queries": count, "misses": misses, "tokens": totals,
                      "reduction": 1 - totals["context"] / totals["grep"]}))


if __name__ == "__main__":
    main()
