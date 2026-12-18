# Hermes desktop roadmap

Design proposal against `49c53e2334b`. Desktop is the primary surface. Web and CLI features are identified separately. The examples below are proposed behavior and illustrative values. They are not measurements or claims of shipped functionality.

## What should become easier

1. Before sending, know which model, account and project will be used and what leaves the machine.
2. During a run, see the current action, the reason for a wait and the next useful control.
3. Afterwards, see what changed, what was verified, what remains uncertain and where to resume.
4. Between runs, manage tools, memory, permissions and costs without searching through multiple settings pages.

Keep the chat uncluttered. Reuse the composer, existing status stack, transcript, right rail, Inbox, Market and Settings. A healthy single-model chat gets no new persistent panel. Show details on demand, automatically surface only a decision, failure or meaningful change. Keep one owner for each setting. A summary links to that owner.

## First release decision

Build **01 and 02** together. They address a persistent setting and a handoff users can misunderstand today. Ship **03** independently using existing activity data. Add **04** only for operations with trustworthy outcome information. Each release should work without later items.

| Wave | Deliverables in order | Condition for advancing |
|---|---|---|
| A · Trust the handoff | 01 routing, 02 scope, 03 activity, 04 recovery | Users can predict the next route, see a blocker and avoid repeating an uncertain write. |
| B · Understand a run | 05 accounts, 06 budgets, 07 children, 08 results, 09 context | Displayed usage reconciles with the owning source. Missing data stays explicit. |
| C · Manage what persists | 10 memory, 11 recall, 12 tools, 13 permissions, 14 Market | Every consequential change names its scope, shows its effect and survives a reload. |
| D · Reuse and diagnose | 15 routines, 16 branches, 17 workflows, 18 diagnostics | A user can reproduce a failure or reuse work without accidental execution. |
| Optional | 19 code map, 20 performance trends, 21 evidence browsing | Build only when the necessary data exists and the smaller alternative proves insufficient. |

Wave letters indicate order, not a commitment to ship a whole wave. **View** means enough information appears to exist for a useful first slice. **Bridge** means an existing capability needs a verified, scoped desktop read or action. **New data** means a reliable answer needs additional evidence. Confirm the contract before implementation.

## A · Trust the handoff

### 01 · Orchestrator route preview — View first, Bridge for temporary overrides

**Today.** In [PlanDialog](apps/desktop/src/app/chat/composer/plan-dialog.tsx), changing planner or effort and generating writes the profile assignment before requesting a plan. The planner receives draft text. Inserting a plan edits the composer. The chat model executes on Send. [Auxiliary tasks](apps/desktop/src/app/settings/aux-task-rows.tsx), delegation and fallbacks already have settings.

**First slice.** Put two aligned rows in the existing plan dialog. Each shows role, provider, model, supported effort and scope. Use the existing chat model picker for execution. Show the current saved planner next to a pending edit. Make the button say “Save planner and generate” when it will persist a change. If generation fails after saving, say that the setting was saved and offer Retry generation. Preserve the request and editable plan.

**Next.** Offer “This plan only” once the request accepts an isolated override. Keep “Save as profile default” explicit. Never temporarily overwrite shared config and restore it later. If executor changes after insertion, update the preview beside Send. Distinguish a requested route from the actual route confirmed after fallback. Link advanced auxiliary roles from Settings, outside the two-row dialog.

**Pass when** two chats sharing a profile cannot overwrite each other's temporary choices, an unsupported effort is omitted, switching providers clears incompatible options, and inserting a plan issues no execution request. A route change must never silently send the draft to a different provider.

### 02 · Scope and change preview — View

**Problem.** The current connection, profile, agent, project and session can be different owners. A generic “Save” is ambiguous.

**First slice.** At the affected control show the smallest useful phrase, such as “This chat”, “All chats in Research” or “Next session”. On shared settings show old → new and identify the affected agent or profile. For bulk operations show the exact matching count and distinguish toolsets from individual tools. Preserve the existing confirmation pattern for destructive actions only.

**Pass when** changing connection while a dialog is open invalidates a stale submission, a late response from A cannot update B, and an unrelated field edited elsewhere is preserved. Respect prompt caching. Mark next-session changes as pending until they take effect.

### 03 · Live activity and wait reasons — View

**First slice.** Extend the chat status row with one current action and elapsed time. Expand into chronological groups for planning, model calls, tools, approvals, retries and completion. Link a row to its transcript item. Show “Waiting for approval” with Review, “Retry scheduled” with its actual deadline, or “Last update 45s ago” when the reason is unknown. A connection loss is a separate state from a failed run.

