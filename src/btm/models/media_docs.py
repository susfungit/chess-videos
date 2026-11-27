"""Artifact contracts for the media layer (Milestones 3-4):
storyboard scenes, synthesized audio, the frame-exact timeline, and the report."""
from __future__ import annotations

from typing import Literal, Optional, Union

from pydantic import Field

from btm.models.base import Artifact, StrictModel

SceneType = Literal["hook", "intro", "moves", "challenge", "variation", "lessons", "outro",
                    "parallel", "detective", "discussion"]
Lane = Literal["game", "variation"]

EventType = Literal[
    "scene_start",     # params: label, chapter, transition ("fade"|"cut")
    "play_move",       # params: uci, san, pace ("normal"|"slow"); lane decides which cursor moves
    "show_arrow",      # params: from, to, color, role ("threat"|"defense"|"plan"|"move")
    "highlight",       # params: squares (space-separated), color
    "label",           # params: text, style ("whatif"|"betterwas"|"tempting"|"game"|"chapter")
    "countdown",       # params: seconds
    "hold",            # params: seconds (silence; board frozen)
    "reveal_answer",   # challenge reveal moment: un-hide rail/captions
    "reveal_eval",     # params: text (e.g. "+4.8"), wp (white win probability 0-100)
    "eval_bar",        # params: visible (0/1), wp, text - persistent evaluation bar state
    "graph",           # params: mode ("progressive"|"full"|"off"), upto_ply
    "show_position",   # params: fen - jump the game lane to a verified position (summaries)
    "show_card",       # params: title, subtitle, style ("title"|"lesson"|"outro")
    "restore_board",   # end of a variation: snap back to the game lane position
    "clear_overlays",  # remove arrows/highlights
    # Phase 3
    "split_start",     # params: left_label, right_label - enter Parallel Universes layout
    "split_end",       # leave split layout; game lane continues from its true state
    "focus_board",     # params: side ("left"|"right"|"both") - temporary enlargement
    "rewind",          # params: to_ply, fen - detective rewind (visually distinct)
    "heatmap",         # params: cells "e4:w2 d5:b3 ..." (square:side+attackers), color by side
    "route",           # params: squares "g1 f3 e5", color - multi-move maneuver path
    "speaker",         # params: name ("alex"|"sam"|"narrator") - on-screen speaker tag
]


class EventAnchor(StrictModel):
    """Where in the narration an event fires: at the start of clip
    (beat_id, clause_index), or at scene start/end when clause_index is None."""

    beat_id: str
    clause_index: Optional[int] = None
    position: Literal["start", "end"] = "start"


class SceneEvent(StrictModel):
    event_id: str
    type: EventType
    lane: Lane = "game"
    anchor: Optional[EventAnchor] = None  # None = fires at the scene's start
    params: dict[str, Union[str, int, float]] = Field(default_factory=dict)


class Scene(StrictModel):
    scene_id: str
    type: SceneType
    chapter_title: Optional[str] = None
    entry_fen: str
    exit_fen: str
    variation_id: Optional[str] = None
    challenge_id: Optional[str] = None
    discussion_id: Optional[str] = None       # Phase 3
    investigation_id: Optional[str] = None    # Phase 3
    beat_ids: list[str]
    events: list[SceneEvent]


class StoryboardDoc(Artifact):
    kind: Literal["storyboard"] = "storyboard"
    scenes: list[Scene]
    evaluation_visibility: str = "selective"


# ---------------------------------------------------------------- audio

class Clip(StrictModel):
    clip_id: str
    beat_id: str
    clause_index: int
    text: str           # display text (original clause)
    spoken_text: str    # after pronunciation expansion
    path: str           # WAV, 48 kHz mono PCM, relative to the run dir
    sample_rate: int = 48000
    n_samples: int


class AudioDoc(Artifact):
    kind: Literal["audio"] = "audio"
    voice: str
    provider: str
    clips: list[Clip]

    def for_beat(self, beat_id: str) -> list[Clip]:
        return [c for c in self.clips if c.beat_id == beat_id]


# ---------------------------------------------------------------- timeline

class PlacedClip(StrictModel):
    clip_id: str
    path: str
    start_sample: int
    n_samples: int


class TimedEvent(StrictModel):
    frame: int
    type: EventType
    lane: Lane = "game"
    scene_id: str
    params: dict[str, Union[str, int, float]] = Field(default_factory=dict)


class Caption(StrictModel):
    start_frame: int
    end_frame: int
    text: str


class ChapterMark(StrictModel):
    frame: int
    title: str


class SceneSpan(StrictModel):
    scene_id: str
    start_frame: int
    end_frame: int  # exclusive
    entry_fen: str
    exit_fen: str


class TimelineDoc(Artifact):
    kind: Literal["timeline"] = "timeline"
    fps: int
    sample_rate: int = 48000
    total_frames: int
    total_samples: int
    clips: list[PlacedClip]
    events: list[TimedEvent]
    captions: list[Caption]
    chapters: list[ChapterMark]
    scenes: list[SceneSpan]


# ---------------------------------------------------------------- report

class ReportCheck(StrictModel):
    check_id: str
    status: Literal["pass", "warn", "fail"]
    message: str


class ReportDoc(Artifact):
    kind: Literal["report"] = "report"
    checks: list[ReportCheck]
    coverage_percent: float
    scene_count: int
    variation_count: int
    challenge_count: int
    total_words: int
    duration_seconds: float
    costs_usd: dict[str, float]
    timings_seconds: dict[str, float]
    outputs: dict[str, str]  # name -> relative path
    ready: bool
