"""Phase 3 agent orchestration.

The Production Orchestrator drives bounded investigations (Alex/Sam
collaboration, Chess Detective, Variation Explorer) through the shared tool
registry, enforces budgets and spend caps, validates every agent-proposed line
deterministically, and assembles the artifact documents. Agents never write
narration - their verified conclusions feed the Commentary agent.
"""
from __future__ import annotations

import json

import chess

from btm.agents import personas
from btm.agents.runtime import AgentRunError, AgentTrace, run_agent
from btm.providers.llm import LLMError
from btm.agents.tools import ToolRegistry
from btm.config import ProductionConfig
from btm.models import AnalysisDoc, EvidenceDoc, GameDoc, MomentsDoc, VariationsDoc
from btm.models.agent_docs import (
    AgentTracesDoc,
    CollaborationDoc,
    CommentatorFinding,
    CommentatorReview,
    Discussion,
    ExplorerDoc,
    InvestigationDoc,
    InvestigationsDoc,
    Observation,
    Resolution,
)
from btm.models.base import Score
from btm.models.chess_docs import VariationLine, VariationMove


class _SpendGuard:
    """Aborts agent work when the Phase 3 LLM budget is exhausted."""

    def __init__(self, llm, max_usd: float):
        self.llm = llm
        self.start = llm.usage.cost_usd
        self.max_usd = max_usd
        self.limits_hit: list[str] = []

    @property
    def spent(self) -> float:
        return self.llm.usage.cost_usd - self.start

    def check(self, label: str) -> bool:
        if self.spent >= self.max_usd:
            msg = f"agent spend cap ${self.max_usd:.2f} reached before {label}"
            if msg not in self.limits_hit:
                self.limits_hit.append(msg)
            return False
        return True


def _position_brief(tools: ToolRegistry, ply_index: int, moments: MomentsDoc) -> str:
    """Selective context (Step 17): only what this investigation needs."""
    pos = tools.get_position(ply_index)
    history = tools.get_position_history(ply_index, count=6)
    cands = tools.get_candidate_moves(ply_index)
    imp = next((i for i in moments.importances if i.ply_index == ply_index), None)
    reasons = "; ".join(f"{s.name}: {s.reason}" for s in imp.signals) if imp else ""
    return (f"POSITION UNDER DISCUSSION (before ply {ply_index}, i.e. before the move "
            f"{pos['san']} was played):\nFEN: {pos['fen_before']}\n"
            f"Recent moves: {json.dumps(history['moves'])}\n"
            f"Engine candidates here: {json.dumps(cands['candidates'])}\n"
            f"Why this moment matters: {reasons}\nply_index: {ply_index}")


def select_discussion_plies(moments: MomentsDoc, config: ProductionConfig) -> list[int]:
    """Key moments with real choices, away from challenges (which own their plies)."""
    challenge = {c.ply_index for c in moments.challenges}
    picked: list[int] = []
    for ply in moments.key_moments:
        if len(picked) >= config.phase3.max_discussions:
            break
        if ply in challenge or any(abs(ply - p) < 4 for p in picked):
            continue
        picked.append(ply)
    return sorted(picked)