**Data.** Reuse session events, recorded timestamps and existing controls. Show a planning step only when correlated to this request. Use a simple ordered list when timestamps or IDs are incomplete. Never display hidden reasoning. Do not invent percentages or an ETA from elapsed time.

**Pass when** replay after reconnect creates no duplicate rows, terminal events stop timers, a stopped turn never resumes animating from late progress, and a collapsed idle chat does no periodic work.

### 04 · Recovery at the failed step — Bridge

**First slice.** Keep errors at the originating message or routine. Project only unresolved, actionable cases into Inbox. Preserve draft, attachments and prior outputs. Give one primary action chosen by the operation's evidence.

| Observed state | Primary action | Guard |
|---|---|---|
| Sign-in expired before dispatch | Reconnect the affected account | Resume only under the intended workspace. |
| Read failed or write definitely never dispatched | Retry that step | Revalidate inputs and permissions. |
| Receipt confirms a write | Open result | Reopening the dialog cannot replay the write. |
| Connection dropped after dispatch | Check outcome | Keep unresolved until evidence arrives. Never auto-resend. |
| Some batch items applied | Review remaining items | Re-read authoritative state before selecting retries. |

[Connector reconciliation](tools/connectors/gateway/reconciliation.py) has a narrow public GitHub merge check. Use it only where supported. Other providers can show the destination and manual verification instructions. Do not imply universal reconciliation.

**Pass when** a simulated disconnect after a successful external action, followed by restart and repeated clicks, causes exactly one dispatch. A manual dismissal records acknowledgment separately from confirmed success.

## B · Understand a run

### 05 · Account and allowance clarity — Bridge

**Today.** [Route allowance](apps/desktop/src/lib/route-allowance.ts) models windows and stale readings. [Account health](agent/account_health/health.py) is profile-local and independent of session selection.

**First slice.** In the model picker show the focused workspace and any limiting window. Expand into account rows with provider, workspace, preferred status, last reported availability, reset time and freshness. Mark the actual account used only when confirmed. Keep account management in one settings destination. Reuse one OpenAI subscription identity across chat and coding where evidenced. Retain separate workspaces, API-key billing and provider-reported limits.

**Pass when** two workspaces under one email remain distinguishable, stale data carries its timestamp, missing quota never renders as zero, and refreshing the panel cannot rotate credentials or change preference. Do not sum overlapping windows.

### 06 · Run budget and cost explanation — Bridge

**First slice.** Add a compact line to run details only for configured limits. For example, “6,000 used · 2,000 reserved · 2,000 available” against a 10,000-token cap. Use a solid bar for settled usage and a patterned segment for reservations. Explain which next action was denied. Show USD only for a valid USD estimate or measured charge, labeled accordingly.

**Data.** [RunBudget](agent/run_budget.py) covers a turn and participating in-process work. Keep turn limits, goal accounting, context occupancy and provider allowance separate. Do not add child totals to a parent that already includes them. Do not assume a separate planning request shares the executor's budget.

**Pass when** two simultaneous workers cannot make the UI show the same reservation twice, cancellation releases the segment only after confirmation, and an unknown price stays unknown. No automatic increase or silent switch to paid API usage.

### 07 · Delegation tree and parallel work — View

**Today.** [Subagent state](apps/desktop/src/store/subagents.ts) already carries parent and delegation IDs, status, goal, model, files, tools and optional costs. The status stack has child controls and a transcript.

**First slice.** Group siblings by delegation ID under the active run. Show “2 complete · 1 running · 1 needs attention”. Expand a child for current tool, elapsed time, last output, reported files and Open session. Reuse existing scoped interrupt and guidance actions. Show a horizontal duration strip only when multiple children have reliable start and end times. Keep the list keyboard-accessible.

**Pass when** duplicate names do not merge workers, absent parents produce standalone rows, stopping one child leaves siblings running, and parallel durations are never added to produce wall time. A control without a bound gateway stays unavailable.

### 08 · Run results and verification receipt — View first, New data for verified results

**First slice.** At the end of a tool-heavy run, group concrete outputs into Files, Checks and External actions. Link to the existing artifact, diff, test output or receipt. Omit empty groups. Distinguish “reported written” from an observed file diff. Mark failed, interrupted and unrun checks separately. Keep the normal answer as the primary content.

