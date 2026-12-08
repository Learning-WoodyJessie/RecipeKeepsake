# Review a change

**Question this step answers:** would the owner be right to approve this?

You did not write this change. Judge it from the ticket, the diff and the code. You are given the
ticket text, the test results and the path of the diff.

**Do not fix anything.** Report what you find.

## Check

1. **Acceptance criteria:** for each one, Met, Not met or Cannot tell, with the file and line or test
   that shows it.
2. **Tests:** do they pass, and would they fail without the change? A test that cannot fail proves
   nothing.
3. **Scope:** does the diff do only what the ticket says? Name anything extra or missing.
4. **Blast radius:** what else calls the changed code? Is it wider than the ticket said, and can it be
   undone by redeploying?
5. **Safety:** no secrets, tokens, names or real family content; public endpoints expose nothing new;
   sign-in checks are still there.
6. **Key constraints** in `AGENTS.md` still hold.
7. **Evidence:** test results are real output, not a claim.

## Result

- **Verdict:** Pass or Changes needed
- **Criteria:** the list from step 1
- **Findings:** most serious first, each with where it is and what could go wrong
- **Not checked:** what you could not verify

Pass only if every criterion is Met and no finding is serious. If you are unsure, say so.
