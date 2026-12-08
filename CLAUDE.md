# Echoes of Home — AI Context

*"Every family carries a world. Don't let it fade."*

Voice-first family memory preservation app. Core use case: record a grandmother narrating a recipe in Telugu → transcribe (Gemini, Whisper fallback) → translate + structure via LLM → permanent keepsake with audio playback, search, and language switching.

**Stack:** FastAPI (Python) + Next.js static frontend (`frontend/`, also wrapped as Android/iOS apps via Capacitor) + Supabase (auth, Postgres, storage) + Gemini (transcription) + OpenAI (GPT-4o, DALL-E 3, Moderation, whisper-1 fallback). Hosted on Railway.

See `docs/ROADMAP.md` for phase status and what comes next. Bugs and debt are tracked in Jira project **EOH**.

## Working rules (owner's standing instructions — these override any workflow below)

- **New work goes in Jira**, project **EOH**. Every new bug, piece of debt or feature is a Jira issue,
  and work starts from an issue: read its acceptance criteria and scope before changing anything.
  Bugs and debt are tracked in Jira EOH, not `docs/BUGS.md` (kept only as the history of D-numbered
  items up to 2026-12-08). `docs/ROADMAP.md` is reference for phase status.
- **Nothing is committed or pushed without the owner's explicit approval.** Show the diff and a
  proposed branch/commit plan, then wait. This applies even where a workflow such as `/closeout`
  says to commit and push. Approval for one commit or push does not carry over to the next.

## Development Workflow

This project uses a 7-step SDLC. Use these slash commands to manage development:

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

Workflow files live in `.agent/workflows/`. Project decisions in `.agent/decisions.log`. Failure patterns in `.agent/gotchas.md`.

---

## Why this project exists

Key new concepts being learned here:

| Layer | Concept being learned |
|---|---|
| `tools/transcribe.py` | Multimodal input + language handling — Telugu audio, code-switching, dialects |
| `prompts/translate_audio.py` | Two-step LLM pipelines — translate then structure (not combined) |
| `prompts/structure.py` | Preserving imprecision — vague details are data, not noise |
| `pipeline/` + Supabase | Semantic memory — memory as structured artifact with raw audio |
| `frontend/` | Search + playback — making captured knowledge navigable |

---

## Architecture (current)

```
pipeline/               ← the capture pipeline, one stage per file
  transcribe.py         ← Stage 1: audio → TranscriptResult (raw + English, Call A inside)
  transform.py          ← Stage 2: TranscriptResult → RecipeData (Call B)
  persist.py            ← Stage 3: RecipeData + audio → saved memory row
  models.py             ← stage interfaces (TranscriptResult, RecipeData, SavedRecipe)

tools/
  transcribe.py         ← Gemini 2.5 Flash → Gemini 2.0 Flash → OpenAI whisper-1 fallback chain
  storage.py            ← Supabase CRUD: memories, people, images, translations, rate limits
  groups.py             ← family groups: create, join, membership, shared memories
  jobs.py               ← background capture job state (capture_jobs table)
  features.py           ← who gets background capture (env allowlist / flag)
  video.py              ← ffmpeg: keep only the sound of an uploaded video
  alerts.py             ← email the operator (Resend) when a failure needs a human
  errors.py             ← any pipeline exception → safe user message
  glossary.py           ← loads data/telugu_cooking_terms.yaml
  config.py             ← load_config() — single source; import from here only

prompts/
  translate_audio.py    ← Call A: Telugu → English (faithful, preserves vagueness, temperature=0)
  structure.py          ← Call B: English → structured recipe JSON
  translate_fields.py   ← memory fields → en/te/hi/kn/es/fr, with _SCRIPT_RULES
  image.py              ← DALL-E 3 with recipe-enriched prompt (vessel/region/garnish/texture)
  llm.py                ← LLMProvider ABC + OpenAIProvider

scripts/
  serve.py              ← FastAPI app; serves the API and the built frontend (frontend/out)
  capture_jobs_api.py   ← background capture: upload once, review the draft later
  capture_video_api.py  ← video → background capture (sound only)
  save_video_api.py     ← video → "Their voice" memory (sound only), POST /save-video
  capture.py            ← CLI pipeline, local development only
  make_assets.py        ← app icon + splash screen generation

frontend/               ← Next.js 16 static export (output → frontend/out), also wrapped by Capacitor
  app/  components/  lib/  tests/   (has its own CLAUDE.md / AGENTS.md)

tests/                  ← pytest, all external services mocked; fakes in tests/fakes/
  evals/                ← live-model evals, excluded by default (-m evals)
data/
  config.yaml           ← model per stage, transcription provider, rate limits
  telugu_cooking_terms.yaml ← glossary injected into transcription + Call A
  migrations/           ← partial: 001, 003–006 only (see Known gaps)
android/  ios/          ← Capacitor native shells
```

