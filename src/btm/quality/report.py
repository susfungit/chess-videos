"""Final production quality report: automated checks with pass/warn/fail."""
from __future__ import annotations

from pathlib import Path

from btm.config import ProductionConfig
from btm.media.master import full_decode_check, probe
from btm.media.mix import measure_loudness
from btm.models import GameDoc
from btm.models.content_docs import CommentaryDoc
from btm.models.media_docs import ReportCheck, ReportDoc, StoryboardDoc, TimelineDoc


def build_report(
    run_dir: Path,
    game: GameDoc,
    commentary: CommentaryDoc,
    storyboard: StoryboardDoc,
    timeline: TimelineDoc,
    scene_end_fens: dict[str, str],
    config: ProductionConfig,
    costs: dict[str, float],
    timings: dict[str, float],
    outputs: dict[str, str],
) -> ReportDoc:
    checks: list[ReportCheck] = []
    video_path = run_dir / outputs.get("video", "output/final_video.mp4")

    def add(check_id: str, status: str, message: str) -> None:
        checks.append(ReportCheck(check_id=check_id, status=status, message=message))

    # --- decode & stream properties
    decode_err = full_decode_check(video_path)
    if decode_err:
        add("decode", "fail", f"decode errors: {decode_err[:300]}")
    else:
        add("decode", "pass", "full decode clean")
    try:
        meta = probe(video_path)
        streams = {s["codec_type"]: s for s in meta.get("streams", [])}
        v, a = streams.get("video", {}), streams.get("audio", {})
        fmt_ok = (v.get("codec_name") == "h264" and v.get("pix_fmt") == "yuv420p"
                  and int(v.get("width", 0)) == config.video.width
                  and a.get("codec_name") == "aac" and int(a.get("sample_rate", 0)) == 48000)
        add("streams", "pass" if fmt_ok else "fail",
            f"video {v.get('codec_name')}/{v.get('pix_fmt')} {v.get('width')}x{v.get('height')}, "
            f"audio {a.get('codec_name')}@{a.get('sample_rate')}")
        duration = float(meta.get("format", {}).get("duration", 0.0))
        expected = timeline.total_frames / timeline.fps
        drift = abs(duration - expected)
        add("duration_match", "pass" if drift < 0.5 else "fail",
            f"container {duration:.2f}s vs timeline {expected:.2f}s (drift {drift:.2f}s)")
        if config.target_minutes:
            lo, hi = config.target_minutes * 60 * 0.7, config.target_minutes * 60 * 1.3
            status = "pass" if lo <= duration <= hi else "warn"
            add("duration_target", status,
                f"{duration / 60:.1f} min vs target {config.target_minutes:.0f} min")
    except Exception as exc:  # probe failure is a hard failure
        add("streams", "fail", f"probe failed: {exc}")
        duration = 0.0

    # --- loudness of the delivered audio
    stats = measure_loudness(video_path)
    if stats:
        i = float(stats.get("input_i", 0))
        tp = float(stats.get("input_tp", 0))
        ok = -17.5 <= i <= -14.5 and tp <= -0.5
        add("loudness", "pass" if ok else "warn",
            f"integrated {i:.1f} LUFS, true peak {tp:.1f} dBTP (target -16 / <= -1)")
    else:
        add("loudness", "warn", "loudness measurement unavailable")

    # --- board truth at scene boundaries
    mismatches = []
    for scene in storyboard.scenes:
        rendered = scene_end_fens.get(scene.scene_id)
        if rendered is not None and rendered != scene.exit_fen:
            mismatches.append(scene.scene_id)
    add("scene_endpoints", "fail" if mismatches else "pass",
        f"{len(storyboard.scenes) - len(mismatches)}/{len(storyboard.scenes)} scene exits match replay"
        + (f"; mismatches: {mismatches}" if mismatches else ""))

    # --- coverage
    covered = {p for b in commentary.beats if b.kind in ("move", "challenge_reveal") for p in b.plies}
    pct = 100.0 * len(covered) / len(game.plies)
    add("coverage", "pass" if pct == 100.0 else "fail", f"{pct:.0f}% of moves explained")

    # --- subtitles
    srt = run_dir / outputs.get("subtitles", "output/subtitles.srt")
    add("subtitles", "pass" if srt.exists() and srt.stat().st_size > 0 else "fail",
        f"{srt.name} {'written' if srt.exists() else 'missing'}")

    ready = not any(c.status == "fail" for c in checks)
    return ReportDoc(
        game_id=game.game_id, checks=checks, coverage_percent=pct,
        scene_count=len(storyboard.scenes),
        variation_count=sum(1 for s in storyboard.scenes if s.type in ("variation", "parallel")),
        challenge_count=sum(1 for s in storyboard.scenes if s.type == "challenge"),
        total_words=commentary.total_words,
        duration_seconds=round(timeline.total_frames / timeline.fps, 2),
        costs_usd=costs, timings_seconds=timings, outputs=outputs, ready=ready,
    )
