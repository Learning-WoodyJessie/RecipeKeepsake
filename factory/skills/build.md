# Build a ticket

**Question this step answers:** does the change do exactly what the ticket says, with proof?

Input: one Jira EOH ticket key. The gates and safety rules in `AGENTS.md` apply.

## Before changing anything

1. Check the status as gate 1 says. If it is **Ready**, move it to **In Progress**.
2. Read the description, comments, acceptance criteria, scope, blast radius and size. If criteria or
   scope are missing, stop: the ticket needs refining.
3. If the size is large, stop and propose slices.
4. Check the working tree. Changes to tracked files that are not part of this ticket mean stop and ask.
   Leave `.DS_Store`, `.claude/worktrees` and existing untracked files alone.
5. Create a branch from `main`, named `<fix|feat|docs|chore>/eoh-<number>-<short-name>`. If `main`
   does not have the `factory/` folder yet, ask which branch to start from. When continuing a ticket,
   use its existing branch.
6. Run the tests offline and note the result (see "How to run and test" in `AGENTS.md`).

## Build

7. Plan in a few lines: the files you will change and how each acceptance criterion will be checked.
   For a high-risk ticket, show the plan and wait for the owner.
8. Work in small steps. **For a bug, write the failing test first** and show it fails for the right
   reason before fixing it.
9. Stay inside the ticket's scope. Anything else you find becomes a note or a new ticket. If the
   ticket cannot be done within its scope, stop and ask.

The method in `.agent/workflows/plan.md` and `build.md` (test first, small chunks) is useful. Ignore
their commit steps and any checklist for folders that do not exist.

## Verify

10. Run all backend tests offline. If the frontend changed, also run its tests, type check and build.
    A failing test is fixed or reported, never skipped or deleted to get green.

## Independent review

11. Save the diff of the files you changed to `factory/.work/review.diff` (new files included).
12. Ask the reviewer to check it, following `factory/skills/review.md`. Give it the ticket text, the
    test results and the path of the diff. Do not give it your reasoning or conclusions.
13. If it says **Changes needed**, fix and ask again. After **three** rounds without a pass, stop and
    give the owner the findings.

## Stop for the owner

14. Show: what changed, the test results, the review verdict with each criterion, and the proposed
    commit. **Wait. Do not commit.**
15. After the owner approves: commit only those files, add a comment to the ticket with the test
    results and review verdict, and move it to **Review**. Pushing and merging need their own approval.
