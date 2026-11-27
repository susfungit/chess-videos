"""Artifact contracts for the deterministic chess layer (Milestone 1)."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field

from btm.models.base import Artifact, Score, StrictModel

Side = Literal["white", "black"]
Termination = Literal["checkmate", "stalemate", "draw", "resignation", "timeout", "unterminated", "other"]
Phase = Literal["opening", "middlegame", "endgame"]

Classification = Literal[
    "best", "excellent", "good", "interesting",
    "inaccuracy", "mistake", "blunder", "forced",
]


# ---------------------------------------------------------------- game

class VariationSeed(StrictModel):
    """A variation present in the source PGN annotations."""

    parent_ply: int  # the variation replaces the mainline move at this ply index
    san_moves: list[str]
    comment: Optional[str] = None


class PlyRecord(StrictModel):
    ply_index: int  # 0-based half-move counter from the start position
    fullmove_number: int
    side: Side
    san: str
    uci: str
    fen_before: str
    fen_after: str
    is_capture: bool = False
    is_check: bool = False
    is_mate: bool = False
    is_castle: bool = False
    is_en_passant: bool = False
    promotion: Optional[str] = None  # piece letter, e.g. "q"
    comment: Optional[str] = None
    nags: list[int] = Field(default_factory=list)
    clock_seconds: Optional[float] = None


class GameDoc(Artifact):
    kind: Literal["game"] = "game"
    source_name: str
    source_sha256: str
    raw_pgn: str
    headers: dict[str, str]
    setup_fen: str  # starting position (standard or custom)
    plies: list[PlyRecord]
    result: str  # "1-0" | "0-1" | "1/2-1/2" | "*"
    termination: Termination
    pgn_variations: list[VariationSeed] = Field(default_factory=list)

    @property
    def position_count(self) -> int:
        return len(self.plies) + 1


# ---------------------------------------------------------------- analysis

class Candidate(StrictModel):
    rank: int  # 1 = engine best
    uci: str
    san: str
    score: Score  # white perspective
    depth: int
    pv_uci: list[str] = Field(default_factory=list)
    pv_san: list[str] = Field(default_factory=list)


class PlyAnalysis(StrictModel):
    ply_index: int
    side: Side
    eval_before: Score      # best play from the position before the move (white pov)
    eval_after: Score       # best play from the position after the move (white pov)
    played_score: Score     # score of the played move searched at the same root
    played_rank: Optional[int] = None  # rank among candidates, None if outside MultiPV
    candidates: list[Candidate]
    depth: int
    loss_cp: Optional[int] = None          # None when mate scores make cp loss meaningless
    loss_win_prob: float = 0.0             # percentage points of winning chances lost
    classification: Classification
    tags: list[str] = Field(default_factory=list)  # e.g. "tactical_sacrifice", "missed_opportunity", "only_move"
    forced: bool = False
    rechecked_depth: Optional[int] = None


class AnalysisDoc(Artifact):
    kind: Literal["analysis"] = "analysis"
    engine_name: str
    engine_options: dict[str, int | str | bool]
    depth: int
    multipv: int
    plies: list[PlyAnalysis]
    final_fen: str
    final_is_checkmate: bool


# ---------------------------------------------------------------- evidence

EvidenceType = Literal[
    "material", "capture", "check", "mate", "castle", "promotion", "en_passant",
    "pin", "hanging", "attack", "defense", "open_file", "rook_on_open_file",
    "passed_pawn", "isolated_pawn", "doubled_pawn", "development", "castling_rights",
    "king_exposure", "forced_move", "phase", "piece_on", "mate_threat",
    # tactical patterns (Phase 2)
    "fork", "skewer", "discovered_attack",
]


class Evidence(StrictModel):
    evidence_id: str          # stable: ev_p{ply}_{slug}
    ply_index: int            # evaluated on the position AFTER this ply
    type: EvidenceType
    description: str          # human-readable statement of the fact
    params: dict[str, str | int | float | bool] = Field(default_factory=dict)
    witness_squares: list[str] = Field(default_factory=list)


class EvidenceDoc(Artifact):
    kind: Literal["evidence"] = "evidence"
    entries: list[Evidence]

    def for_ply(self, ply_index: int) -> list[Evidence]:
        return [e for e in self.entries if e.ply_index == ply_index]

    def by_id(self, evidence_id: str) -> Optional[Evidence]:
        for e in self.entries:
            if e.evidence_id == evidence_id:
                return e
        return None


# ---------------------------------------------------------------- moments

class SignalScore(StrictModel):
    name: str
    value: float  # 0..1 before weighting
    weight: float
    reason: str


class PlyImportance(StrictModel):
    ply_index: int
    score: float  # 0..1 weighted sum
    signals: list[SignalScore]


class Challenge(StrictModel):
    challenge_id: str
    ply_index: int            # the challenge poses the position BEFORE this ply
    question_type: Literal["find_best_move", "find_mate", "find_combination", "only_defense"]
    answer_uci: str
    answer_san: str
    # Every move the engine rates within tolerance of best - "the" answer is
    # only called unique when this list has exactly one entry.
    acceptable_uci: list[str] = Field(default_factory=list)
    acceptable_san: list[str] = Field(default_factory=list)
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    category: Literal["opening understanding", "tactical awareness", "calculation",
                      "defensive thinking", "strategic planning", "endgame technique"] = "tactical awareness"
    hold_seconds: float = 6.0
    rationale: str            # why this position was selected (machine reason, not narration)


class VariationAnchor(StrictModel):
    anchor_id: str
    ply_index: int            # alternative to the mainline move at this ply
    reason: Literal["better_was", "tempting_alternative", "pgn_annotation", "teaching"]
    note: str


class MomentsDoc(Artifact):
    kind: Literal["moments"] = "moments"
    theme: str
    importances: list[PlyImportance]
    key_moments: list[int]            # ply indices, most important first
    challenges: list[Challenge]
    variation_anchors: list[VariationAnchor]


# ---------------------------------------------------------------- variations

class VariationMove(StrictModel):
    san: str
    uci: str
    fen_after: str


class VariationLine(StrictModel):
    variation_id: str
    anchor_ply: int           # replaces the mainline move at this ply index
    parent_fen: str           # position before the first variation move (mainline fen_before)
    purpose: Literal["better_was", "tempting_alternative", "pgn_annotation", "teaching"]
    label: str                # short on-screen label, e.g. "What if 8.Qxb7?"
    moves: list[VariationMove]
    eval_end: Score           # white pov, engine-checked at line end
    eval_mainline: Score      # white pov after the actual game move, for contrast
    depth: int
    restore_fen: str          # mainline position the presentation must return to
    split_screen: bool = False        # Phase 3: suitable for Parallel Universes
    comparison_note: str = ""         # what to compare between the two boards


class VariationsDoc(Artifact):
    kind: Literal["variations"] = "variations"
    lines: list[VariationLine]
