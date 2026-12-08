# Refine a ticket

**Question this step answers:** what exactly will count as done?

Input: one Jira EOH ticket key that has been triaged. The gates and safety rules in `AGENTS.md` apply.

Refining is not building. Never change code, tests or docs, and never create a branch.

## Steps

1. Read the ticket and its comments. It must be in **Refine**. If it is not, stop and ask the owner
   (a ticket that was never triaged should be triaged first).
2. Read the code the ticket touches, so scope and tests match how it works today.
3. Work out the **blast radius**: if this change goes wrong, what and who breaks?
   - **Touches:** files, endpoints, screens and data
   - **Who could break:** one user, some, or everyone (web and phone)
   - **Undo:** redeploying is enough, or data would need repair
4. Estimate the **size**, with a reason: **small** (one area, a few files), **medium** (several files
   or both backend and frontend), **large** (several behaviours, or a data change). A large ticket is
   cut into slices.
5. Decide the **risk**. **High** if it touches sign-in, sharing, stored recordings or the database,
   or could break things for everyone, or cannot be undone by redeploying. Otherwise **low**.
6. **Check the priority** triage set, now that blast radius and size are known. Keep it or change the
   ticket's priority field, and give the reason.
7. Where a choice is the owner's (behaviour, limits, wording, scope), ask. Do not decide it silently.
8. Rewrite the description. Keep the reporter's words under **Original request**.

## What to write

Use bold headings with indented bullets.

| Section | Low risk | High risk |
|---|---|---|
| **Original request** | yes | yes |
| **Who is affected** | yes | yes |
| **Expected and actual** (bugs) or **Need** (features) | yes | yes |
| **Scope** (in and out) | yes | yes |
| **Blast radius** (touches, who could break, undo) | yes, one line each | yes |
| **Size** and **Priority** (with reasons) | yes | yes |
| **Acceptance criteria** (AC1, AC2 ...) | yes | yes |
| **Test cases** | yes | yes |
| **Risk** | low, with the reason | high, with what could go wrong |
| **Background**, **Test notes**, **Known gaps**, **Definition of done** | no | yes |

- Each acceptance criterion can be checked as pass or fail.
- Test cases include the boundaries: empty, zero, one, just below, at and just above any limit, and
  the failure path.
- A bug has a test that fails today and passes when fixed.
- A large feature is cut into slices; this ticket covers the first one.

## Ready checklist

Before saying the ticket is ready for review, confirm each:

- [ ] Who is affected is written
- [ ] Scope is written, in and out
- [ ] Acceptance criteria are written
- [ ] Blast radius, size and risk are written
- [ ] Priority has been checked
- [ ] No open question is left

Add the label `risk-low` or `risk-high`. Leave the ticket in **Refine** and tell the owner it is ready
to read. **Only the owner moves a ticket to Ready.**
