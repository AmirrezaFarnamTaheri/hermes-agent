# Hermes fork integration

The original integration combines fork main `d0121b63be` with the 15 commits through upstream `f5d5b38ca3`. The branch includes changes from #10 (`daba036c88`), #11 (`aff096cbd8`) and #12 (`b89ba1ff29`).

The follow-up through upstream `ba1da9d8af` includes the review fixes for #10 (`2d266bc602`), #11 (`9d45e690b8`) and #12 (`34fb954ee6`). Credential strategy selection, health metadata and environment seeding now follow the upstream split under `agent/credential_pool/`.

## Ownership and retirement criteria

| Area | Upstream contract | Fork behavior to retain until upstream has equivalent coverage |
| --- | --- | --- |
| Connector policy | Profile app switches, gateway entitlement and idempotency | Refuse broken policies and check authorization after credential refresh, before storage transfer and on retries. Preserve absent-profile defaults. |
| External effects | Single-call requests and legacy arrays | Keep per-profile receipts for mutations and unclassified actions and stable call identities. Preserve confirmed results, block ambiguous writes, release unsent calls. |
| Memory | Profile and project recall | Retain bounded history and provenance. Undo must never revive an old sharing grant. |
| Goals | Parent already aggregates delegated usage | Settle parent deltas on turn exit and account for late child results separately. Keep caps opt-in and preserve them across compression. |
| Skills | Existing approval and mutation locks | Snapshot approved edits, validate replacement trees, restore after interrupted publication. Require operator review of evaluation regressions. |
| Monitoring | Active registry, session lineage, waiting entries and durable resume | Project owned live and resumable children in the existing list action. Recheck ownership when executing controls. |
| Extensions | Existing plugin host and lifecycle | Keep lightweight imports and subprocess failure tests. Avoid a second extension registry. |
| Runtime and desktop | Python fallback, optional PyO3, source desktop build | Keep differential tests, bounded memo batches, deferred imports, native load checks and renderer footprint checks. |

## Interruption matrix

| Failure | Expected evidence | Reproduction under `bash scripts/run_tests.sh` |
| --- | --- | --- |
| Broken or revoked profile during preparation, refresh or retry | Zero additional requests after denial. A previous attempt remains uncertain. | `tests/tools/test_connector_auth_fail_closed.py`, `tests/tools/test_connector_files.py` |
| Interrupted batch or failed receipt persistence | Confirmed prefix, unknown in-flight item, unsent suffix. A replay cannot duplicate a guarded write. | `tests/tools/test_connectors_execute_status.py` |
| Interrupted directory rename or approved edit | Fully restored tree and usable baseline | `tests/tools/test_skill_versions.py` |
| Parent resumes or cancels during child recovery | Parent wins, no duplicate continuation or cross-session control | `tests/tools/test_delegate_auto_resume_parent_wins.py`, `tests/tools/test_delegate_auto_resume_silent.py`, `tests/tools/test_delegate_control_actions.py` |

## Recovery and limits

Run `python -m tools.connectors.gateway.receipts --preview FILE` on a JSON array of hosted calls with `name` and `arguments`. This local classification leaves payloads out of the output. Conventional read verbs are exempt. Unknown actions default to guarded.

An authorized retry reclaims reservations at least two minutes old for its connector before checking replay identity. A stale worker cannot cross the dispatch fence. Stop the sender before reconciling. Run `python -m tools.connectors.gateway.receipts --all` in the affected profile. Use `--connector slack --release-unstarted` for reservations at least two minutes old that never reached dispatch. A delayed worker loses its reservation. For uncertain attempts, check the destination using the same account. Only after confirming the outcome, use `--connector slack --resolve ID sent` or `--connector slack --resolve ID not-sent` once the record is at least two minutes old. Leave inconclusive records unresolved. A new turn or tool-call ID can bypass replay protection.

Skill rollback journals the directory exchange. The next approved mutation or explicit rollback can recover the previous tree or verify the published copy. Preserve the recovery directory if verification fails. Snapshots retain at most ten versions by default and support text and binary packages up to 2 MiB without links. Executable bits are preserved on supported filesystems. Empty directories are omitted.

Use `/goal --max-cost 0.5 --max-seconds 600 --max-failures 2 check deployment` to opt into pause thresholds. CLI, gateway and TUI settle estimated costs on turn exit. Detached settlement needs a surviving process and matching profile. An in-flight request can exceed a threshold. An upload already handed to a remote process cannot be recalled.

Use `/approvals grants`, `/approvals expire SECONDS PATTERN` and `/approvals revoke PATTERN` for session grants. Use `/memory project why KEY` to inspect provenance. Equivalent spellings such as `DB.host` and `db_host` share a revision history.

## Local measurements

The Windows source build produced 4,804,823 bytes of static renderer dependencies and 31,598,229 bytes across the output tree, measured with `node apps/desktop/scripts/renderer-footprint.mjs apps/desktop/dist`. These numbers exclude an Electron installer. The six targeted desktop suites ran 71 tests. A repeatable release comparison needs the same platform, lockfile, branding and build mode.

The warm token estimator on nested messages peaked at 26,976, 29,184 and 29,184 traced bytes for histories of 100, 2,000 and 10,000 messages in the local probe. The deterministic check limits fingerprint batches to 64. Retained cache bytes, process RSS and inputs with unusually large individual messages require separate measurements.

The restart case exits a subprocess from inside a fake transport before cleanup can run. A second client reads the same profile and rejects the same operation without transport entry. This covers local persistence and leaves actual provider outcomes unverified.

## Next integration check

