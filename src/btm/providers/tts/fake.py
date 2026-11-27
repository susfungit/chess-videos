"""Fake TTS: silence with a deterministic, word-count-based duration."""
from __future__ import annotations

import wave
from pathlib import Path

from btm.config import TTSConfig
from btm.providers.tts.base import SAMPLE_RATE


class FakeTTSProvider:
    def __init__(self, cfg: TTSConfig):
        self.cfg = cfg

    def synthesize(self, text: str, out_path: Path) -> None:
        words = max(1, len(text.split()))
        n_samples = int((0.42 * words + 0.25) * SAMPLE_RATE)
        with wave.open(str(out_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(b"\x00\x00" * n_samples)
