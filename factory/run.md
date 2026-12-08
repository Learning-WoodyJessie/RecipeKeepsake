# Run a ticket through the factory

Input: one Jira EOH ticket key. The gates and safety rules in `AGENTS.md` apply.

Read the ticket's status, do the next step or steps, and stop at the next owner gate. The status is
the only memory: running this again continues from wherever the ticket is.

## What to do

| Status | Do | Then stop for |
|---|---|---|
| New or Triage | Triage (`factory/skills/triage.md`). If the outcome is Refine, continue to refine | The owner to move it to Ready |
| Refine | Refine (`factory/skills/refine.md`) | The owner to move it to Ready |
| Needs info | Nothing. List the open questions. If the owner has answered them, ask whether to triage again | The owner |
| Ready | Build, verify and review (`factory/skills/build.md`) | The owner to approve the commit |
| In Progress | Continue the build on its branch | The owner to approve the commit |
| Review | Ask what the owner wants changed. Change only that | The owner |
| Done | Nothing | |

## Rules

- **Read the step's instructions from the file each time**, since they change. If a ticket was already
  refined, check it against the current Ready checklist in `factory/skills/refine.md` and add whatever
  is missing.
- **Never pass a gate yourself.** Do not move a ticket to Ready or Done, and do not commit, push or
  merge without approval.
- Start by saying the ticket, its status and which steps you will run.
- If anything fails (a tool, a test that cannot be fixed, a refused permission), stop and say what
  failed and where the ticket stands. Do not work around it.

## Run log

When you stop, add one comment to the ticket:

**Run log:** date · steps run · result · minutes taken · what the owner had to correct · cost (write
"not recorded" if you cannot see it)
