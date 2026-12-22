"""Local speech to text with faster-whisper. Audio never leaves the Mac.

The model is downloaded from Hugging Face once, on first use.
"""

from __future__ import annotations

from pathlib import Path

_models: dict = {}


class TranscribeError(Exception):
    pass


def transcribe(path: Path, model: str, language: str | None = None) -> tuple[str, str]:
    """Return (text, language)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise TranscribeError("transcription is not installed: pip install -e '.[transcribe]' in the wa-mcp folder") from None
    if model not in _models:
        _models[model] = WhisperModel(model, device="cpu", compute_type="int8")
    segments, info = _models[model].transcribe(str(path), language=language, vad_filter=True)
    return " ".join(s.text.strip() for s in segments).strip(), info.language