def run_collaboration(
    game: GameDoc, analysis: AnalysisDoc, moments: MomentsDoc,
    config: ProductionConfig, llm, tools: ToolRegistry, log=lambda m: None,
) -> tuple[CollaborationDoc, list[AgentTrace]]:
    budget = config.phase3.agent_budget
    guard = _SpendGuard(llm, config.phase3.max_agent_usd)
    traces: list[AgentTrace] = []
    discussions: list[Discussion] = []

    for n, ply in enumerate(select_discussion_plies(moments, config), start=1):
        if not guard.check(f"discussion {n}"):
            break
        brief = _position_brief(tools, ply, moments)
        findings: dict[str, CommentatorFinding] = {}
        ok = True
        for speaker, persona in (("alex", personas.ALEX), ("sam", personas.SAM)):
            if not guard.check(f"{speaker} investigation at ply {ply}"):
                ok = False
                break
            try:
                finding, trace = run_agent(
                    speaker, llm, tools, budget, persona,
                    brief + f"\n\nInvestigate this position as {speaker.title()}. "
                            f"Your final result's speaker must be \"{speaker}\" and "
                            f"ply_index must be {ply}.",
                    CommentatorFinding, context={"ply_index": ply, "speaker": speaker})
            except (AgentRunError, LLMError) as exc:
                log(f"collaboration: {exc}")
                ok = False
                break
            finding.speaker = speaker  # enforced regardless of model output
            finding.ply_index = ply
            finding.proposed_lines = [l for l in finding.proposed_lines if l.validated]
            findings[speaker] = finding
            traces.append(trace)
        if not ok or len(findings) < 2:
            continue

        reviews: dict[str, CommentatorReview] = {}
        if config.phase3.max_discussion_rounds >= 2:
            for speaker, other in (("alex", "sam"), ("sam", "alex")):
                if not guard.check(f"{speaker} review at ply {ply}"):
                    break
                persona = personas.ALEX if speaker == "alex" else personas.SAM
                try:
                    review, trace = run_agent(
                        f"{speaker}_review", llm, tools, budget, persona,
                        brief + f"\n\nYour colleague {other.title()} concluded:\n"
                        + findings[other].model_dump_json(indent=1)
                        + f"\n\nReview their conclusions as {speaker.title()}: agree where "
                          "the evidence supports them, challenge (with reasons) where it "
                          "does not. You may run tools to check specific points. Your final "
                          f"result's speaker must be \"{speaker}\".",
                        CommentatorReview, context={"ply_index": ply, "speaker": speaker,
                                                    "other_finding": findings[other]})
                except (AgentRunError, LLMError) as exc:
                    log(f"collaboration review: {exc}")
                    continue
                review.speaker = speaker
                reviews[speaker] = review
                traces.append(trace)

        discussions.append(Discussion(
            discussion_id=f"disc_{ply}", ply_index=ply,
            finding_alex=findings["alex"], finding_sam=findings["sam"],
            review_alex=reviews.get("alex"), review_sam=reviews.get("sam"),
            resolution=_resolve(findings, reviews, tools),
        ))
        log(f"collaboration: discussion at ply {ply} "
            f"({sum(len(f.proposed_lines) for f in findings.values())} validated lines)")

    doc = CollaborationDoc(game_id=game.game_id, discussions=discussions,
                           limits_hit=guard.limits_hit)
    return doc, traces


def _resolve(findings: dict, reviews: dict, tools: ToolRegistry) -> Resolution:
    """Deterministic resolution: engine evidence settles factual disputes;
    everything unsettled is reported, never hidden."""
    agreed = []
    unresolved = []
    engine_findings: list[Observation] = []
    for review in reviews.values():
        agreed.extend(review.agreements)
        for ch in review.challenges:
            unresolved.append(f"{review.speaker} challenges: {ch.point} ({ch.reason})")
    # Head-to-head: when both commentators validated a line from the same
    # position, record the engine's verdict on each so the dialogue can cite it.
    alex_lines = findings["alex"].proposed_lines
    sam_lines = findings["sam"].proposed_lines
    for line in (alex_lines[:1] + sam_lines[:1]):
        if line.end_eval:
            engine_findings.append(Observation(
                statement=f"line {' '.join(line.san_line)} ends {line.end_eval}",
                source="engine"))
    return Resolution(agreed_points=agreed[:6], engine_findings=engine_findings,
                      unresolved=unresolved[:4])


# ------------------------------------------------------------------ detective

def pick_investigation(analysis: AnalysisDoc, moments: MomentsDoc) -> int | None:
    """The loser's biggest verified failure - the natural investigation target."""
    worst = None
    for pa in analysis.plies:
        if pa.loss_win_prob >= 8.0 and (worst is None or pa.loss_win_prob > worst.loss_win_prob):
            worst = pa
    return worst.ply_index if worst else None


