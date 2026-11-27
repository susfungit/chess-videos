"""Audio mastering: place narration clips on the sample grid, add quiet move
ticks, and normalize loudness to -16 LUFS / -1 dBTP with FFmpeg loudnorm."""
from __future__ import annotations

import json
import subprocess
import wave
from pathlib import Path

import numpy as np

from btm.models.media_docs import TimelineDoc

SAMPLE_RATE = 48000
TICK_DB = -26.0


def _read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return data


def _tick(sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """A short synthetic wooden 'tap' - no licensed asset needed."""
    n = int(0.045 * sample_rate)
    t = np.arange(n) / sample_rate
    rng = np.random.default_rng(7)
    noise = rng.standard_normal(n)
    tone = np.sin(2 * np.pi * 1900 * t) * 0.6 + np.sin(2 * np.pi * 950 * t) * 0.4
    env = np.exp(-t * 90)
    sig = (0.5 * noise + 1.2 * tone) * env
    sig /= np.max(np.abs(sig)) or 1.0
    return (sig * (10 ** (TICK_DB / 20)) * 32767).astype(np.int32)


def _chime(sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """A soft two-note synthetic chime (original asset, -28 dBFS)."""
    n = int(0.5 * sample_rate)
    t = np.arange(n) / sample_rate
    sig = (np.sin(2 * np.pi * 660 * t) * np.exp(-t * 7)
           + 0.6 * np.sin(2 * np.pi * 880 * t) * np.exp(-np.maximum(t - 0.12, 0) * 7)
           * (t > 0.12))
    sig /= np.max(np.abs(sig)) or 1.0
    return (sig * (10 ** (-28.0 / 20)) * 32767).astype(np.int32)


def build_mix(timeline: TimelineDoc, run_dir: Path, out_path: Path) -> Path:
    spf = SAMPLE_RATE // timeline.fps
    master = np.zeros(timeline.total_samples, dtype=np.int32)

    for clip in timeline.clips:
        data = _read_wav(run_dir / clip.path)
        n = min(len(data), timeline.total_samples - clip.start_sample)
        master[clip.start_sample:clip.start_sample + n] += data[:n].astype(np.int32)

    tick = _tick()
    chime = _chime()
    for ev in timeline.events:
        if ev.type == "play_move":
            sound = tick
        elif ev.type in ("reveal_answer", "split_start"):
            sound = chime  # subtle emphasis for reveals and signature transitions
        else:
            continue
        start = ev.frame * spf
        n = min(len(sound), timeline.total_samples - start)
        if n > 0:
            master[start:start + n] += sound[:n]

    clipped = np.clip(master, -32768, 32767).astype(np.int16)
    raw = out_path.with_suffix(".raw.wav")
    with wave.open(str(raw), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(clipped.tobytes())

    _loudnorm(raw, out_path)
    raw.unlink(missing_ok=True)
    return out_path


def _loudnorm(src: Path, dst: Path) -> None:
    """Two-pass loudnorm to -16 LUFS integrated, -1.0 dBTP."""
    # TP target -1.5 leaves headroom so the DELIVERED true peak stays <= -1.0
    # after AAC encoding (codecs can add up to ~0.5 dB of overshoot).
    measure = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(src), "-af",
         "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    stats = None
    tail = measure.stderr[measure.stderr.rfind("{"):measure.stderr.rfind("}") + 1]
    try:
        stats = json.loads(tail)
    except json.JSONDecodeError:
        pass
    if stats:
        af = ("loudnorm=I=-16:TP=-1.5:LRA=11:linear=true"
              f":measured_I={stats['input_i']}:measured_TP={stats['input_tp']}"
              f":measured_LRA={stats['input_lra']}:measured_thresh={stats['input_thresh']}")
    else:
        af = "loudnorm=I=-16:TP=-1.5:LRA=11"
    result = subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
         "-af", af, "-ar", str(SAMPLE_RATE), "-sample_fmt", "s16", str(dst)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"loudnorm failed: {result.stderr.strip()}")


def measure_loudness(path: Path) -> dict:
    res = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(path), "-af",
         "loudnorm=I=-16:TP=-1.0:print_format=json", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    tail = res.stderr[res.stderr.rfind("{"):res.stderr.rfind("}") + 1]
    try:
        return json.loads(tail)
    except json.JSONDecodeError:
        return {}