---

## Code Flow Diagram

```
[Audio / video upload]           frontend/app/(app)/… → POST /capture, /capture/jobs, /capture/jobs/video
       |                         (video: tools/video.py keeps only the sound)
       v
[Transcription]                  tools/transcribe.py — Gemini 2.5 Flash, falls back to whisper-1
       |
       v
[Call A: translate]              prompts/translate_audio.py → translate_to_english()
       |                         (pipeline/transcribe.py runs both, returns TranscriptResult)
       v
[Moderation]                     serve.py _moderate_transcript() — OpenAI Moderation API
       |
       v
[Call B: structure]              prompts/structure.py via pipeline/transform.py → RecipeData
       |
       v
[Image]                          prompts/image.py (DALL-E 3), stored by tools/storage.py
       |
       v
[Review + save]                  frontend review wizard → pipeline/persist.py → memories row
```

**Note:** `prompts/llm.py` defines `LLMProvider(ABC)`.
`ABC` is Python's Abstract Base Class mechanism: it makes `LLMProvider`
an interface-like class so subclasses like `OpenAIProvider` must implement
`generate()` before they can be instantiated.

---

## End-to-End User Flow

1. **Add People** — Manage family narrators (name, relationship, photo, bio)
2. **Add Profile** — Set up user profile (name, preferences, settings)
3. **Record Voice** — Capture audio narration from selected narrator
4. **Convert to Recipe** — Process audio through transcription, translation, and structuring pipeline
5. **Save Recipe** — Review and save structured recipe with audio, transcripts, and metadata

---

## Two-step LLM pipeline (core design decision)

```
Audio recording (Telugu)
  → Transcription (Gemini 2.5 Flash, whisper-1 fallback) → raw transcript (Telugu + English code-switching)
  → Call A (Translation): faithful translation to English, preserve vague terms
  → Call B (Structuring): extract title, ingredients, steps, cook_notes, review_flags, category
  → Supabase insert into memories: { audio_url, transcript_raw, transcript_english, ingredients, steps, cook_notes, … }
```

**Why two calls, not one:**
Combined translate+structure causes the model to normalize vague details ("a little" → "1 tsp"). Keeping them separate lets Call A be a faithful translator and Call B be a structurer — each with a single job.

---

## Memory storage schema (Supabase)

The `CREATE TABLE` for `memories` is **not in the repo** (see Known gaps). These are the columns the
code writes (`pipeline/persist.py`, `scripts/serve.py` save endpoints) — check the live schema before
relying on anything not listed here:

```
memories
  token, slug                 -- public identifiers (token = owner links, slug = pretty URL)
  type                        -- recipe | song | story | fable | wisdom | poem
  title, narrator, user_id, recorded_by_email, recorded_by_name, recorded_at, language
  audio_url                   -- path in the private audio bucket; the source of truth
  transcript_raw              -- transcription output verbatim
  transcript_english          -- Call A output
  ingredients   jsonb         -- [{ item, quantity }]  (empty for non-recipe types)
  steps         jsonb         -- ["step 1", ...]
  cook_notes    text          -- vague quantities preserved verbatim
  review_flags  jsonb
  image_url, tags, portal_visible, translations cache, content (read for card titles)
```

Other tables in use: `people`, `profiles`, `family_groups`, `family_group_members`, `viewers`,
`reactions`, `rate_limits`, `capture_jobs`.

---

## Key constraints

