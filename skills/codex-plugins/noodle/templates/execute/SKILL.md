---
name: execute
description: Complete one assigned task in a linked worktree.
schedule: When the scheduler selects an open local task.
---

Keep changes within the assigned task. Follow repository conventions and use
the assigned linked worktree. Run the relevant tests and report the results.
Commit the intended changes in the worker's Git transaction. Noodle handles
review and integration. Leave the primary checkout, approval state and
integration ref untouched. The parent session's poteto-mode is not inherited.
