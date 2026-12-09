import os
import pytest
from unittest.mock import patch, MagicMock, mock_open
from tools.transcribe import (
    transcribe_audio,
    _strip_hallucination_loops,
    _collapse_ngram_runs,
    _MAX_CONSECUTIVE_REPEATS,
    _WHISPER_NO_SPEECH_THRESHOLD,
)


def _make_gemini_mock(transcript_text: str):
    """Build a minimal Gemini client mock returning the given transcript."""
    mock_response = MagicMock()
    mock_response.text = transcript_text

    # File returned by upload() and get() — state.name must be "ACTIVE"
    # so the polling loop exits on the first iteration.
    active_file = MagicMock()
    active_file.state.name = "ACTIVE"

    mock_client = MagicMock()
    mock_client.files.upload.return_value = active_file
    mock_client.files.get.return_value = active_file
    mock_client.models.generate_content.return_value = mock_response
    return mock_client


def _make_whisper_mock(text: str, no_speech_probs: list[float]):
    """Build a minimal OpenAI client mock returning a verbose_json transcription."""
    segments = [MagicMock(no_speech_prob=p) for p in no_speech_probs]
    response = MagicMock()
    response.text = text
    response.segments = segments
    client = MagicMock()
    client.audio.transcriptions.create.return_value = response
    return client


def _transcribe_with_whisper_only(whisper_client):
    """transcribe_audio() with both Gemini models failing, so only Whisper answers."""
    failing_gemini = MagicMock()
    failing_gemini.files.upload.side_effect = RuntimeError("gemini unavailable")
    with patch("tools.transcribe.genai.Client", return_value=failing_gemini), \
         patch("tools.transcribe.OpenAI", return_value=whisper_client), \
         patch("builtins.open", mock_open(read_data=b"audio")):
        return transcribe_audio("test.m4a")


