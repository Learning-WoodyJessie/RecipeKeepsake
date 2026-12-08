@AGENTS.md

# Notes for Claude Code

`AGENTS.md` (imported above) holds the project rules for every agent. This file adds only what is
specific to Claude Code. Where anything here or in a slash command conflicts with the gates in
`AGENTS.md`, the gates win.

## Slash commands

`.claude/commands/` exposes the workflows in `.agent/workflows/` as slash commands:

| Command | When to use |
|---|---|
| `/start` | Beginning of any new session — orients Claude to current state |
| `/brainstorm` | Before any new feature — Socratic design, produces a PRD |
| `/plan` | After design is approved — TDD-first implementation plan |
| `/build` | Execute the plan — RED-GREEN-REFACTOR cycle per chunk |
| `/audit` | After building — technical + UX quality gate |
| `/kaizen` | After audit — continuous improvement pass |
| `/log` | Capture bugs, debt, or ideas without starting work |
| `/closeout` | End of session — update docs, commit, push |

How they meet the gates until the workflow files are updated:

- `/build` follows gate 1: check the Jira EOH ticket's status with the Atlassian connector first.
- `/log` creates a Jira EOH ticket, not a `docs/BUGS.md` entry.
- `/closeout` stops before its commit and push steps: show the diff and proposed commits, then wait
  for the owner's approval (gates 3 and 4).
