---
name: schedule
description: Schedule one open local backlog task for Codex.
schedule: When Noodle requests a scheduling refresh.
---

Read the backlog and task types in `.noodle/mise.json`. Choose at most one
open backlog item. Use its ID as the order ID and its title as the stage
prompt. Write `.noodle/orders-next.json` with one order containing one
`execute` stage. The stage uses `"do": "execute"` and `"with": "codex"`.
Use the configured model. Write `{"orders":[]}` if there is no open task.
Do not edit the backlog, control files, existing orders, or refs.
