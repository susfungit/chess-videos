"""TTS provider protocol. Providers write 48 kHz mono 16-bit PCM WAV files."""
from __future__ import annotations

import hashlib
import wave
from pathlib import Path
from typing import Protocol

from btm.config import TTSConfig

SAMPLE_RATE = 48000


class TTSError(RuntimeError):
    pass


class TTSProvider(Protocol):
    cfg: TTSConfig

    def synthesize(self, text: str, out_path: Path) -> None:
        """Write speech for `text` to out_path as 48 kHz mono s16 WAV."""
        ...


def wav_samples(path: Path) -> int:
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1:
            raise TTSError(f"{path}: expected {SAMPLE_RATE} Hz mono, "
                           f"got {w.getframerate()} Hz {w.getnchannels()}ch")
        return w.getnframes()


def cache_key(provider: str, voice: str, rate: str, text: str) -> str:
    blob = f"{provider}|{voice}|{rate}|{text}"
    return hashlib.sha256(blob.encode()).hexdigest()


def synthesize_cached(provider: TTSProvider, text: str, cache_dir: Path) -> tuple[Path, int]:
    """Content-addressed synthesis: identical text+voice is synthesized once."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = cache_key(type(provider).__name__, provider.cfg.voice, provider.cfg.rate, text)
    path = cache_dir / f"{key}.wav"
    if not path.exists():
        tmp = path.with_suffix(".tmp.wav")
        provider.synthesize(text, tmp)
        tmp.replace(path)
    return path, wav_samples(path)


def get_tts_provider(cfg: TTSConfig) -> TTSProvider:
    if cfg.provider == "edge":
        from btm.providers.tts.edge import EdgeTTSProvider

        return EdgeTTSProvider(cfg)
    if cfg.provider == "fake":
        from btm.providers.tts.fake import FakeTTSProvider

        return FakeTTSProvider(cfg)
    raise ValueError(f"unknown TTS provider: {cfg.provider}")
