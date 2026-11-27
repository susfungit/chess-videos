"""edge-tts adapter: free Microsoft neural voices, normalized to 48 kHz WAV."""
from __future__ import annotations

import asyncio
import subprocess
import tempfile
import time
from pathlib import Path

import edge_tts

from btm.config import TTSConfig
from btm.providers.tts.base import SAMPLE_RATE, TTSError


class EdgeTTSProvider:
    def __init__(self, cfg: TTSConfig):
        self.cfg = cfg

    def synthesize(self, text: str, out_path: Path) -> None:
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            mp3_path = Path(f.name)
        try:
            async def _run() -> None:
                communicate = edge_tts.Communicate(text, self.cfg.voice, rate=self.cfg.rate)
                # Hard per-clip timeout: a throttled/hung websocket must fail
                # fast so the retry (with backoff) gets a fresh connection.
                await asyncio.wait_for(communicate.save(str(mp3_path)), timeout=45)

            for attempt in range(4):
                try:
                    asyncio.run(_run())
                    break
                except Exception as exc:  # throttling and hiccups are common; bounded retry
                    if attempt == 3:
                        raise TTSError(f"edge-tts failed after retries: {exc}") from exc
                    time.sleep(3 * (attempt + 1))
            if mp3_path.stat().st_size == 0:
                raise TTSError(f"edge-tts produced empty audio for: {text[:60]!r}")
            result = subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3_path),
                 "-ar", str(SAMPLE_RATE), "-ac", "1", "-sample_fmt", "s16", str(out_path)],
                capture_output=True, text=True,
            )
            if result.returncode != 0:
                raise TTSError(f"ffmpeg resample failed: {result.stderr.strip()}")
        finally:
            mp3_path.unlink(missing_ok=True)
