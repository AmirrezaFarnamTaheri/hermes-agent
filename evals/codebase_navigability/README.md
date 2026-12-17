# Codebase navigability eval

## Repository-wide definition lookup

With an isolated interpreter containing tiktoken, run
`python evals/codebase_navigability/lookup_cost.py` from the repository root.
The benchmark checks whether the expected file appears as a possible definition
within the default 2,000-character response. It counts returned text using
`cl100k_base` for both commands, across identical tracked source extensions.

On Windows, at base `0067beb7846` with the roadmap changes in progress, all
20 queries found the expected file. Full matching lines from Git used 237,985
tokens in aggregate. The ranked locations used 3,507 (98.5% fewer). Common
names account for much of that difference. These location results omit source
bodies. This does not measure total task cost, subsequent reads, model quality
or the accuracy of inferred call edges.

## Local backend comparison

An offline Windows smoke test on revision `23273e12530` checked whether the
defining file appeared in each command's output. The fixture contained
`agent/{insights,memory_manager,usage_pricing}.py`,
`hermes_cli/{main_agent_cmds,kanban_swarm}.py`,
`tests/agent/{test_insights,test_learning_mutations}.py` and
`tests/hermes_cli/test_kanban_swarm.py` in a temporary Git repository.
The four queries were `InsightsEngine`, `MemoryManager`, `SwarmWorkerSpec`
and `CanonicalUsage`. All commands ran at the fixture root.

| Lookup | Defining files present | Total stdout bytes |
|---|---:|---:|
| `git grep -nwF NAME -- '*.py'` | 4/4 | 6,795 |
| Same command through RTK 1.2.1 | 4/4 | 6,795 |
| Code Wiki `scripts/context.py NAME --chars 500` | 4/4 | 331 |
| CodeGraph 3.1.3 `search NAME --mode symbol --limit 3 --json` | 4/4 | 30,008 |
| ast-grep 0.51.3 `run --lang python --pattern 'class NAME: $$$' --json=compact` | 4/4 | 156,526 |

Use the compact helper for location hints. Read the actual definition before
editing. The graph returns extra metadata and ast-grep includes matched class
bodies. Byte counts depend on paths and output formats. This fixture measures
neither end-to-end task cost nor caller recall. RTK passed this particular
search through unchanged. No project index was created in the source checkout.

### Caller lookup and session recall

Two Windows probes at `ab14e104c1f` used a temporary Git repository and isolated
home directories. To repeat the caller check, stage these Python files with
each statement on its own line.

| File | Contents |
|---|---|
| prices.py | `def quote_total(x):` with body `return x * 2` |
| direct.py | `from prices import quote_total` then `amount = quote_total(1)` |
| alias.py | `from prices import quote_total as calc` then `amount = calc(1)` |
| module.py | `import prices` then `amount = prices.quote_total(1)` |
| mention.py | `# quote_total is documented here` |

Both `git grep -nwF quote_total -- '*.py'` and Probe 0.6.0
(`probe search quote_total .`) located all three caller files and the definition.
Git also returned the comment and showed only the import in `alias.py`.
Probe omitted the comment and included all three call lines. The aliased call
was adjacent to its import, so the result says little about alias resolution
across a larger file.

For recall, append each line below as a user message in a separate Hermes CLI
session. Also index each line as a separate source via Context Mode 2.2.2
(`server.mjs --agent codex`, MCP `ctx_index` with inline content).

```text
amberwheel tracks blue hats
birchgate uses red keys
copperlight opens green doors
driftwood backs orange books
```

Query each first word separately, then query `frostbyte`. Hermes session
search (`SessionDB.search_messages`) and Context Mode (`ctx_search`, worktree
scope) both returned the expected source and fact for 4/4 keys and no hit for
the absent key. Keep native session search for exact recall. This test used
one process per backend and did not measure paraphrases, persistence across
restarts, long-context compression, or access isolation between users.

## Navigability methodology

