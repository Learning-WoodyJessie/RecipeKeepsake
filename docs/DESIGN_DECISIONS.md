# Design Decisions

A narrative writeup of the key architectural, AI, and design choices behind Echoes of Home, and the reasoning behind each.

---

## 1. Architecture: deterministic pipeline over agentic

**Decision:** A two step (sometimes three step) LLM pipeline: transcription (Gemini 2.5 Flash, with OpenAI whisper-1 as the fallback; originally OpenAI transcription), then Translate (Call A), then Structure (Call B), then optional DALL-E image generation. Orchestrated by plain Python, not autonomous agents.

**Why:** The product's core promise is fidelity to a narrator's voice, not cleverness. Deterministic, single purpose calls (`temperature=0`) are debuggable and auditable. Agentic autonomy would introduce exactly the failure mode the app exists to prevent: content nobody actually said.

This was the simplest architecture that satisfies the requirement, chosen deliberately over a more complex multi-agent design.

---

## 2. The two-step translate/structure split

**Decision:** Translation and structuring are separate LLM calls, never combined into one.

**Why:** A combined call normalizes vague language ("a little" becomes "1 tsp") because the model wants to be helpful and precise. Splitting the concerns, one model whose only job is faithful translation, another whose only job is schema filling, preserves the narrator's imprecision as data instead of noise.

This is the signature tradeoff of the project: roughly double the API calls, more latency and cost, traded for correctness on the one thing that mattered most.

---

## 3. Treating hallucination as a first-class bug, not a tuning nuisance

**Decision:** When Whisper or the structuring LLM fabricated content (mid-sentence cutoffs, vague quantities normalized into precise ones), the fix was root-causing rather than tuning around the symptom. In both cases (D-002, D-015), the prompt itself was instructing the model to do the wrong thing: "infer dish_name," "translate the vague amount into quantity." Removing the instruction fixed the model's behavior instead of papering over it.

**Why this matters:** it shows the debugging discipline of tracing an eval failure back to the literal rule causing it, and fixing the rule rather than reaching for a bigger model or more examples to mask the symptom.

---

## 4. Evals as a tiered quality gate

**Decision:** Tier 1 (mocked unit tests, run on every commit), Tier 1.5 (real model eval, gated behind `@pytest.mark.evals`, run pre-release), Tier 2 (golden audio fixtures, planned), Tier 3 (LLM-as-judge, planned, offline only, not a live gate).

**Why:** Cheap tests catch API shape regressions on every commit. Expensive real-model tests run only when actually validating model behavior, such as before a model swap (the `gpt-4o-mini` attempt). Judge-model evaluation belongs offline because gating every live save on a second LLM call would double cost and latency for no benefit when a human reviewer already exists in the product flow.

---

## 5. Security and scale as deliberate phases, not afterthoughts

**Decision:** Every endpoint is auth gated from day one (Supabase JWT), with a few deliberate public exceptions added later (see the quick reference below, and the 2026-09-22 per-memory sharing decision). Row level security policies act as a database level backstop behind application level ownership checks. Auth fails closed in production. Rate limiting runs through a Postgres function rather than an in-memory counter, because Railway runs multiple instances.

**Why:** Family voice recordings are sensitive, personal data. "Private family archive" was treated as a hard security requirement from the start, not a feature to bolt on later.

---

## 6. Design system: identity-driven, not template-driven

**Decision:** Moved the color palette away from generic "ethnic food app" terracotta-orange. Iterated through a dusk indigo (too cold), then an oxblood maroon (too dull), before landing on a kumkum red plus turmeric gold palette, chosen because that color is actually worn in the family photos, not because it is a default warm palette.

**Why:** Differentiation should come from the product's actual emotional core (preserving a grandmother's voice, her bindi, her photos), not from generic category conventions. This is also a useful example of design iteration: two earlier attempts were discarded because they did not feel right, rather than settling for "good enough."

---

## Locked decisions — quick reference

Read `.agent/decisions.log` for full reasoning before reconsidering any of them.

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

## Why this project exists — learning goals

Key concepts this project was built to learn:

| Layer | Concept being learned |
|---|---|
| `tools/transcribe.py` | Multimodal input + language handling — Telugu audio, code-switching, dialects |
| `prompts/translate_audio.py` | Two-step LLM pipelines — translate then structure (not combined) |
| `prompts/structure.py` | Preserving imprecision — vague details are data, not noise |
| `pipeline/` + Supabase | Semantic memory — memory as structured artifact with raw audio |
| `frontend/` | Search + playback — making captured knowledge navigable |

---

## Elevator summary

A deterministic, two step generative AI pipeline was chosen over an agentic system because the product's value is fidelity to a real narrator's voice. Every decision, from the translate/structure split, to the prompt fixes, to the color palette, optimized for authenticity over cleverness.
