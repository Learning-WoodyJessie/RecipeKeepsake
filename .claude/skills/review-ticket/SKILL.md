---
name: review-ticket
description: Independently review the current change for a Jira EOH ticket against its acceptance criteria. Use for "review EOH-3". Changes nothing.
---

Collect the ticket text, run the tests offline, and save the diff to `factory/.work/review.diff`.
Then delegate to the `reviewer` agent with those three. Pass its verdict back without softening it.