Measures what a codebase costs an **LLM agent** to work in, as opposed to what it costs the CPU.
Built for the Sep 2026 decomposition (PR #102117) and kept so future refactors are held to the same
numbers. Everything here is offline and deterministic; no model calls.

## The three questions it answers

1. **How much code has to be read to see one definition?** (`bench.py`)
   Workload = every `from <first-party module> import <Name>` in `tests/`, resolved through re-exports
   to the module that *defines* the name. That is ~19k real "locate X" tasks nobody hand-picked.
   Per task: tokens of the defining file, tokens of the symbol itself, overhead = file − symbol,
   whether the file fits a 32k / 128k context, how many 2,000-line `read_file` windows it spans,
   how many unrelated top-level siblings sit in the same file, and the symbol's cyclomatic complexity.
   Tokens are real (`tiktoken` `o200k_base`); falls back to bytes/4 if tiktoken is missing and says so.

2. **What does a careful agent actually pay to look a symbol up?** (`lookup_sim.py`)
   Simulates the policy a good model follows with our tools: `grep -n` for the definition (1 call),
   `read_file` a 200-line window around the hit (1 call), page forward in 2,000-line windows only while
   the definition is still running. Charges tool calls and returned tokens. Same random sample of symbols
   that exist on BOTH trees, so it is a paired comparison.

3. **Shape and runtime.** (`static_metrics.py`, `runtime_bench.py`)
   LOC split (code/comment/docstring), file and function size distributions, elif-chain lengths,
   nesting depth, radon CC/MI, import graph (edges, fan-in/out, Tarjan SCC cycles); fresh-interpreter
   import time / module count / RSS for the entry points, CLI end-to-end, in-process hot paths, pytest
   collection, bytecode footprint. `runtime_bench.py` pins `PYTHONPATH` to the tree and asserts no
   module resolved from another checkout (an editable install will silently cross-contaminate otherwise).

## Usage

```bash
# Independent benchmark environment only — never Hermes's selected environment.
uv venv /tmp/hermes-navigability-bench
source /tmp/hermes-navigability-bench/bin/activate
uv pip install tiktoken radon

# 1 + 2: pass two checkouts (git worktree add is the easy way to get the baseline)
git worktree add /tmp/base origin/main
python evals/codebase_navigability/bench.py /tmp/base base --out out/
python evals/codebase_navigability/bench.py .        head --out out/
python evals/codebase_navigability/lookup_sim.py /tmp/base . --sample 4000 --out out/

# 3
NAV_OUT=out/ python evals/codebase_navigability/static_metrics.py /tmp/base base
NAV_OUT=out/ python evals/codebase_navigability/static_metrics.py .        head
NAV_OUT=out/ python evals/codebase_navigability/runtime_bench.py  /tmp/base base 9
NAV_OUT=out/ python evals/codebase_navigability/runtime_bench.py  .        head 9
```

Use a fresh benchmark path; do not replace an existing environment. Runtime and
pytest-collection measurements also require the target tree's application/test
dependencies. Prepare those in a separate caller-owned output with
`python -m pm.build_env --source <tree> --out <fresh-output> --group dev --group test`
from a PM-prepared checkout, rather than injecting benchmark packages into Hermes.

`bench.py` and `static_metrics.py` take ~2 min each on a 1M-line tree; `lookup_sim.py` ~10 min for
4,000 symbols (it tokenizes every window it "reads"); `runtime_bench.py` ~4 min per tree at 9 reps.

## Reading the results honestly

- `bench.py` measures the **naive** cost (read the whole defining file). It is the number that drops
  ~3× when god files are split, and the one that decides whether a file fits a context window at all.
- `lookup_sim.py` measures the **skilled** cost. It barely moves with a file split, because grep + a
  200-line window already dodges file size. What moves it is (a) the definition itself getting shorter
  and (b) token *density* of the surrounding code. Stripping comments makes each line denser, so a fixed
  200-line window costs more tokens after a comment-stripping refactor even though the code is smaller.
  Both effects are real and pull in opposite directions; report both numbers, not the flattering one.
- Import time goes **up** with a split in Python (per-module overhead), and the import graph's largest
  cycle typically grows (intra-file coupling becomes inter-module edges). Neither is hidden by these tools.

Results for PR #102117 are in the PR description; raw JSON for that run lives in the PR thread.
