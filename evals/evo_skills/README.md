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
failures, cost and latency before promotion. The command never changes active skills.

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

For an offline routing experiment, replace the pending skill option with
`--escalation-budget-micros 10000`. Set `escalation_allowed: true` only for
fixtures where both routes have permission to see the inputs and perform the
task. The adaptive arm uses the second recording once after an unclaimed
baseline failure, only for effect-free cases within the combined cost limit.
It charges both attempts and their sequential time. The oracle simulates a
verifier. Results cannot authorize live routing or a skill promotion.
