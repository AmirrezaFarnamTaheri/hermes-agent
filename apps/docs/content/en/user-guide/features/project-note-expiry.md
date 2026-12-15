---
title: "Time-limited project notes"
description: "Limit how long the CLI includes a project note in model requests."
---

# Time-limited project notes

Use `/memory project list` in the local CLI to find a note and its current
revision. To share the note named `runtime` for one week, replace `REV`
with that revision and run `/memory project share runtime REV 7`.

Choose an integer from 1 to 3650 days. Omitting the duration shares the note
until you unshare, edit, undo or forget it. Sharing changes the revision, so
use the updated revision for later changes.

When sharing expires, future turns omit the note. The private copy remains
available in the same profile and worktree. Expiry cannot retract information
already sent. To stop sharing early, run `/memory project unshare runtime REV`.