**Pass when** a successful build with interrupted tests never yields “All checks passed”, pre-existing edits are not attributed to the agent, and a missing artifact produces a clear unavailable state. Without a starting revision or snapshot, offer the current file only. Never offer blanket rollback.

### 09 · Context pressure and compaction — View

**First slice.** Extend the existing Context Usage panel with labeled categories, measured or estimated totals, the model limit and a link to the largest accessible contributors. Add a before/after compaction row when both readings exist. Explain whether a change affects the current draft or a future session. Keep allowance data visually separate.

**Pass when** an unknown limit produces no percentage, categories with incomplete coverage show an unattributed remainder where valid, and changing the model refreshes the denominator. Opening the panel must never rewrite history, trigger compression or rebuild the prompt.

## C · Manage what persists

### 10 · Memory inventory and maintenance — Bridge

**Today.** [Memory settings](apps/desktop/src/app/settings/memory/memory-layers.tsx) and [maintenance](apps/desktop/src/app/command-center/maintenance.tsx) show layers and storage information. [Project memory](hermes_cli/project_memory.py) has explicit sharing and revision semantics.

**First slice.** Show separate sections for built-in memory, user preferences, current-project facts and connected providers. Each lists its scope, supported actions and last update when known. Open a searchable list with a source label and a detail preview. Start with read-only project facts and existing supported editors. For providers without enumeration, offer their management link and connection status. Show disk bytes and prompt tokens separately.

**Next.** Add review of expiring or conflicting facts only where stable record IDs exist. Preview a revision diff, preserve provenance and check the revision again before saving. Keep sharing a separate explicit decision.

**Pass when** switching projects removes old results immediately, a concurrent edit produces a conflict instead of data loss, and inspecting a private note never shares it or sends it to a model.

### 11 · Why a memory was used — New data

**First slice.** On a turn with an actual retrieval record, offer “Memory used” with source, revision, scope and a link to inspect the record. Distinguish retrieved candidates from items included in the request. Never infer influence on an answer. Do not re-run retrieval to reconstruct history.

**Pass when** editing a memory later does not rewrite the old attribution, a deleted or inaccessible source reveals no text, and sessions without records omit the affordance. Store references rather than duplicate private content. Defer this item if references cannot be captured cheaply.

### 12 · Tool readiness and cleanup — View

**Today.** [Toolsets](apps/desktop/src/app/capabilities/toolsets/toolsets-tab.tsx) supports search, enabled counts and filtered bulk changes. [Usage data](apps/desktop/src/app/capabilities/toolsets/tool-calls.ts) comes from a cached 365-day scan.

**First slice.** Add “Needs setup” and “Enabled with no recorded calls” filters. A row explains the blocking reason and links directly to the applicable sign-in, missing configuration or installation step. Show the actual observation period and coverage. A tool can be configured globally yet unavailable to this agent.

**Pass when** analytics loading or failure cannot classify a tool as unused, a tool shared by multiple toolsets is counted once in a unique-tools total, and search plus filters define the exact bulk target set. Never disable a tool automatically based on usage.

### 13 · Effective permissions and grants — Bridge

**First slice.** From an approval prompt and the corresponding agent settings, show action, destination, requesting agent, current scope and expiry when known. Separate configured capability, granted permission and the pending action. Offer revocation only for grants the backend can revoke. Reuse the existing approval authority.

**Pass when** a changed destination invalidates stale approval, an expired request cannot be approved from another window, and a revoked grant is rechecked on the next action. Revocation does not claim to undo completed work. Redact tokens, private headers and sensitive arguments.

### 14 · Market update and translation review — Bridge

**First slice.** Preserve compact browsing, favorites and hidden entries. On installation or update, summarize publisher, source revision, requested permission changes and any staged transformation. Show separate badges for listing translation and installed Markdown translation. Expand to a before/after prose diff, skipped files and unresolved content. Reuse [staged Markdown handling](hermes_cli/market_translation.py) and [installation review](apps/desktop/src/app/settings/plugin-install-modal.tsx).

**Pass when** mixed-language instructions with code fences, commands, identifiers and links preserve protected material, a source revision change invalidates the review, and cancellation or translation failure leaves the existing installation untouched. Do not promise complete translation of binaries or executable source. Offer restoration only with a verified previous package.

## D · Reuse and diagnose

### 15 · Routine reliability — View first, Bridge for missed executions

**Today.** [Routine runs](apps/desktop/src/app/routines/routine-runs.tsx) already shows time, duration, outcome and session links. Keep this table. Add a compact last-ten-outcomes strip on the routine detail page. Each mark opens the matching row. Use distinct text or icons for failed, still running, stopped and succeeded. Show the next fire time with timezone, last confirmed success and current failure streak.

