<!-- forge:meta
generated_by: visual-polish
generated_at: 2026-12-19T16:36:21Z
depends_on: []
generated_from: {}
content_hash: 33e8d823
-->
# Hermes desktop account review

| Check | Result | Evidence or next action |
|---|---|---|
| Provider and role context | Pass | AccountPanel groups accounts and saved policies by provider. |
| Limits recovery | Pass | account-panel.test preserves the field and value after a rejected save. |
| Pending requests | Pass | A disabled fieldset guards saves. Status announces loading. |
| Quota exhaustion | Pass | The percentage remains text and the full bar uses stripes. |
| Keyboard focus | Partial | AccountPanel restores focus after cancellation. Check keyboard navigation in the installed app. |
| Responsive layout | Pending | Verify account and planner fields at 320px and 1440px. |
| Theme contrast | Pending | Measure controls in both installed themes. |
| Error recovery | Pass | The provider regression test confirms duplicate keys receive a distinct message. |
| Reduced motion | Pass | Only a short optional background transition is used. |
| Web sharing metadata | N/A | Native desktop settings. |

## Form checks

| Control | Validation and authority | Recovery |
|---|---|---|
| Provider strategy | Server options, select on edit | Reset to provider, save explicitly |
| Role accounts | Backend account IDs, missing selections flagged before save | Reset and reselect |
| Weight and limits | Numeric bounds on submit, server validates group | Retain invalid input for repair |
| Additional key | Required secret, password input, backend checks duplicates | Keep input on failure, clear on cancel |
