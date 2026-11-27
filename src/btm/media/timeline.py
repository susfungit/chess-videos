"""Timeline compilation: place every clip and visual event on an absolute
sample/frame grid using the MEASURED audio durations.

All times start as sample offsets (48 kHz) and are quantized to frames exactly
once (1,600 samples per frame at 30 fps), so drift cannot accumulate.
"""
from __future__ import annotations

from btm.config import ProductionConfig
from btm.models import GameDoc
from btm.models.content_docs import CommentaryDoc
from btm.models.media_docs import (
    AudioDoc,
    Caption,
    ChapterMark,
    PlacedClip,
    SceneSpan,
    StoryboardDoc,
    TimedEvent,
    TimelineDoc,
)

SAMPLE_RATE = 48000


class TimelineError(ValueError):
    pass


def compile_timeline(
    storyboard: StoryboardDoc,
    audio: AudioDoc,
    commentary: CommentaryDoc,
    game: GameDoc,
    config: ProductionConfig,
) -> TimelineDoc:
    fps = config.video.fps
    spf, rem = divmod(SAMPLE_RATE, fps)
    if rem:
        raise TimelineError(f"sample rate {SAMPLE_RATE} not divisible by fps {fps}")

    beats = {b.beat_id: b for b in commentary.beats}
    clip_map = {(c.beat_id, c.clause_index): c for c in audio.clips}

    gap_beat = int(0.30 * SAMPLE_RATE)
    gap_speaker = int(0.45 * SAMPLE_RATE)
    gap_reveal = int(0.60 * SAMPLE_RATE)
    scene_tail = int(0.50 * SAMPLE_RATE)
    mate_tail = int(1.60 * SAMPLE_RATE)

    def frame(sample: int) -> int:
        return sample // spf

    cursor = 0
    placed: list[PlacedClip] = []
    events: list[TimedEvent] = []
    captions: list[Caption] = []
    chapters: list[ChapterMark] = [ChapterMark(frame=0, title="Introduction")]
    spans: list[SceneSpan] = []
    last_chapter: str | None = None

    for scene in storyboard.scenes:
        scene_start = cursor
        clause_times: dict[tuple[str, int], tuple[int, int]] = {}

        if scene.chapter_title and scene.chapter_title != last_chapter:
            chapters.append(ChapterMark(frame=frame(cursor), title=scene.chapter_title))
            last_chapter = scene.chapter_title

        holds_by_beat: dict[str, float] = {}
        for ev in scene.events:
            if ev.type == "hold" and ev.anchor is not None:
                holds_by_beat[ev.anchor.beat_id] = float(ev.params.get("seconds", 6.0))

        prev_speaker: str | None = None
        for bi, beat_id in enumerate(scene.beat_ids):
            beat = beats.get(beat_id)
            if beat is None:
                raise TimelineError(f"{scene.scene_id}: unknown beat {beat_id}")
            if bi > 0:
                cursor += gap_speaker if (prev_speaker is not None
                                          and beat.speaker != prev_speaker) else gap_beat
            prev_speaker = beat.speaker
            if beat.kind == "challenge_reveal":
                cursor += gap_reveal
            for idx in range(len(beat.clauses)):
                clip = clip_map.get((beat_id, idx))
                if clip is None:
                    clause_times[(beat_id, idx)] = (cursor, cursor)  # cue-only anchor
                    continue
                start = cursor
                cursor += clip.n_samples
                clause_times[(beat_id, idx)] = (start, cursor)
                placed.append(PlacedClip(clip_id=clip.clip_id, path=clip.path,
                                         start_sample=start, n_samples=clip.n_samples))
                cap_text = clip.text.strip()
                if beat.speaker not in ("", "narrator"):
                    cap_text = f"{beat.speaker.upper()}: {cap_text}"
                captions.append(Caption(start_frame=frame(start),
                                        end_frame=max(frame(cursor), frame(start) + fps // 2),
                                        text=cap_text))
            if beat_id in holds_by_beat:
                cursor += int(holds_by_beat[beat_id] * SAMPLE_RATE)

        # Resolve this scene's events to absolute frames.
        scene_has_mate = False
        for ev in scene.events:
            if ev.anchor is None:
                sample = scene_start
            else:
                key = (ev.anchor.beat_id, ev.anchor.clause_index)
                if ev.anchor.clause_index is None:
                    sample = scene_start
                elif key in clause_times:
                    sample = clause_times[key][1 if ev.anchor.position == "end" else 0]
                else:
                    raise TimelineError(
                        f"{scene.scene_id}/{ev.event_id}: anchor {key} not found in narration")
            events.append(TimedEvent(frame=frame(sample), type=ev.type, lane=ev.lane,
                                     scene_id=scene.scene_id, params=ev.params))
            if ev.type == "play_move" and str(ev.params.get("san", "")).endswith("#"):
                scene_has_mate = True

        cursor += mate_tail if scene_has_mate else scene_tail
        spans.append(SceneSpan(scene_id=scene.scene_id, start_frame=frame(scene_start),
                               end_frame=frame(cursor), entry_fen=scene.entry_fen,
                               exit_fen=scene.exit_fen))

    total_frames = -(-cursor // spf) + fps  # ceil + 1s closing pad
    total_samples = total_frames * spf

    events.sort(key=lambda e: (e.frame, 0 if e.type == "scene_start" else 1))
    for a, b in zip(placed, placed[1:]):
        if b.start_sample < a.start_sample + a.n_samples:
            raise TimelineError(f"overlapping clips {a.clip_id} / {b.clip_id}")

    return TimelineDoc(game_id=storyboard.game_id, fps=fps, total_frames=total_frames,
                       total_samples=total_samples, clips=placed, events=events,
                       captions=captions, chapters=chapters, scenes=spans)