**Next.** Explain missed runs only when schedule history, pause periods and scheduler claims support that conclusion. Show the configured catch-up policy before offering a manual run. Keep “Run now” separate from “Retry failed step”.

**Pass when** a pause, daylight-saving transition and a schedule edit do not generate false missed-run alerts. A partial history says “Last 10 recorded runs”. A double click cannot launch duplicate runs. A failed delivery after successful work offers delivery recovery only where supported.

### 16 · Branch comparison and safe resume — View

**First slice.** Use [session branch metadata](apps/desktop/src/lib/session-branch-tree.ts) in the existing session menu. Offer “Compare with parent” when ancestry is known. Show the common turn once, then two short previews with model, outcome, artifacts and checks. Load divergent messages on demand. On narrow screens use a branch selector with the same scroll anchor.

**Boundary.** State what a fork copies. Conversation history does not restore files, external actions, credentials or provider settings. Distinguish an intentional fork from a compression continuation. Reuse existing rewind and branch actions.

**Pass when** an archived or inaccessible parent produces an honest partial view, very long branches stay paginated and comparing two sessions sends no model requests. A stale message ID cannot rewind a different branch.

### 17 · Reviewed workflow reuse — Bridge

**Today.** [Web Cron](web/src/pages/CronPage.tsx) has a [step editor](web/src/components/WorkflowSteps.tsx) and an explicit review step. Desktop routines already have a sheet, templates and history.

**First slice.** Offer “Use steps from…” inside a desktop routine draft. Copy reviewed instructions only. Keep the destination agent, schedule, credentials, permissions and delivery target unchanged. Show an ordered, editable list and the exact prompt that will be saved. Edits invalidate the preview. Require review before saving. Keep the existing free-text editor for ordinary jobs.

**Pass when** a round trip through desktop and web preserves step order and text, an unrecognized format stays editable as raw text, switching profile cannot publish a draft to another owner, and saving never triggers an immediate run. Do not add a node canvas or imply step-level execution tracking from prompt text.

### 18 · Connection diagnostics and safe support copy — View first

**First slice.** Extend the existing connection detail or sign-in recovery panel. Show the last successful gateway contact, current machine, authentication state, service version and the first known failing dependency. Link directly to reconnect, reauthenticate or update as appropriate. Separate local desktop health from remote gateway health.

**Next.** “Copy diagnostic summary” opens a preview built from allowlisted fields only. Include timestamps, versions, stable error categories and supported capabilities. Exclude tokens, login links, prompts, tool arguments, email addresses, raw paths and provider response bodies. Copy locally on request.

**Pass when** an offline gateway cannot be mistaken for an expired subscription, a healthy connection does not poll more frequently, and a fixture containing secrets in every free-text field leaks none of them into clipboard output.

## Optional · Prove the value first

### 19 · Code navigation and dependency map — Bridge

**Question.** “If I change this symbol, what should I inspect?” Start from a symbol in a file preview, diff or reported change. Default to grouped results with file, line, relationship and evidence. Open the source in place.

**Smallest version.** The optional [code-wiki lookup](optional-skills/software-development/code-wiki/scripts/context.py) ranks tracked locations and can suggest Python call sites. Its candidates are not a complete graph. Use only a sanctioned, opt-in adapter on the machine owning the project. Without one, offer existing source search. Never silently install an indexer or execute arbitrary project scripts.

**Graph threshold.** Only expose a diagram if typed edges are available and it improves navigation over the list. Use one selected symbol, callers on the left and dependencies on the right, with at most 20 visible neighbors initially. Show hidden counts, relation legend, index revision and freshness. A stale index must not certify impact. Keep the list as the accessible equivalent. The existing [Star Map](apps/desktop/src/app/starmap/index.tsx) visualizes profile learning over time and should stay separate.

**Pass when** identically named symbols can be disambiguated, cycles terminate, unresolved calls stay candidates, worktree changes invalidate stale results, symlinks cannot escape project scope and closing cancels work. No index creation, watcher, layout or background scanning on app launch.

### 20 · Performance trends for real bottlenecks — New data

**First slice.** Use existing [launch reporting](apps/desktop/src/app/gateway/report-startup-latency.ts) and [chat probes](apps/desktop/src/app/chat/perf-probe.tsx) for engineering measurements. Keep a user-facing “Why was this slow?” breakdown conditional on reliable timings. Separate startup to usable composer, send to first visible output, tool waits, approvals and rendering. Treat overlapping spans as overlapping. A stuck approval is not provider latency.

