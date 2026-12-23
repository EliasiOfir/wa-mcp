"""Local speech to text with faster-whisper. Audio never leaves the Mac.

The model is downloaded only by `wa-mcp model`, never while serving.
"""

from __future__ import annotations

import threading
from pathlib import Path

from .util import cli

_models: dict = {}
_lock = threading.Lock()  # one transcription at a time: each one already uses all cores


class TranscribeError(Exception):
    pass


def _library():
    try:
        import faster_whisper
    except ImportError:
        raise TranscribeError("transcription is not installed: run scripts/install.sh again without NO_TRANSCRIBE") from None
    return faster_whisper


def download(model: str) -> str:
    return _library().download_model(model)


def transcribe(path: Path, model: str, language: str | None = None) -> tuple[str, str]:
    """Return (text, language)."""
    library = _library()
    with _lock:
        if model not in _models:
            try:
                _models[model] = library.WhisperModel(model, device="cpu", compute_type="int8", local_files_only=True)
            except (FileNotFoundError, RuntimeError):  # RuntimeError: the download was interrupted
                raise TranscribeError(f"the speech model '{model}' is not fully downloaded on the Mac that runs wa-mcp. "
                                      f"Run this there once: {cli('model')}") from None
        try:
            segments, info = _models[model].transcribe(str(path), language=language, vad_filter=True)
            return " ".join(s.text.strip() for s in segments).strip(), info.language
        except (ValueError, OSError, RuntimeError, IndexError) as exc:  # unknown language, or a file with no usable audio
            raise TranscribeError(f"could not transcribe {path.name}: {exc}") from exc