def run_detective(
    game: GameDoc, analysis: AnalysisDoc, moments: MomentsDoc,
    config: ProductionConfig, llm, tools: ToolRegistry, log=lambda m: None,
) -> tuple[InvestigationsDoc, list[AgentTrace]]:
    guard = _SpendGuard(llm, config.phase3.max_agent_usd)
    traces: list[AgentTrace] = []
    investigations: list[InvestigationDoc] = []
    critical = pick_investigation(analysis, moments)
    if critical is not None and config.phase3.max_investigations > 0 and guard.check("detective"):
        pa = analysis.plies[critical]
        ply = game.plies[critical]
        side = ply.side
        move_no = f"{ply.fullmove_number}{'.' if side == 'white' else '...'}{ply.san}"
        objective = (
            f"Investigate why {side}'s position deteriorated with {move_no} "
            f"(ply {critical}, losing {pa.loss_win_prob:.0f} win-probability points). "
            f"Identify earlier contributing decisions if any genuinely exist, examine "
            f"alternative defensive resources, and explain whether the mistake was "
            f"avoidable. Examine at most {config.phase3.agent_budget.max_tool_calls} "
            f"positions. critical_ply must be {critical}; use investigation_id \"inv_{critical}\".")
        try:
            inv, trace = run_agent(
                "detective", llm, tools, config.phase3.agent_budget,
                personas.DETECTIVE, objective, InvestigationDoc,
                context={"critical_ply": critical, "game_id": game.game_id})
            traces.append(trace)
            inv = _sanitize_investigation(inv, game, critical)
            investigations.append(inv)
            log(f"detective: investigated ply {critical} - "
                f"{len(inv.contributing_decisions)} decisions, confidence {inv.confidence}")
        except (AgentRunError, LLMError) as exc:
            log(f"detective: {exc}")
    doc = InvestigationsDoc(game_id=game.game_id, investigations=investigations)
    return doc, traces


def _sanitize_investigation(inv: InvestigationDoc, game: GameDoc, critical: int) -> InvestigationDoc:
    """Deterministic post-validation of agent output."""
    inv.game_id = game.game_id
    inv.critical_ply = critical
    inv.investigation_id = f"inv_{critical}"
    n = len(game.plies)
    inv.positions_examined = sorted({p for p in inv.positions_examined if 0 <= p < n})[:12]
    if critical not in inv.positions_examined:
        inv.positions_examined.append(critical)
    inv.contributing_decisions = [d for d in inv.contributing_decisions if 0 <= d.ply_index < n][:4]
    inv.alternatives = [l for l in inv.alternatives if l.validated and 0 <= l.from_ply < n][:2]
    inv.recommended_visuals = [
        v for v in inv.recommended_visuals
        if 0 <= v.ply_index < n and all(s in chess.SQUARE_NAMES for s in v.squares)][:4]
    return inv


# ------------------------------------------------------------------ explorer