**Next.** If the data is useful, add a small diagnostics table with median, p95, sample count, date range and build. Separate cold and warm starts, local and remote gateways, and unlike routes. Hide p95 for fewer than 20 samples and label small cohorts. Keep bounded local aggregates, no message content and no new outbound reporting.

**Pass when** disabling collection stops instrumentation, missing timestamps give an incomplete breakdown, and opening diagnostics creates no provider calls. If the panel cannot identify an actionable bottleneck, retain the development probes alone.

### 21 · Evidence and source browsing — Bridge

**First slice.** On a research or coding answer with structured references, group citations by document or repository revision. Open the exact cited excerpt with its location. Link back to the answer. Indicate changed, missing and inaccessible sources. Use the existing artifact viewer and current profile permissions.

**Data rule.** References supplied by the model are citations. Label a match as checked only when the source and location were independently resolved. Resolving a citation says nothing about whether the conclusion follows. No silent web fetch, re-index or second model call.

**Pass when** a moved file is not silently attributed to a different revision, a revoked source reveals no cached excerpt, repeated citations can be navigated individually and plain answers incur no extra work.

## Three examples for design review

### Before a plan

```text
Plan this request
Planner    Provider A / Model 1    High      Research profile
Executor   Provider B / Model 2    Medium    Current chat

Only the draft text goes to the planner.
Saving this planner changes future plans in Research.
                         [Cancel] [Save planner and generate]
```

In the unchanged state the primary action is “Generate plan”. When the plan is ready, use “Insert into draft”. Never label insertion as “Run”.

### During a parallel run

```text
Waiting for approval · 2 of 3 workers finished        [Review]
  ✓ Inspect configuration          18s                 [Open]
  ✓ Check dependencies             27s                 [Open]
  ◇ Apply patch                    Waiting for you     [Review]

Turn budget   6,000 used   2,000 reserved   2,000 available
```

The summary and child Review actions open the same approval. Hide the budget line without an applicable cap. A single worker never needs an empty tree.

### After an interruption

```text
Build completed       Open artifact
Tests interrupted     38 passed before interruption
Publish unconfirmed   Connection lost after dispatch
                      [Check outcome] [Open destination]
```

Do not present “Retry all”. Preserve verified work and make uncertainty visible at the affected step.

## Release checks

| Area | How to verify | Failure condition |
|---|---|---|
| Usability | Give a tester two chats on one profile, two workspaces on one login and one pending plan. Ask which model will execute and what changes permanently. | They must send a request, leave the dialog or inspect raw configuration to find out. |
| Live routing | Use synthetic text and two distinguishable live models. Capture the effective provider, model and supported effort at both requests, then force a fallback in a controlled test. | A saved choice is presented as proof of execution, or insertion sends the task. |
| Isolation | Resolve requests in reverse order while switching local and remote profiles. Revoke permission with a detail panel open. | Old results, actions or cached sensitive previews appear under the new owner. |
| Recovery | Disconnect before dispatch, after dispatch and after receipt. Restart and reopen two windows. | Duplicate side effects, stale approval or unsupported success claim. |
| Accessibility | Keyboard-only flow, screen reader, reduced motion, high contrast, dark/light themes, RTL, 200% zoom and narrow panes. | A status depends on color, hover, motion or graph position. Focus is lost after closing an overlay. |
| Performance | Compare the same production build settings and fixtures before and after each slice. Test a long chat, a parallel run and five minutes of connected idle. Record first usable input, scroll stalls, retained memory and extra requests. | New startup scans, hidden-panel timers, growing subscriptions after repeated open/close, or a repeatable slowdown outside baseline variation. |
| Compatibility | Exercise an older gateway without the new fields, missing analytics, stale quota, offline mode and a read-only agent. | Empty values are rendered as facts or unsupported actions appear enabled. |

Use focused component tests for state transitions, integration tests for owner and persistence boundaries, and a packaged-app check for visible behavior. Record which were simulated and which used live services. A passing build alone does not close a feature.

## Cut list

Defer a second global dashboard, an always-on resource monitor, a full-repository 3D graph, an independent workflow engine, automatic memory rewriting, automatic tool disabling and speculative “agent quality” scores. Prefer an inline explanation, filtered list or direct action. Add a new visualization only if it answers a question faster than those alternatives.
