# Echoes of Home — AI Context (Codex and other agents)

**Read `CLAUDE.md` in this folder before doing anything.** It is the single, maintained source for
architecture, the capture pipeline, the data model, locked decisions, how to run things locally,
current state and known gaps. This file used to hold a separate copy of the original pre-build plan
(the "RecipeKeepsake" `recipes` table, `web/` Next.js "Phase 2", Whisper-only) — that copy had
drifted far from the code and has been replaced by this pointer so the two can't disagree again.

The frontend has its own `frontend/AGENTS.md`.

## Working rules (owner's standing instructions — these override any workflow)

- **New work goes in Jira**, project **EOH**. Every new bug, piece of debt or feature is a Jira issue,
  and work starts from an issue: read its acceptance criteria and scope before changing anything.
  Bugs and debt are tracked in Jira EOH, not `docs/BUGS.md` (kept only as the history of D-numbered
  items up to 2026-12-08). `docs/ROADMAP.md` is reference for phase status.
- **Nothing is committed or pushed without the owner's explicit approval.** Show the diff and a
  proposed branch/commit plan, then wait. This applies even where a workflow such as `/closeout`
  says to commit and push. Approval for one commit or push does not carry over to the next.

## Non-negotiables (full reasoning in `CLAUDE.md` and `.agent/decisions.log`)

- **Two-step pipeline** — translate (Call A, `prompts/translate_audio.py`) and structure (Call B,
  `prompts/structure.py`) are separate LLM calls. Never combine them.
- **Preserve vagueness** — "konjam", "to taste", "until it smells right" go verbatim into
  `cook_notes`, never normalised into `ingredients`.
- **Audio is the source of truth** — always store the raw audio alongside the structured memory.
- **Auth on every endpoint** except the documented public ones.
- **Tests stay offline** — `python -m pytest tests -q` must pass before every push, with every
  external service mocked. `tests/conftest.py` blocks the network in the default run.

## Workflow

Slash-command workflows (`/start`, `/brainstorm`, `/plan`, `/build`, `/audit`, `/kaizen`, `/log`,
`/closeout`) live in `.agent/workflows/`. Decisions: `.agent/decisions.log`. Failure patterns:
`.agent/gotchas.md`. Bugs and debt: Jira project EOH (`docs/BUGS.md` is history only). Roadmap: `docs/ROADMAP.md`.