def run_explorer(
    game: GameDoc, analysis: AnalysisDoc, moments: MomentsDoc,
    variations: VariationsDoc, config: ProductionConfig, llm, tools: ToolRegistry,
    log=lambda m: None,
) -> tuple[VariationsDoc, ExplorerDoc, list[AgentTrace]]:
    """The explorer proposes; the orchestrator validates and rebuilds the
    VariationsDoc. On any failure the Phase 2 selection stands."""
    guard = _SpendGuard(llm, config.phase3.max_agent_usd)
    anchors = json.dumps([
        {"ply_index": a.ply_index, "reason": a.reason, "note": a.note,
         "position_fen": game.plies[a.ply_index].fen_before,
         "actual_move": game.plies[a.ply_index].san}
        for a in moments.variation_anchors])
    existing = json.dumps([
        {"anchor_ply": l.anchor_ply, "line": [m.san for m in l.moves],
         "purpose": l.purpose} for l in variations.lines])
    objective = (
        f"Candidate branch points in this game:\n{anchors}\n"
        f"The current (automatic) selection is:\n{existing}\n\n"
        f"Choose up to {config.variation_count} variations that teach the most. You may "
        "keep, trim, extend or replace the automatic lines, or propose a line at a "
        "different listed branch point. Every line must be validated with "
        "validate_variation from the branch point's position_fen (uci moves). "
        "split_screen: showing the game and the line side by side is the signature "
        "presentation - prefer it for any 'what should have been played' or 'tempting "
        "but wrong' comparison of 2+ moves, and give those a one-line comparison_note; "
        "reserve single-board presentation for lines that are pure forced sequences.")
    if not guard.check("explorer"):
        return variations, ExplorerDoc(game_id=game.game_id, proposals=[]), []
    try:
        doc, trace = run_agent("explorer", llm, tools, config.phase3.agent_budget,
                               personas.EXPLORER, objective, ExplorerDoc,
                               context={"anchors": moments.variation_anchors,
                                        "existing": variations})
    except (AgentRunError, LLMError) as exc:
        log(f"explorer: {exc}; keeping automatic variation selection")
        return variations, ExplorerDoc(game_id=game.game_id, proposals=[]), []

    doc.game_id = game.game_id
    accepted: list[VariationLine] = []
    for prop in doc.proposals[:config.variation_count]:
        if not 0 <= prop.anchor_ply < len(game.plies):
            continue
        parent_fen = game.plies[prop.anchor_ply].fen_before
        check = tools.validate_variation(parent_fen, prop.uci_moves)
        if not check.get("legal") or len(check.get("san_line", [])) < 2:
            log(f"explorer: rejected illegal/short proposal at ply {prop.anchor_ply}")
            continue
        end_eval = (Score(mate=0, mated_side="black" if "end" in check and chess.Board(check["end_fen"]).turn == chess.BLACK else "white")
                    if check.get("end") == "checkmate" else None)
        if end_eval is None:
            wp = check.get("end_white_win_prob")
            cp_txt = check.get("end_eval", "+0.00")
            if cp_txt.startswith("#"):
                end_eval = Score(mate=int(cp_txt.replace("#", "")))
            else:
                end_eval = Score(cp=int(float(cp_txt) * 100))
        board = chess.Board(parent_fen)
        moves = []
        for u, san in zip(prop.uci_moves, check["san_line"]):
            board.push(chess.Move.from_uci(u))
            moves.append(VariationMove(san=san, uci=u, fen_after=board.fen()))
        ply = game.plies[prop.anchor_ply]
        dots = "." if ply.side == "white" else "..."
        accepted.append(VariationLine(
            variation_id=f"var_{prop.anchor_ply}", anchor_ply=prop.anchor_ply,
            parent_fen=parent_fen, purpose=prop.purpose,
            label=f"What if {ply.fullmove_number}{dots}{moves[0].san}?",
            moves=moves, eval_end=end_eval,
            eval_mainline=analysis.plies[prop.anchor_ply].played_score,
            depth=config.phase3.agent_budget.engine_depth,
            restore_fen=parent_fen, split_screen=prop.split_screen,
            comparison_note=prop.comparison_note,
        ))
    if accepted:
        seen = set()
        unique = [l for l in accepted if not (l.anchor_ply in seen or seen.add(l.anchor_ply))]
        log(f"explorer: accepted {len(unique)} curated variations")
        return (VariationsDoc(game_id=game.game_id, lines=unique), doc, [trace])
    return variations, doc, [trace]


def build_traces_doc(game_id: str, traces: list[AgentTrace], tools: ToolRegistry,
                     llm, start_usage: tuple[int, int, float],
                     limits_hit: list[str]) -> AgentTracesDoc:
    in0, out0, cost0 = start_usage
    return AgentTracesDoc(
        game_id=game_id,
        agents=[t.model_dump() for t in traces],
        tool_trace=tools.trace,
        input_tokens=llm.usage.input_tokens - in0,
        output_tokens=llm.usage.output_tokens - out0,
        cost_usd=round(llm.usage.cost_usd - cost0, 4),
        limits_hit=limits_hit,
    )
