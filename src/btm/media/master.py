"""Encode the master MP4 (H.264/yuv420p + AAC), then probe and fully decode it."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from btm.config import VideoConfig
from btm.media.render import Renderer


class EncodeError(RuntimeError):
    pass


def encode_master(renderer: Renderer, audio_path: Path, video_cfg: VideoConfig,
                  out_path: Path, progress=None) -> None:
    """Two passes: (1) pipe frames into a video-only H.264 file, (2) mux with
    the mastered audio (video stream copied, audio encoded to AAC).

    FFmpeg 9.x stalls when it transcodes a piped rawvideo input alongside a
    file input, so the pipe pass must stay single-input.
    """
    video_only = out_path.with_suffix(".video.mp4")
    log_path = out_path.with_suffix(".encode.log")
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{video_cfg.width}x{video_cfg.height}", "-r", str(video_cfg.fps), "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", str(video_cfg.crf),
        "-pix_fmt", "yuv420p",
        str(video_only),
    ]
    total = renderer.tl.total_frames
    with open(log_path, "w") as log_file:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=log_file)
        assert proc.stdin is not None
        try:
            for n, frame in enumerate(renderer.frames()):
                proc.stdin.write(frame)
                if progress and n % 300 == 0:
                    progress(f"render: frame {n}/{total}")
            proc.stdin.close()
        except BrokenPipeError as exc:
            proc.wait()
            raise EncodeError(f"ffmpeg died: {log_path.read_text()[-500:]}") from exc
        proc.wait()
    if proc.returncode != 0:
        raise EncodeError(f"ffmpeg video pass failed: {log_path.read_text()[-500:]}")

    # NOTE: no explicit -b:a - FFmpeg 9.1 (Homebrew) hangs forever when the
    # AAC encoder gets "-b:a 192k" with these inputs; the default rate is fine.
    mux = subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-i", str(video_only), "-i", str(audio_path),
         "-c:v", "copy", "-c:a", "aac", "-ar", "48000",
         "-movflags", "+faststart", str(out_path)],
        capture_output=True, text=True,
    )
    if mux.returncode != 0:
        raise EncodeError(f"ffmpeg mux pass failed: {mux.stderr[-500:]}")
    video_only.unlink(missing_ok=True)
    log_path.unlink(missing_ok=True)


def probe(path: Path) -> dict:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        raise EncodeError(f"ffprobe failed: {res.stderr.strip()}")
    return json.loads(res.stdout)


def full_decode_check(path: Path) -> str | None:
    """Decode the whole file; return None on success, else the error text."""
    res = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"],
        capture_output=True, text=True,
    )
    err = res.stderr.strip()
    if res.returncode != 0 or err:
        return err or f"decode exit {res.returncode}"
    return None
