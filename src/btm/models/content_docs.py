"""Artifact contracts for the editorial layer (Milestone 2).

A CommentaryDoc is a list of beats. Each beat is a small unit of narration:
clauses of spoken text (with optional visual cues on clause boundaries) plus
typed claims that tie every factual statement to machine-checkable evidence.
"""
from __future__ import annotations

from typing import Annotated, Literal, Optional

from pydantic import BeforeValidator, Field

from btm.models.base import Artifact, StrictModel

# ---------------------------------------------------------------- narrative

class HistoricalFact(StrictModel):
    fact_id: str
    statement: str
    source: str


class HistoricalFactsDoc(Artifact):
    kind: Literal["historical_facts"] = "historical_facts"
    facts: list[HistoricalFact]
    notes: str = ""


class Chapter(StrictModel):
    chapter_id: str
    title: str
    start_ply: int
    end_ply: int  # inclusive
    summary: str
    teaching_points: list[str] = Field(default_factory=list)


class TurningPoint(StrictModel):
    ply_index: int
    why: str


class Lesson(StrictModel):
    text: str
    concept: Optional[str] = None      # the underlying chess concept, e.g. "development"
    ply_index: Optional[int] = None    # a position that illustrates the lesson


def _coerce_lessons(v):
    """Accept plain strings (Phase 1 artifacts) as Lesson objects."""
    if isinstance(v, list):
        return [{"text": item} if isinstance(item, str) else item for item in v]
    return v


class NarrativePayload(StrictModel):
    """What the LLM returns for the narrative pass."""

    # Flexible narrative pattern (Phase 3): e.g. "the sacrifice", "the collapse",
    # "the positional squeeze", "the great escape" - or any honest description.
    narrative_category: str = ""
    theme: str
    hook_idea: str          # concept for the cold open, not final narration
    hook_ply: int           # the hook shows the position BEFORE this ply
    chapters: list[Chapter]
    turning_points: list[TurningPoint]
    lessons: Annotated[list[Lesson], BeforeValidator(_coerce_lessons)]  # 3-5 practical lessons
    closing_idea: str


class NarrativeDoc(Artifact, NarrativePayload):
    kind: Literal["narrative"] = "narrative"


# ---------------------------------------------------------------- commentary

ClaimType = Literal[
    # evidence-backed (must carry evidence_id of a matching evidence entry)
    "capture", "check", "mate", "castle", "promotion", "en_passant", "pin",
    "hanging", "attack", "defense", "material", "development", "castling_rights",
    "open_file", "rook_on_open_file", "passed_pawn", "isolated_pawn",
    "doubled_pawn", "king_exposure", "forced_move", "mate_threat", "piece_on",
    "phase", "fork", "skewer", "discovered_attack",
    # analysis-backed
    "eval",        # params: {"leader": "white"|"black"|"equal"}
    "best_move",   # the played move of the covered ply was the engine's best
    # reference-backed
    "variation",   # variation_id set
    "history",     # fact_id set
]


class ClaimParams(StrictModel):
    """Typed parameters - strict structured output forbids free-form dicts."""

    leader: Optional[Literal["white", "black", "equal"]] = None  # for "eval" claims
    ply: Optional[int] = None  # for "best_move" claims


class Claim(StrictModel):
    type: ClaimType
    evidence_id: Optional[str] = None
    variation_id: Optional[str] = None
    fact_id: Optional[str] = None
    params: ClaimParams = Field(default_factory=ClaimParams)


CueType = Literal[
    "play_move",            # params: ply
    "play_variation_move",  # params: move_index within the beat's variation
    "highlight",            # params: squares "e4 d5", color
    "arrow",                # params: from_square, to_square, color
    "reveal",               # params: what = "eval"|"answer"
]


class CueParams(StrictModel):
    ply: Optional[int] = None
    move_index: Optional[int] = None
    squares: Optional[str] = None          # space-separated, e.g. "d1 d7"
    color: Optional[Literal["red", "green", "amber", "blue"]] = None
    from_square: Optional[str] = None
    to_square: Optional[str] = None
    what: Optional[Literal["eval", "answer"]] = None


class Cue(StrictModel):
    type: CueType
    params: CueParams = Field(default_factory=CueParams)


class Clause(StrictModel):
    text: str
    cue: Optional[Cue] = None  # fires at the START of this clause


BeatKind = Literal[
    "hook", "intro", "move", "challenge_question", "challenge_reveal",
    "variation", "lessons", "outro",
    # Phase 3
    "discussion",     # dual-commentator dialogue at a position (speaker alex/sam per beat)
    "detective",      # retrospective investigation narration
]


class Beat(StrictModel):
    beat_id: str
    kind: BeatKind
    chapter_id: Optional[str] = None
    plies: list[int] = Field(default_factory=list)   # mainline plies this beat covers
    variation_id: Optional[str] = None
    challenge_id: Optional[str] = None
    discussion_id: Optional[str] = None       # Phase 3: dialogue grouping
    investigation_id: Optional[str] = None    # Phase 3: detective segment
    anchor_ply: Optional[int] = None          # Phase 3: position context for ply-less beats
    speaker: str = "narrator"
    clauses: list[Clause]
    claims: list[Claim] = Field(default_factory=list)

    def spoken_text(self) -> str:
        return " ".join(c.text.strip() for c in self.clauses if c.text.strip())

    def word_count(self) -> int:
        return len(self.spoken_text().split())


class BeatList(StrictModel):
    """LLM response wrapper for a batch of beats."""

    beats: list[Beat]


# ---- lean generation schemas (the API rejects over-complex JSON schemas; the
# ---- full Beat carries Phase 3 fields that generation tasks never need to
# ---- produce - code sets them after conversion).

class BeatDraft(StrictModel):
    beat_id: str
    kind: BeatKind
    chapter_id: Optional[str] = None
    plies: list[int] = Field(default_factory=list)
    variation_id: Optional[str] = None
    challenge_id: Optional[str] = None
    speaker: str = "narrator"
    clauses: list[Clause]
    claims: list[Claim] = Field(default_factory=list)

    def to_beat(self) -> "Beat":
        return Beat(**self.model_dump())


class DraftList(StrictModel):
    beats: list[BeatDraft]


class DialogueLine(StrictModel):
    speaker: Literal["alex", "sam"]
    text: str


class DialogueList(StrictModel):
    lines: list[DialogueLine]


class DetectiveLine(StrictModel):
    anchor_ply: int   # which examined position this line talks over
    text: str


class DetectiveList(StrictModel):
    lines: list[DetectiveLine]


class CommentaryDoc(Artifact):
    kind: Literal["commentary"] = "commentary"
    beats: list[Beat]
    model: str
    prompt_version: str
    total_words: int = 0

    def beat_by_id(self, beat_id: str) -> Optional[Beat]:
        for b in self.beats:
            if b.beat_id == beat_id:
                return b
        return None


# ---------------------------------------------------------------- checks

CheckStatus = Literal["pass", "warn", "fail"]


class CheckResult(StrictModel):
    check_id: str
    status: CheckStatus
    message: str
    beat_id: Optional[str] = None


class CheckReport(Artifact):
    kind: Literal["check_report"] = "check_report"
    checks: list[CheckResult]

    @property
    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if c.status == "fail"]

    @property
    def ok(self) -> bool:
        return not self.failures