After fetching upstream, run `just fork-sync-report` before merging. It compares committed histories and lists overlapping paths, including both sides of renames. Review the categorized incoming files for behavioral changes even when paths differ. The report cannot infer behavioral equivalence. Check the actual merge result with the fork workflow. Retire fork code when upstream passes the same behavioral cases. Keep native import checks separate from fallback parity. Record token timing and traced allocation with `python -m evals.agent_runtime_benchmark`. Timing and total process memory depend on the machine.

A local SQLite probe measured medians of 41.75 ms for 20 individual inserts and 3.32 ms for one batch over five samples with readback. The turn writer already batches messages. Three schema probes previously loaded an absent credential pool six times. The shared absence cache now limits this to one load per profile per traversal.

## December follow-up

The upstream sync through 9f1c556a16 preserves weighted and health-based credential selection, then uses upstream selection for the remaining strategies. The plugin settings migration command previews explicit key moves, checks the installed schema and writes a backed-up change only with `--apply`. See the plugin user guide for recovery.

Goal forecasts use observed turn costs. Use `--reserve-cost` with a total cost limit to leave a verification reserve and `--max-delegate-cost` for the child share of the total. They do not impose a profile-wide spending limit. Paired skill trials support evidence-bound approval and a digest-checked rollback. See `evals/evo_skills/README.md`.

The workspace pins fixed glob, minimatch and tar versions. ASAR 3 and rimraf 2/3 need the patches in `patches/` because glob now returns promises. Both node-gyp versions and node-pre-gyp use tar 8’s promise interface for streamed extraction. Retire each patch with its legacy consumer. Verify a frozen install, full and production pnpm audits, archive round trips and async and sync wildcard removal when updating these pins.

## Provider evidence

For an uncertain public GitHub pull request merge, save the original single call
as JSON with its exact name and arguments, including owner, repo, pull_number
and the full expected head sha. Keep this file private. Stop the sender first.

```sh
python -m tools.connectors.gateway.reconciliation --public-github RECEIPT_ID call.json
```

The check compares the stored fingerprint before making an anonymous GET to
api.github.com. It sends the repository and pull number. It refuses redirects
and nonpublic addresses. A disabled connector, unpinned merge, missing record,
unsupported action or inconclusive response returns `unresolved`.

For an offline comparison, add `--saved-response pull.json` with a trusted
GitHub pull request API response. A saved response can be stale or altered.
`saved_evidence_matches` and the live result `effect_observed` both describe
the resulting merge. Neither attributes it to the agent. They leave the replay
guard in place. Verify the outcome before using the receipt resolution command.

## Verification scope

The follow-up through 8742d763e0 exercises a multi-session objective with
controlled transport and judge responses in `tests/evals/test_multi_session_objective.py`.
Separate subprocess cases cover abrupt exits in connector dispatch and cron
claim handoff. Scheduling uses the existing bounded workers and durable ownership.
The agent requires explicit operator approval for publication.

Desktop CI measures the build output on Linux, Windows and macOS. To measure an
unpacked install and idle renderer locally, follow the instructions in
`apps/desktop/scripts/perf/README.md`. An unavailable metric has no measured value.

## Roadmap acceptance on merged main

The comparison from `3f381116dc` to `2c82b20007` found 85 fork-only commits and 44 incoming commits across 91 files. Only `hermes_cli/config.py` and `hermes_cli/tools_config.py` overlapped. Reproduce with `just fork-sync-report --fork 3f381116dc --upstream 2c82b20007`. The upstream changes include concurrent configuration publication and provider selection. Neither dependency lock changed.

The follow-up from `962e7abc70e` to `b692dd169d` added 186 commits across 286 files. Eight overlapping paths included credential seeding, turn context, desktop startup, config publication and delegation recovery. The fork retains its credential strategies. Upstream owns provider selection and gateway admission.

Goal spending now follows compression across active turns and delayed completions. A desktop revision change invalidates pending intervention dialogs. The idle probe waits up to three minutes for a disconnected gateway and settles for another 15 seconds after connection. Builds without the probe remain unverified.

| Objective steps | Evidence in Fork CI | Boundary |
|---|---|---|
| 1–5, 11–15 | `tests/evals/test_multi_session_objective.py`, `tests/hermes_cli/test_goals.py`, `tests/agent/test_tool_guardrails.py` | Controlled model and judge responses exercise project isolation, scoped grants, cost settlement, recovery and reviewed learning. |
| 6, 8–10 | `tests/tools/test_connectors_execute_status.py`, `tests/tools/test_connector_reconciliation.py`, `tests/cron/test_claim_job_for_fire.py` | Transport fixtures and process interruption exercise receipt identity, ambiguous writes and scheduled claims. An uncertain external outcome still requires independent confirmation. |
| 7–10, 16 | `tests/tools/test_delegate_resumable.py`, `tests/tools/test_delegate_control_actions.py`, `tests/contracts/authority/test_subagent_ledger_contract.py` | Restart, ownership and cleanup run against local storage. Monitoring reads at most 200 recent resumable records per profile before filtering ownership. |
| 14–16 | `tests/tools/test_skill_versions.py`, `tests/hermes_cli/test_project_memory.py`, `tests/hermes_cli/test_plugin_update_transaction.py` | Rollback preserves concurrent edits, conflicting aliases stay private, and invalid plugin entrypoints fail before publication. |

The pre-sync Windows x64 unpacked build occupied 417,322,803 bytes in 742 files. One isolated instrumented renderer with a connected local gateway recorded 96.871 ms of task time over 10,006.355 ms after settling for 15 seconds. This single sample measures renderer activity only. Repeat on the same hardware before drawing a performance conclusion. No live external writes or paid model comparisons are part of these acceptance checks.