- **Two-step translation** — never combine translate + structure into one LLM call
- **Preserve vagueness** — "konjam", "to taste", "until it smells right" are data, not errors
- **Audio is the source of truth** — always store raw audio URL alongside structured memory
- **Telugu + English code-switching** — the transcription prompt handles it, Call A cleans it up
- **Tests must pass before every push** — all LLM/API calls mocked. `tests/conftest.py` forces fake
  keys and refuses any outbound connection in the default run, so a test that forgets a mock fails
  loudly instead of calling a live service. Patch what the code actually calls: functions captured
  in `JobDeps` at import must be replaced on `_job_runner.deps`, not on `scripts.serve`

## Architectural Decisions — Quick Reference

These are locked. Read `.agent/decisions.log` for full reasoning before reconsidering any of them.

| Decision | What | Why |
|---|---|---|
| **Two-step pipeline** | Translate (Call A) and Structure (Call B) are separate LLM calls | Combined call normalises vague measurements — that imprecision is the valuable data |
| **`cook_notes` field** | Vague quantities live verbatim here, never normalised into `ingredients` | "Until it smells right" is authentic voice, not noise |
| **Gemini-first transcription** | `tools/transcribe.py`: Gemini 2.5 Flash → 2.0 Flash → whisper-1; glossary terms in the prompt. `language` defaults to `"auto"` (prompt asks Gemini to detect it); whisper-1 always auto-detects because it does not accept `"te"` | Gemini handles Telugu regional dialects far better; Whisper kept only as the highly available fallback. Replaces the old "Whisper `language="te"`, never auto-detect" rule |
| **Unicode script enforcement** | `_SCRIPT_RULES` in `prompts/translate_fields.py` as first system prompt rule | Without it GPT-4o romanises Telugu ("konchem" instead of "కొంచెం") |
| **Auth on every endpoint** | Supabase JWT via `Depends(require_auth)` on all recipe/translate/image routes | Personal family archive — no content accessible without login. Exceptions by design: `/health`, `/public/memory/{shortcode}`, `/m/{shortcode}`, family invite preview |
| **People profiles in Supabase** | People CRUD in `tools/storage.py` (`/people` routes); `localStorage` only as session cache | Voice recordings + photos + bios = sensitive data needing encryption + cross-device access |
| **Sharing** | Collection/portal and family groups stay behind sign-in; a single memory can be shared publicly, opt-in, via an 8-char shortcode (`/m/{shortcode}` → `/m?code=`, safelisted fields only, IP rate-limited) | Changed from "invite-only, no public tokens" on 2026-09-22 — see `decisions.log` |
| **DALL-E enriched prompt** | `prompts/image.py` extracts vessel/region/garnish/texture from recipe data | Plain dish-name prompts produce generic stock images; recipe data makes them dish-specific |
| **`load_config()` lives in `tools/config.py`** | Import from here only | `data/` has no `__init__.py` — importing from `data.config` causes a 500 |
| **Upload file validation** | `_validate_audio_upload()` in `serve.py`: extension allowlist + 25 MB cap + magic-byte check | Prevents malicious file uploads (renamed executables, oversized payloads) before transcription sees the file |
| **Content moderation** | `_moderate_transcript()` calls OpenAI Moderation API (free) after Call A, before Call B | Blocks hate/harassment/violence/sexual/self-harm content; non-fatal on API error; nothing stored if flagged |

---

## Documentation Standards

All Python files must include module-level docstrings with the following structure:

```
"""
Purpose: [One sentence describing the file's role in the system]

What: [What the file contains/implements]

How: [How it achieves its purpose, key mechanisms]

Why: [Why this design/component exists, design rationale]
"""
```

Classes and key functions should have similar docstrings. This ensures maintainability and helps new contributors understand the codebase quickly.

---

## Running locally

```bash
# Backend (Python 3.11)
python -m venv .venv && .venv/bin/pip install -r requirements.txt
python -m pytest tests -q            # offline: conftest forces fake keys + blocks the network
pytest tests/evals -m evals          # live OpenAI calls, costs money — run deliberately
python -m scripts.serve              # http://localhost:8080 — reads the REAL .env (live Supabase/OpenAI)

# Frontend (Node 22+ for `npm test`; Next 16)
cd frontend && npm ci
npm test                             # node --test; reads backend files, so run inside the repo
npm run build                        # static export → frontend/out, which serve.py serves
npm run lint
```

