"""SRT subtitles and YouTube chapter timestamps from the compiled timeline."""
from __future__ import annotations

from pathlib import Path

from btm.models.media_docs import TimelineDoc


def _ts(frame: int, fps: int) -> str:
    ms = int(round(frame * 1000 / fps))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(timeline: TimelineDoc, out_path: Path) -> None:
    lines: list[str] = []
    n = 0
    for cap in timeline.captions:
        text = cap.text.strip()
        if not text:
            continue
        n += 1
        lines.append(str(n))
        lines.append(f"{_ts(cap.start_frame, timeline.fps)} --> {_ts(cap.end_frame, timeline.fps)}")
        lines.extend(_split_lines(text))
        lines.append("")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def _split_lines(text: str, max_chars: int = 42) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    words = text.split()
    lines, cur = [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if len(trial) <= max_chars or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > 2:  # SRT cue readability: at most two lines
        merged = " ".join(lines[1:])
        lines = [lines[0], merged[: max_chars * 2]]
    return lines


def write_chapters(timeline: TimelineDoc, out_path: Path) -> None:
    rows = []
    for ch in timeline.chapters:
        seconds = int(ch.frame / timeline.fps)
        m, s = divmod(seconds, 60)
        rows.append(f"{m}:{s:02d} {ch.title}")
    out_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
