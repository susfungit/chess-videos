"""Artifact contracts for Phase 3 agent outputs.

Everything an agent asserts is either tied to verified evidence (evidence ids,
tool results, engine lines that passed validate_variation) or explicitly
labelled speculative. These documents are inputs to the Commentary agent and
the Video Director - never rendered or spoken directly.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field

from btm.models.base import Artifact, StrictModel

Speaker = Literal["alex", "sam"]
Confidence = Literal["low", "medium", "high"]


class Observation(StrictModel):
    statement: str
    # Where this came from: an evidence id (ev_p12_fork), a tool name
    # ("tool:analyze_position"), or "engine". Free text, but required.
    source: str


class ProposedLine(StrictModel):
    """A continuation an agent proposes. Only lines that passed
    validate_variation (legal=True) may carry validated=True; unvalidated
    lines are discarded by the orchestrator."""

    from_ply: int                     # line starts from the position BEFORE this ply
    uci_moves: list[str]
    san_line: list[str] = Field(default_factory=list)
    end_eval: Optional[str] = None
    purpose: str = ""
    validated: bool = False


# ---------------------------------------------------------------- commentators

class CommentatorFinding(StrictModel):
    speaker: Speaker
    ply_index: int                    # the position BEFORE this ply is under discussion
    stance: str                       # one-sentence thesis
    observations: list[Observation]
    proposed_lines: list[ProposedLine] = Field(default_factory=list)
    confidence: Confidence = "medium"


class Challenge_(StrictModel):
    point: str                        # what is being challenged
    reason: str
    requested_check: Optional[str] = None  # a tool request the orchestrator ran (or refused)


class CommentatorReview(StrictModel):
    speaker: Speaker
    agreements: list[str] = Field(default_factory=list)
    challenges: list[Challenge_] = Field(default_factory=list)
    verdict: str                      # the reviewer's closing position


class Resolution(StrictModel):
    agreed_points: list[str] = Field(default_factory=list)
    engine_findings: list[Observation] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)  # reported transparently, never hidden


class Discussion(StrictModel):
    discussion_id: str
    ply_index: int
    finding_alex: CommentatorFinding
    finding_sam: CommentatorFinding
    review_alex: Optional[CommentatorReview] = None
    review_sam: Optional[CommentatorReview] = None
    resolution: Resolution = Field(default_factory=Resolution)


class CollaborationDoc(Artifact):
    kind: Literal["collaboration"] = "collaboration"
    discussions: list[Discussion]
    limits_hit: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- detective

CauseRole = Literal["immediate_cause", "contributing_factor", "speculative"]


class ContributingDecision(StrictModel):
    ply_index: int
    role: CauseRole
    explanation: str
    sources: list[str] = Field(default_factory=list)


class VisualSuggestion(StrictModel):
    ply_index: int
    kind: Literal["highlight", "arrow", "heatmap", "comparison"]
    squares: list[str] = Field(default_factory=list)
    note: str = ""


class InvestigationDoc(Artifact):
    kind: Literal["investigation"] = "investigation"
    investigation_id: str
    objective: str
    critical_ply: int
    positions_examined: list[int]
    observations: list[Observation]
    contributing_decisions: list[ContributingDecision]
    alternatives: list[ProposedLine] = Field(default_factory=list)
    confidence: Confidence
    limitations: str
    lessons: list[str] = Field(default_factory=list)
    recommended_visuals: list[VisualSuggestion] = Field(default_factory=list)


class InvestigationsDoc(Artifact):
    kind: Literal["investigations"] = "investigations"
    investigations: list[InvestigationDoc]


# ---------------------------------------------------------------- explorer

class ExplorerProposal(StrictModel):
    anchor_ply: int
    uci_moves: list[str]
    purpose: Literal["better_was", "tempting_alternative", "teaching", "pgn_annotation"]
    split_screen: bool = False
    comparison_note: str = ""         # what the viewer should compare at the end
    rationale: str = ""


class ExplorerDoc(Artifact):
    kind: Literal["explorer"] = "explorer"
    proposals: list[ExplorerProposal]


# ---------------------------------------------------------------- traces

class TraceEntry(StrictModel):
    agent: str
    rounds: int
    tool_calls: int
    engine_searches: int
    seconds: float
    terminated: str
    events: list[dict] = Field(default_factory=list)


class AgentTracesDoc(Artifact):
    kind: Literal["agent_traces"] = "agent_traces"
    agents: list[TraceEntry] = Field(default_factory=list)
    tool_trace: list[dict] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    limits_hit: list[str] = Field(default_factory=list)