`ffmpeg` must be on PATH for video uploads. There is no local Supabase: the schema can't be built
from `data/migrations/` (see Known gaps), so anything beyond tests runs against the real project.

## Current State (last updated 2026-12-08)

- **Tests:** 592 backend passing (`python -m pytest tests -q`), 4 evals excluded by default;
  109 frontend passing (`cd frontend && npm test`)
- **Bugs and debt:** Jira project EOH. `docs/BUGS.md` is history only; D-011, D-013, D-014, D-015,
  D-017, D-019, D-020, D-021 were still open there on 2026-12-08 and have not been moved to Jira yet
- **Completed phases:** 0, 1, 1.5, 1.6, 1.7 (Next.js frontend in `frontend/`), 1.8, 1.9 (family sharing)
- **In progress:** Phase 2 (Android release), Phase 4 (memories expansion) — see `docs/ROADMAP.md`

### Known gaps

| Gap | Detail | File |
|---|---|---|
| **Schema not in the repo** | `data/migrations/` has only 001 and 003–006; nothing creates `memories`, `people`, `profiles`, `family_groups`, `family_group_members`, `reactions`. Can't rebuild the DB or run a local Supabase | `data/migrations/` |
| **Frontend lint** | `npm run lint` fails (≈60 errors, mostly `react/no-unescaped-entities` and `react-hooks/set-state-in-effect`). CI (`.github/workflows/ci.yml`) runs it but doesn't block on it yet — remove `continue-on-error` once it's clean | `frontend/` |
| **Node version on Railway** | `nixpacks.toml` installs Node 20; frontend `npm test` needs Node 22+ (build is fine) | `nixpacks.toml` |

---

## Secrets

| Secret | Description |
|---|---|
| `OPENAI_API_KEY` | GPT-4o (translate + structure) + DALL-E |
| `GEMINI_API_KEY` | Gemini 2.5 Flash — audio transcription (replaces gpt-4o-transcribe) |
| `SUPABASE_URL` | Supabase project URL |
| `SUPABASE_SERVICE_KEY` | Supabase service role key (server-side only) |
| `SUPABASE_ANON_KEY` | Supabase anon key (used in auth fallback header) |
| `SUPABASE_JWT_SECRET` | JWT signing secret for local token verification (eliminates network round-trip) |
| `ALLOWED_ORIGINS` | Comma-separated list of allowed CORS origins |
| `ENV` | Set to `production` on Railway — controls fail-closed auth behaviour |
| `MAX_CAPTURE_PER_DAY` | Daily capture limit per user (default: 10) |
| `MAX_TRANSLATE_PER_DAY` | Daily translate limit per user (default: 50) |
| `MAX_IMAGE_PER_DAY` | Daily image generation limit per user (default: 20) |
| `ADMIN_SECRET` | Bearer secret for `POST /admin/clear-translation-cache` — operator use only |
| `RESEND_API_KEY` | Resend API key — lets the backend email the operator when something fails that the user cannot fix (e.g. an account deletion that did not finish). Optional: without it alerts are only written to the Railway log (`event=ALERT`) |
| `ALERT_EMAIL_TO` | Operator address(es) for those alerts, comma-separated. Needed together with `RESEND_API_KEY` |
| `ALERT_EMAIL_FROM` | Optional sender, e.g. `Echoes of Home <alerts@yourdomain.com>`. Defaults to Resend's `onboarding@resend.dev`, which can only email the Resend account owner until a domain is verified |
| `CAPTURE_JOBS_ALLOWLIST` | Optional. Comma-separated emails or user ids who get background capture (upload once, review later). Unset = nobody |
| `CAPTURE_JOBS_ENABLED` | Optional. `true` turns background capture on for everyone. Unset = off. See `docs/plans/2026-10-26-capture-jobs-design.md` |
| `CAPTURE_JOBS_MAX_CONCURRENT` | Optional. How many captures the server processes at once (default 3) |
| `VIDEO_MAX_MB` | Optional. Largest video accepted by `POST /capture/jobs/video`, in MB (default 200). Only the sound is kept |
| `VIDEO_MAX_CONCURRENT` | Optional. How many videos are converted to audio at once (default 1) |