class TestTranscribeAudio:
    @pytest.fixture(autouse=True)
    def _set_gemini_key(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    def test_returns_transcript_text(self):
        """transcribe_audio() returns the text from Gemini's response."""
        mock_client = _make_gemini_mock("ఇది ఒక రెసిపీ")
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            result = transcribe_audio("test.m4a")
        assert result == "ఇది ఒక రెసిపీ"

    def test_uploads_audio_via_files_api(self):
        """transcribe_audio() uploads the audio path via the Gemini Files API."""
        mock_client = _make_gemini_mock("some text")
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            transcribe_audio("test.m4a")
        mock_client.files.upload.assert_called_once()
        assert "test.m4a" in str(mock_client.files.upload.call_args)

    def test_uses_gemini_flash_model(self):
        """transcribe_audio() targets gemini-2.5-flash."""
        mock_client = _make_gemini_mock("some text")
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            transcribe_audio("test.m4a")
        call_kwargs = mock_client.models.generate_content.call_args[1]
        assert call_kwargs["model"] == "gemini-2.5-flash"

    def test_prompt_contains_dialect_context(self):
        """Prompt tells Gemini to handle Telangana/Andhra/Rayalaseema/Hyderabadi dialects."""
        mock_client = _make_gemini_mock("some text")
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            transcribe_audio("test.m4a")
        contents = mock_client.models.generate_content.call_args[1]["contents"]
        prompt_text = contents[0]
        assert "telangana" in prompt_text.lower()
        assert "andhra" in prompt_text.lower()

    def test_prompt_contains_glossary_terms(self):
        """Prompt includes Telugu cooking vocabulary from the glossary."""
        mock_client = _make_gemini_mock("some text")
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            transcribe_audio("test.m4a")
        contents = mock_client.models.generate_content.call_args[1]["contents"]
        assert "konchem" in contents[0].lower()

    def test_prompt_requests_telugu_script_output(self):
        """Prompt explicitly requests Telugu script, not romanized output."""
        mock_client = _make_gemini_mock("some text")
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            transcribe_audio("test.m4a")
        contents = mock_client.models.generate_content.call_args[1]["contents"]
        assert "telugu script" in contents[0].lower()


    def test_polls_until_file_active(self):
        """transcribe_audio() calls files.get() until state is ACTIVE before generating."""
        processing_file = MagicMock()
        processing_file.state.name = "PROCESSING"
        active_file = MagicMock()
        active_file.state.name = "ACTIVE"

        mock_response = MagicMock()
        mock_response.text = "ready"
        mock_client = MagicMock()
        mock_client.files.upload.return_value = processing_file
        # First get() still PROCESSING, second is ACTIVE
        mock_client.files.get.side_effect = [processing_file, active_file]
        mock_client.models.generate_content.return_value = mock_response

        with patch("tools.transcribe.genai.Client", return_value=mock_client), \
             patch("tools.transcribe.time.sleep"):
            result = transcribe_audio("test.m4a")

        assert mock_client.files.get.call_count == 2
        assert result == "ready"

    def test_falls_back_to_whisper_if_gemini_file_fails(self, monkeypatch):
        """When both Gemini models fail file processing, falls back to OpenAI Whisper."""
        monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")

        failed_file = MagicMock()
        failed_file.state.name = "FAILED"
        mock_gemini_client = MagicMock()
        mock_gemini_client.files.upload.return_value = failed_file
        mock_gemini_client.files.get.return_value = failed_file

        mock_whisper_resp = MagicMock()
        mock_whisper_resp.text = "whisper fallback transcript"
        mock_openai_client = MagicMock()
        mock_openai_client.audio.transcriptions.create.return_value = mock_whisper_resp

        with patch("tools.transcribe.genai.Client", return_value=mock_gemini_client), \
             patch("tools.transcribe.time.sleep"), \
             patch("tools.transcribe.OpenAI", return_value=mock_openai_client), \
             patch("builtins.open", mock_open(read_data=b"audio")):
            result = transcribe_audio("test.m4a")

        assert result == "whisper fallback transcript"
        mock_openai_client.audio.transcriptions.create.assert_called_once()


class TestStripHallucinationLoops:
    def test_collapses_repeated_word_runs(self):
        """Word-level repetition (e.g. Telugu word repeated without punctuation) is collapsed."""
        text = "నూవులు మోటియింది మోటియింది మోటియింది మోటియింది"
        result = _strip_hallucination_loops(text)
        assert result.count("మోటియింది") <= 2

    def test_collapses_repeated_sentence_runs(self):
        """Sentence-level repetition (English hallucination loop) is collapsed."""
        text = "Add sugar. " * 50
        result = _strip_hallucination_loops(text.strip())
        assert result.count("Add sugar.") <= 2

    def test_preserves_real_content_before_loop(self):
        """Content before the hallucination loop is kept intact."""
        text = "Soak tamarind. Add onions. Add cumin seeds. Add sugar. Add sugar. Add sugar. Add sugar."
        result = _strip_hallucination_loops(text)
        assert "Soak tamarind." in result
        assert "Add onions." in result
        assert "Add cumin seeds." in result

    def test_normal_text_passes_through(self):
        """Text with no repetition is returned unchanged."""
        text = "Soak tamarind well. Add oil and onions. Grind sesame seeds with salt."
        assert _strip_hallucination_loops(text) == text

    def test_legitimate_double_mention_kept(self):
        """Two mentions of the same sentence are allowed when non-consecutive."""
        text = "Add oil. Mix well. Add oil. Cook until done."
        result = _strip_hallucination_loops(text)
        assert result.count("Add oil.") == 2

    def test_collapses_bigram_loops(self):
        """Alternating two-word phrase loop (no punctuation) is collapsed to one copy."""
        real_content = "పిండీ నీలు వేయాలి ఉప్పు"
        hallucination = " పిండీ కలపాలు" * 100
        text = real_content + hallucination
        result = _strip_hallucination_loops(text)
        assert result.count("పిండీ కలపాలు") <= _MAX_CONSECUTIVE_REPEATS
        assert "ఉప్పు" in result

    def test_collapse_ngram_runs_single_word(self):
        """_collapse_ngram_runs with n=1 collapses identical consecutive words."""
        words = ["A", "B", "B", "B", "C"]
        assert _collapse_ngram_runs(words, 1) == ["A", "B", "C"]

    def test_collapse_ngram_runs_bigram(self):
        """_collapse_ngram_runs with n=2 collapses consecutive identical bigrams."""
        words = ["X", "Y", "X", "Y", "X", "Y", "Z"]
        result = _collapse_ngram_runs(words, 2)
        assert result.count("X") == 1
        assert result.count("Y") == 1
        assert "Z" in result


class TestNoSpeechGuard:
    """Audio with no intelligible speech yields an empty transcript, never invented words."""

    @pytest.fixture(autouse=True)
    def _set_api_keys(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")

    def test_gemini_no_speech_marker_returns_empty_transcript(self):
        """Gemini's NO_SPEECH marker becomes an empty transcript instead of stored text."""
        mock_client = _make_gemini_mock("NO_SPEECH")
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            result = transcribe_audio("test.m4a")
        assert result == ""

    def test_no_speech_marker_is_terminal(self):
        """The first model's no-speech verdict ends the chain: no second Gemini call, no Whisper call."""
        mock_client = _make_gemini_mock("NO_SPEECH")
        with patch("tools.transcribe.genai.Client", return_value=mock_client), \
             patch("tools.transcribe.OpenAI") as mock_openai:
            result = transcribe_audio("test.m4a")
        assert result == ""
        mock_client.models.generate_content.assert_called_once()
        mock_openai.assert_not_called()

    def test_gemini_empty_response_still_falls_back(self):
        """An empty Gemini response is still a failure — the fallback chain runs."""
        empty_client = _make_gemini_mock("")
        whisper_client = _make_whisper_mock("whisper text", [0.0])
        with patch("tools.transcribe.genai.Client", return_value=empty_client), \
             patch("builtins.open", mock_open(read_data=b"audio")), \
             patch("tools.transcribe.OpenAI", return_value=whisper_client):
            result = transcribe_audio("test.m4a")
        assert result == "whisper text"

    def test_whisper_no_speech_prob_just_below_threshold_keeps_transcript(self):
        """no_speech_prob just under the threshold keeps the transcript."""
        client = _make_whisper_mock("ఉప్పు వేయాలి", [_WHISPER_NO_SPEECH_THRESHOLD - 0.01])
        assert _transcribe_with_whisper_only(client) == "ఉప్పు వేయాలి"

    def test_whisper_no_speech_prob_at_threshold_is_no_speech(self):
        """no_speech_prob exactly at the threshold counts as no speech."""
        client = _make_whisper_mock("ఉప్పు వేయాలి", [_WHISPER_NO_SPEECH_THRESHOLD])
        assert _transcribe_with_whisper_only(client) == ""

    def test_whisper_no_speech_prob_above_threshold_is_no_speech(self):
        """no_speech_prob above the threshold counts as no speech."""
        client = _make_whisper_mock("ఉప్పు వేయాలి", [_WHISPER_NO_SPEECH_THRESHOLD + 0.01])
        assert _transcribe_with_whisper_only(client) == ""

    def test_whisper_transcript_kept_when_any_segment_has_speech(self):
        """One speaking segment keeps the whole transcript — quiet speech and singing stay."""
        client = _make_whisper_mock("వంట పాట", [_WHISPER_NO_SPEECH_THRESHOLD + 0.05, 0.02])
        assert _transcribe_with_whisper_only(client) == "వంట పాట"

    def test_whisper_without_segments_keeps_transcript(self):
        """A verbose response with no segments falls back to the plain text."""
        client = _make_whisper_mock("some words", [])
        assert _transcribe_with_whisper_only(client) == "some words"

    def test_spoken_words_no_speech_are_kept(self):
        """Spoken words 'no speech' are a transcript — the marker match is case-sensitive."""
        mock_client = _make_gemini_mock("no speech")
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            result = transcribe_audio("test.m4a")
        assert result == "no speech"

    def test_quoted_spoken_words_no_speech_are_kept(self):
        """Even in quotes, spoken words 'no speech' are a transcript, not the marker."""
        mock_client = _make_gemini_mock('"no speech"')
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            result = transcribe_audio("test.m4a")
        assert result == '"no speech"'

    @pytest.mark.parametrize("decorated", [
        "NO_SPEECH.",
        '"NO_SPEECH"',
        "'NO_SPEECH'",
        "`NO_SPEECH`",
        "**NO_SPEECH**",
        '"NO_SPEECH."',
        "(NO_SPEECH)",
        "[NO_SPEECH]",
        "NO_SPEECH…",
        "```\nNO_SPEECH\n```",
    ])
    def test_decorated_no_speech_marker_is_no_speech(self, decorated):
        """The marker wrapped in punctuation, quotes or backticks is still a no-speech verdict."""
        mock_client = _make_gemini_mock(decorated)
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            result = transcribe_audio("test.m4a")
        assert result == ""

    def test_real_speech_transcript_unchanged(self):
        """Real Telugu speech with code-switched English words passes through untouched."""
        text = "కొంచెం ఉప్పు వేయాలి then add jaggery"
        mock_client = _make_gemini_mock(text)
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            result = transcribe_audio("test.m4a")
        assert result == text

    @pytest.mark.parametrize("language", ["te", "en", "auto"])
    def test_prompt_asks_for_no_speech_marker(self, language):
        """Every transcription prompt asks for the NO_SPEECH marker on non-speech audio."""
        mock_client = _make_gemini_mock("irrelevant")
        with patch("tools.transcribe.genai.Client", return_value=mock_client):
            transcribe_audio("test.m4a", language=language)
        contents = mock_client.models.generate_content.call_args[1]["contents"]
        assert "NO_SPEECH" in contents[0]
        assert "singing" in contents[0].lower()
