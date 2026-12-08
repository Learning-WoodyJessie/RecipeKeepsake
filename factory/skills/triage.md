# Triage a ticket

**Question this step answers:** is this real, and can we act on it?

Input: one Jira EOH ticket key. The gates and safety rules in `AGENTS.md` apply.

Triage is not building. Never change code, tests or docs, and never create a branch.

## Steps

1. Read the ticket and its comments. If its status is Ready, In Progress, Review or Done, stop and ask
   the owner. Otherwise move it to **Triage**.
2. Look for a ticket that already covers it. If one does, report it.
3. Test the claim yourself. Do not trust the ticket, even a recent one.
   - Run the steps or the named tests, offline only (see "How to run and test" in `AGENTS.md`).
   - Check the symptom, not only the suspected cause.
   - If it needs live data, a real account or a paid service to check, do not run it. Say so.
4. For a feature request, there is nothing to reproduce: check who needs it, why, and whether it
   exists already.
5. Never invent missing details. Write them as questions.
6. A different failure found on the way is reported, not fixed. Offer to create a ticket for it.
7. Judge impact (who is affected and how badly). **Change the ticket's priority field** to match, and
   give the reason in the comment.

## Result

Add one comment to the ticket, with these headings:

- **Outcome:** Refine, Needs info, or Propose closing
- **Evidence:** what you ran or read, and what happened
- **Impact and priority**
- **Open questions:** only if there are any

Then:

| Outcome | Move the ticket to |
|---|---|
| Refine | Refine |
| Needs info | Needs info |
| Propose closing | Leave it in Triage; only the owner closes |

Choose **Needs info** when acceptance criteria cannot be written until someone answers, for example
whether the product should do the thing at all. Smaller choices can be settled during refine.

If you could not verify the claim, say that plainly. "Not reproduced" and "not checked" are different.
