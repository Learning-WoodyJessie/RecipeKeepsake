"""
Stage 2: TranscriptResult → RecipeData.

Calls LLM Call B to extract structured recipe fields from the English translation.
An empty raw transcript (no speech detected) skips Call B entirely — structuring
nothing would only fabricate recipe content.
image_url is left empty here — the HTTP layer populates it after this stage.
"""
from __future__ import annotations
import logging
import time

_logger = logging.getLogger(__name__)

from tools.config import load_config
from prompts.structure import structure_recipe
from prompts.llm import LLMProvider, OpenAIProvider
from pipeline.models import TranscriptResult, RecipeData

VALID_CATEGORIES = {"Breakfast", "Lunch", "Sweets", "Pickles", "Snacks", "Drinks", "Other"}


def run_transform(transcript: TranscriptResult, provider: LLMProvider | None = None) -> RecipeData:
    """
    Stage 2: extract structured recipe fields from the English transcript.

    Args:
        transcript: output of run_transcribe()
        provider:   LLM provider. Defaults to OpenAIProvider from config.

    Returns:
        RecipeData with all fields populated. image_url is "" — set by caller.
        An empty raw transcript (no speech) returns empty recipe fields without
        calling the structuring LLM.
    """
    if not transcript.raw.strip():
        # Structuring an empty transcript can only invent ingredients and
        # steps. Return the empty transcript unchanged.
        _logger.info("event=structure_skipped reason=no_speech")
        return RecipeData(
            title="",
            ingredients=[],
            steps=[],
            cook_notes="",
            review_flags=[],
            transcript_raw=transcript.raw,
            transcript_english=transcript.english,
        )

    if provider is None:
        config = load_config()
        model = config["llm"].get("structure_model", config["llm"]["model"])
        provider = OpenAIProvider(model=model)

    t0 = time.perf_counter()
    structured = structure_recipe(transcript.english, provider)
    _logger.info(f"event=structure_done duration={time.perf_counter()-t0:.2f}s")

    raw_category = structured.get("category", "Other")
    category = raw_category if raw_category in VALID_CATEGORIES else "Other"

    return RecipeData(
        title=structured.get("title", ""),
        ingredients=structured.get("ingredients", []),
        steps=structured.get("steps", []),
        cook_notes=structured.get("cook_notes", ""),
        review_flags=structured.get("review_flags", []),
        transcript_raw=transcript.raw,
        transcript_english=transcript.english,
        category=category,
    )
