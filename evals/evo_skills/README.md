# evo_skills — skill lookup / catalog rescan benchmark

Measures `skill_view` (through `registry.dispatch`, i.e. `_skill_view_with_bump`, the
model-facing caller) and `skills_list` catalog rescans (drop catalog rows only to simulate TTL expiry;
explicit `clear_skills_cache()` also purges the parse memo) on public fixtures only:

- `bundled`: the repo's `skills/` as the profile dir; `optional-skills/` and an
  **overlapping** root (`<profile>/skills/research`) as `skills.external_dirs`.
- `stress`: the same plus 1500 synthetic skills (3 references + 10 assets each) under a
  third external root, declared names differing from directory names.

```
python3 evals/evo_skills/bench_skill_view.py build OUT/bundled --repo <tree>
python3 evals/evo_skills/bench_skill_view.py build OUT/stress  --repo <tree> --stress 1500
python3 evals/evo_skills/bench_skill_view.py ab --base <baseline tree> --cand <candidate tree> \
    --home OUT/bundled --home OUT/stress --out bench.json --core 7 --reps 5 --repeat 3
```

Each case runs both arms in fresh subprocesses, randomized AB/BA, pinned with `taskset`;
the worker asserts it imported the tree under test. Raw per-call ns and sha256 digests of
every tool output (parity) are recorded. Knobs: `--stress N`, `--reps`, `--repeat`,
`--names`, `--core`, `--seed`; code knob `tools.skills_tool._PARSE_MEMO_MAX`
(`1` approximates the baseline parse-every-file behaviour; default 4096).

Scope limits: single-process warm path; the system-prompt skill index
(`agent/prompt_builder.py`) and the legacy flat-`<name>.md` `rglob` walk inside
`_collect_skill_candidates` are unchanged (the rglob is now the largest remaining cost on
the stress tree).

## Compare recorded task outcomes

Run `python -m evals.evo_skills.paired oracle.jsonl baseline.jsonl candidate.jsonl`
on sanitized, held-out fixtures. Freeze the inputs and expected results independently
of the model. Record one row per case per arm including all retries. Use fixture
digests for identity, normalized artifact hashes for observations and ordered
effect IDs from a simulated tool recorder. Never replay live writes.

An example oracle row and the corresponding run row follow.

```jsonl
{"case":"resume","fixture":"v1","expected":"saved","effects":["commit-A"]}
{"case":"resume","fixture":"v1","observed":"saved","effects":["commit-A"],"claimed_done":true,"cost_micros":20,"elapsed_ms":50}
```

Exit 2 indicates invalid input. Exit 1 flags regressions, mismatched effects,
false completion or zero verified cases. Exit 0 still requires review of remaining
failures, cost and latency before promotion. By default the command leaves active skills unchanged.

### Check workspace and memory evidence

For file-producing tasks, give each arm a fresh, isolated output directory.
After the process stops, run `python -m evals.evo_skills.evidence OUT` and
merge its JSON object into that arm's recorded row. Build the oracle's
`workspace` the same way from independently prepared expected files.
The map uses relative paths and SHA-256 digests. Any extra, missing or
changed file fails the case. Empty directories and permissions are outside
the comparison. Keep the report outside OUT. Use trusted, static fixtures.

Use `allowed_memory` to enumerate every ID a case may retrieve, including
the required IDs. Any other recall fails the isolation check. To check
claims independently of the final answer, put `expected_claims` in the
held-out oracle and `claims` in both runs. Use opaque IDs assigned by an
independent reviewer or extractor. The scorer compares exact sets. It
cannot detect facts the extractor missed. Empty sets are valid.

Run `python -m unittest evals.evo_skills.test_recall` to replay the offline
controls for cross-profile retrieval, restricted recall, invented claims
and omissions. The weekly workflow exercises the verifier without model calls.

For memory tasks, add `"required_memory": ["decision-1", "correction-2"]`
and/or `"forbidden_memory": ["other-profile-3"]` to an oracle row. Record
`"recalled_memory"` in both arms from the IDs actually exposed to the
model, even when the answer omits them. Use opaque IDs and synthetic facts.
An empty list records an observed empty retrieval. Omitting required
evidence invalidates the run. The report lists failing case IDs without
printing recalled content. Evidence failures require review and cannot
be erased by an adaptive retry. Existing rows without these checks still
use their outcome and ordered effects. The evaluator trusts its recorder.

### Review a staged skill

An operator can attach offline evidence to an existing pending change with
`python -m evals.evo_skills.paired oracle.jsonl baseline.jsonl candidate.jsonl --pending-skill ID`.
Before the trial, use `approval.write_approval.skill_candidate_digest(record)` on
the staged record from `get_pending("skills", ID)`. Record that digest in each
candidate row as `proposal_sha256`. Keep the same profile for recording and review.

The first recorded trial pins the held-out cases, expected answers, fixtures
and effect lists. Reruns can change the candidate recording. Changing the
oracle requires a new proposal.

Once a trial is attached, `/skills pending` shows the verified count. Both individual
and bulk approval refuse partial results or a changed proposal. Rerun the evaluation
after a correction. Passing still requires human approval and the usual skill checks.
The digest binds the proposed operation, not the underlying workspace. The operator
is responsible for independent fixtures and trustworthy recorded results.

### Approve a conditional creation

Inspect the staged content and both recordings yourself. For a new single skill,
the report includes `approval_sha256` only when at least two distinct fixtures
pass, a baseline failure improves, all cases are effect-free, and total spend,
p95 latency and interventions do not increase. Each candidate must claim
completion and recover from any attempted recovery. To authorize publication
on a repeat run, add `--approve-evidence SHA256` to the same pending command.
The digest covers the oracle and both recordings, including the proposal digest.
This is an explicit approval, valid only for that pending operation. A digest
cannot prove that recordings are genuine. Never pipe unreviewed output into
this option. Edits and batches still use the normal approval workflow.

### Recover a regressed local skill

Record the `sha256` from `approval.skill_versions.snapshot_skill` as
`skill_sha256` in each arm's rows when capturing that version. Review the
recordings, then run the comparison with `--rollback-skill NAME` instead of
`--pending-skill`. This authorizes recovery of a top-level local skill on
regression or unsafe effects. The entire baseline must pass, its snapshot
must still be eligible and the active tree must still match the candidate.
The rejected tree is saved for manual inspection. Matching copies are excluded
from automatic selection while the safety snapshot is retained. A regression
still produces a nonzero exit even if the report confirms recovery.

For an offline routing experiment, replace the pending skill option with
`--escalation-budget-micros 10000`. Set `escalation_allowed: true` only for
fixtures where both routes have permission to see the inputs and perform the
task. The adaptive arm uses the second recording once after an unclaimed
baseline failure, only for effect-free cases within the combined cost limit.
It charges both attempts and their sequential time. The oracle simulates a
verifier. Results cannot authorize live routing or a skill promotion.

Combine `--escalation-budget-micros` with `--total-budget-micros` to
reject strategies whose total cost across all cases exceeds the replay
budget. Failed attempts count toward both limits. A strategy with an
unsuccessful recovery is ineligible even if the final answer matches.
These limits apply to offline recommendations only.

The report selects one `recommended_strategy` across the full replay. Each
case must pass and fit the per-case budget, including both attempts on a
retry. Total human interventions cannot exceed the baseline. A direct
candidate run requires permission on every case. The adaptive arm can
retry only permitted failures. Selection minimizes total cost, then p95
latency, keeping the baseline on an exact tie. A `null` recommendation
means no strategy qualified or a case required writes. Validate the choice
on fresh examples before changing a route.
