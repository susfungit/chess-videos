"""Importance scoring, key-moment selection, challenge and variation anchors.

Weights follow the approved design: 30% evaluation swing, 20% forcing content,
15% candidate separation, 15% theme relevance, 10% structural transformation,
10% educational difficulty. Every signal stores its reason so editorial choices
stay auditable.
"""
from __future__ import annotations

from btm.config import ProductionConfig
from btm.models import (
    AnalysisDoc,
    Challenge,
    EvidenceDoc,
    GameDoc,
    MomentsDoc,
    PlyAnalysis,
    PlyImportance,
    SignalScore,
    VariationAnchor,
)

_THEME_MAP = {
    "development": {"development", "castle", "castling_rights"},
    "initiative": {"check", "attack", "mate_threat", "capture"},
    "attack": {"check", "attack", "mate_threat", "king_exposure", "mate"},
    "king": {"king_exposure", "castling_rights", "mate", "mate_threat", "castle"},
    "sacrifice": {"capture", "hanging"},
    "endgame": {"passed_pawn", "phase"},
    "structure": {"passed_pawn", "isolated_pawn", "doubled_pawn", "open_file"},
}


def _theme_types(theme: str) -> set[str]:
    theme = theme.lower()
    types: set[str] = set()
    for key, ts in _THEME_MAP.items():
        if key in theme:
            types |= ts
    return types or {"check", "attack", "king_exposure", "development"}


_TACTIC_TYPES = {"fork", "skewer", "discovered_attack", "mate_threat"}


def _swing_signal(pa: PlyAnalysis, w: float) -> SignalScore:
    before, after = pa.eval_before, pa.eval_after
    mate_transition = (before.mate is None) != (after.mate is None) or "lost_forced_mate" in pa.tags
    if mate_transition:
        return SignalScore(name="swing", value=1.0, weight=w, reason="mate state changed")
    delta = abs(after.white_win_prob() - before.white_win_prob())
    initiative_flip = (before.white_win_prob() - 50.0) * (after.white_win_prob() - 50.0) < 0 and delta >= 8
    reason = f"winning chances moved {delta:.1f} points"
    if initiative_flip:
        reason += "; the initiative changes hands"
    return SignalScore(name="swing", value=min(1.0, max(delta / 30.0, 0.5 if initiative_flip else 0.0)),
                       weight=w, reason=reason)


def _forcing_signal(pa: PlyAnalysis, game: GameDoc, evidence: EvidenceDoc, w: float) -> SignalScore:
    ply = game.plies[pa.ply_index]
    v, reasons = 0.0, []
    if ply.is_mate:
        v, reasons = 1.0, ["checkmate"]
    else:
        if ply.is_check:
            v += 0.4; reasons.append("check")
        if ply.is_capture:
            v += 0.3; reasons.append("capture")
        if "tactical_sacrifice" in pa.tags:
            v += 0.6; reasons.append("sacrifice")
        if pa.forced or "only_move" in pa.tags:
            v += 0.4; reasons.append("only move")
        tactics = {e.type for e in evidence.for_ply(pa.ply_index)} & _TACTIC_TYPES
        if tactics:
            v += 0.3
            reasons.append("/".join(sorted(tactics)))
    return SignalScore(name="forcing", value=min(1.0, v), weight=w,
                       reason=", ".join(reasons) or "quiet move")


def _separation_signal(pa: PlyAnalysis, w: float) -> SignalScore:
    if len(pa.candidates) < 2:
        return SignalScore(name="separation", value=0.0, weight=w, reason="single candidate")
    white = pa.side == "white"
    gap = (pa.candidates[0].score.pov_win_prob(white)
           - pa.candidates[1].score.pov_win_prob(white))
    return SignalScore(name="separation", value=min(1.0, max(0.0, gap) / 25.0), weight=w,
                       reason=f"best move leads second by {gap:.1f} win points")


def _theme_signal(pa: PlyAnalysis, evidence: EvidenceDoc, theme_types: set[str], w: float) -> SignalScore:
    present = {e.type for e in evidence.for_ply(pa.ply_index)} & theme_types
    return SignalScore(name="theme", value=min(1.0, len(present) / 3.0), weight=w,
                       reason=f"theme facts: {', '.join(sorted(present)) or 'none'}")


def _pawn_structure_changed(ply) -> bool:
    """Pawn placement by file changed (captures by/of pawns, pushes that alter
    islands, promotion, en passant)."""

    def pawn_files(fen: str) -> tuple:
        placement = fen.split()[0]
        white, black = [], []
        for rank_idx, row in enumerate(placement.split("/")):
            file_idx = 0
            for ch in row:
                if ch.isdigit():
                    file_idx += int(ch)
                else:
                    if ch == "P":
                        white.append(file_idx)
                    elif ch == "p":
                        black.append(file_idx)
                    file_idx += 1
        return tuple(sorted(white)), tuple(sorted(black))

    return pawn_files(ply.fen_before) != pawn_files(ply.fen_after)


def _transform_signal(pa: PlyAnalysis, game: GameDoc, prev_phase: str, cur_phase: str, w: float) -> SignalScore:
    ply = game.plies[pa.ply_index]
    reasons = []
    if ply.is_castle:
        reasons.append("castling")
    if ply.promotion:
        reasons.append("promotion")
    if ply.is_en_passant:
        reasons.append("en passant")
    if prev_phase != cur_phase:
        reasons.append(f"enters {cur_phase}")
    if ply.is_capture and "q" in ply.san.lower() and "x" in ply.san.lower():
        before_queens = ply.fen_before.split()[0].lower().count("q")
        after_queens = ply.fen_after.split()[0].lower().count("q")
        if after_queens < before_queens:
            reasons.append("queen leaves the board")
    if _pawn_structure_changed(ply) and (ply.san[0].islower() or ply.is_capture):
        reasons.append("pawn structure changes")
    return SignalScore(name="transform", value=1.0 if reasons else 0.0, weight=w,
                       reason=", ".join(reasons) or "no structural change")


def _difficulty_signal(pa: PlyAnalysis, game: GameDoc, w: float) -> SignalScore:
    ply = game.plies[pa.ply_index]
    white = pa.side == "white"
    gap = 0.0
    if len(pa.candidates) >= 2:
        gap = (pa.candidates[0].score.pov_win_prob(white)
               - pa.candidates[1].score.pov_win_prob(white))
    if pa.played_rank == 1 and ("tactical_sacrifice" in pa.tags or (not ply.is_capture and gap >= 10)):
        return SignalScore(name="difficulty", value=1.0, weight=w,
                           reason="found a hard unique best move")
    if "missed_opportunity" in pa.tags:
        return SignalScore(name="difficulty", value=0.8, weight=w,
                           reason="a tactical opportunity was missed here - instructive")
    if pa.loss_win_prob >= 8:
        return SignalScore(name="difficulty", value=0.6, weight=w,
                           reason="player went wrong here - instructive")
    if gap < 3:
        return SignalScore(name="difficulty", value=0.0, weight=w, reason="routine choice")
    return SignalScore(name="difficulty", value=0.3, weight=w, reason="some precision required")


def _phase_of(evidence: EvidenceDoc, ply_index: int) -> str:
    for e in evidence.for_ply(ply_index):
        if e.type == "phase":
            return str(e.params.get("phase", "middlegame"))
    return "middlegame"


def score_moments(
    game: GameDoc,
    analysis: AnalysisDoc,
    evidence: EvidenceDoc,
    config: ProductionConfig,
) -> MomentsDoc:
    theme = config.theme or "development, initiative and attacking the king"
    theme_types = _theme_types(theme)

    ic = config.importance
    importances: list[PlyImportance] = []
    prev_phase = "opening"
    for pa in analysis.plies:
        cur_phase = _phase_of(evidence, pa.ply_index)
        signals = [
            _swing_signal(pa, ic.weight_swing),
            _forcing_signal(pa, game, evidence, ic.weight_forcing),
            _separation_signal(pa, ic.weight_separation),
            _theme_signal(pa, evidence, theme_types, ic.weight_theme),
            _transform_signal(pa, game, prev_phase, cur_phase, ic.weight_transform),
            _difficulty_signal(pa, game, ic.weight_difficulty),
        ]
        prev_phase = cur_phase
        score = sum(s.value * s.weight for s in signals)
        importances.append(PlyImportance(ply_index=pa.ply_index, score=round(score, 4), signals=signals))

    # Key moments: highest scores, de-duplicated so adjacent plies teaching the
    # same idea don't crowd the list.
    ranked = sorted(importances, key=lambda x: x.score, reverse=True)
    key: list[int] = []
    for imp in ranked:
        if len(key) >= ic.key_moment_count or imp.score < ic.key_moment_floor:
            break
        if any(abs(imp.ply_index - k) <= 1 for k in key) and imp.score < 0.8:
            continue
        key.append(imp.ply_index)

    challenges = _select_challenges(game, analysis, importances, config)
    anchors = _select_anchors(game, analysis, importances, config, {c.ply_index for c in challenges})

    return MomentsDoc(
        game_id=game.game_id,
        theme=theme,
        importances=importances,
        key_moments=key,
        challenges=challenges,
        variation_anchors=anchors,
    )


def _phase_of_challenge(game: GameDoc, ply_index: int) -> str:
    npm_fen = game.plies[ply_index].fen_before.split()[0]
    queens = npm_fen.lower().count("q")
    if ply_index < 16:
        return "opening"
    if queens == 0:
        return "endgame"
    return "middlegame"


def _select_challenges(
    game: GameDoc,
    analysis: AnalysisDoc,
    importances: list[PlyImportance],
    config: ProductionConfig,
) -> list[Challenge]:
    """Positions where the viewer can find the move actually played."""
    imp_by_ply = {i.ply_index: i.score for i in importances}
    scored: list[tuple[float, PlyAnalysis]] = []
    for pa in analysis.plies:
        if pa.played_rank != 1 or pa.forced or pa.ply_index < 8:
            continue
        white = pa.side == "white"
        gap = 0.0
        if len(pa.candidates) >= 2:
            gap = (pa.candidates[0].score.pov_win_prob(white)
                   - pa.candidates[1].score.pov_win_prob(white))
        if gap < 6.0 and "tactical_sacrifice" not in pa.tags and not game.plies[pa.ply_index].is_mate:
            continue  # not enough of a puzzle - several moves work
        scored.append((imp_by_ply.get(pa.ply_index, 0.0) + gap / 100.0, pa))

    ic = config.importance
    scored.sort(key=lambda t: t[0], reverse=True)
    chosen: list[Challenge] = []
    for _, pa in scored:
        if len(chosen) >= config.challenge_count:
            break
        if any(abs(pa.ply_index - c.ply_index) < 6 for c in chosen):
            continue  # space challenges through the film
        ply = game.plies[pa.ply_index]
        white = pa.side == "white"

        # Verified acceptable answers: every candidate within tolerance of best.
        best_wp = pa.candidates[0].score.pov_win_prob(white)
        acceptable = [
            c for c in pa.candidates
            if best_wp - c.score.pov_win_prob(white) <= ic.acceptable_answer_tolerance
        ]
        gap = 100.0
        if len(pa.candidates) >= 2:
            gap = best_wp - pa.candidates[1].score.pov_win_prob(white)
        difficulty = ("easy" if gap >= ic.challenge_easy_gap and (ply.is_capture or ply.is_check)
                      else "hard" if gap <= ic.challenge_hard_gap or "tactical_sacrifice" in pa.tags
                      else "medium")

        if ply.is_mate or (pa.played_score.mate is not None and (pa.played_score.mate > 0) == white):
            qtype = "find_mate" if ply.is_mate else "find_combination"
        elif "tactical_sacrifice" in pa.tags:
            qtype = "find_combination"
        elif pa.forced or "only_move" in pa.tags:
            qtype = "only_defense" if pa.eval_before.pov_win_prob(white) < 50 else "find_best_move"
        else:
            qtype = "find_best_move"
        phase = _phase_of_challenge(game, pa.ply_index)
        if qtype in ("find_mate", "find_combination"):
            category = "calculation"
        elif qtype == "only_defense":
            category = "defensive thinking"
        elif phase == "opening":
            category = "opening understanding"
        elif phase == "endgame":
            category = "endgame technique"
        elif "tactical_sacrifice" in pa.tags or ply.is_capture or ply.is_check:
            category = "tactical awareness"
        else:
            category = "strategic planning"
        chosen.append(
            Challenge(
                challenge_id=f"ch_{len(chosen) + 1}",
                ply_index=pa.ply_index,
                question_type=qtype,
                category=category,
                answer_uci=ply.uci,
                answer_san=ply.san,
                acceptable_uci=[c.uci for c in acceptable],
                acceptable_san=[c.san for c in acceptable],
                difficulty=difficulty,
                hold_seconds=config.challenge_hold_seconds,
                rationale=(f"importance {imp_by_ply.get(pa.ply_index, 0):.2f}, "
                           f"gap to second-best {gap:.1f}wp, "
                           f"{'unique' if len(acceptable) == 1 else str(len(acceptable)) + ' acceptable'} answer(s)"),
            )
        )
    chosen.sort(key=lambda c: c.ply_index)
    for n, ch in enumerate(chosen, start=1):
        ch.challenge_id = f"ch_{n}"
    return chosen


def _select_anchors(
    game: GameDoc,
    analysis: AnalysisDoc,
    importances: list[PlyImportance],
    config: ProductionConfig,
    challenge_plies: set[int],
) -> list[VariationAnchor]:
    """Where to branch into an alternative line, in priority order."""
    imp_by_ply = {i.ply_index: i.score for i in importances}
    candidates: list[tuple[int, float, VariationAnchor]] = []  # (priority, -importance, anchor)

    for pa in analysis.plies:
        if pa.ply_index in challenge_plies:
            continue  # challenges already own these positions
        imp = imp_by_ply.get(pa.ply_index, 0.0)
        if pa.loss_win_prob >= config.thresholds.good and pa.candidates:
            candidates.append((0, -imp, VariationAnchor(
                anchor_id=f"va_{pa.ply_index}", ply_index=pa.ply_index, reason="better_was",
                note=f"played move lost {pa.loss_win_prob:.0f} win points; show the better line")))

    for seed in game.pgn_variations:
        candidates.append((1, -imp_by_ply.get(seed.parent_ply, 0.0), VariationAnchor(
            anchor_id=f"va_{seed.parent_ply}", ply_index=seed.parent_ply, reason="pgn_annotation",
            note="variation annotated in the source PGN")))

    # Tempting alternatives: a capture the engine rates clearly worse than the game move.
    for pa in analysis.plies:
        if pa.ply_index in challenge_plies:
            continue
        white = pa.side == "white"
        played_wp = pa.played_score.pov_win_prob(white)
        for cand in pa.candidates[1:]:
            if "x" in cand.san and played_wp - cand.score.pov_win_prob(white) >= 10.0:
                candidates.append((2, -imp_by_ply.get(pa.ply_index, 0.0), VariationAnchor(
                    anchor_id=f"va_{pa.ply_index}", ply_index=pa.ply_index, reason="tempting_alternative",
                    note=f"tempting {cand.san} fails; instructive contrast")))
                break

    # Teaching fallback: second candidate at the most important plies.
    for imp in sorted(importances, key=lambda x: x.score, reverse=True)[:6]:
        pa = analysis.plies[imp.ply_index]
        if pa.ply_index in challenge_plies or len(pa.candidates) < 2:
            continue
        candidates.append((3, -imp.score, VariationAnchor(
            anchor_id=f"va_{pa.ply_index}", ply_index=pa.ply_index, reason="teaching",
            note="show the main alternative at a key moment")))

    candidates.sort(key=lambda t: (t[0], t[1]))
    chosen: list[VariationAnchor] = []
    for _, _, anchor in candidates:
        if len(chosen) >= config.variation_count:
            break
        if any(a.ply_index == anchor.ply_index for a in chosen):
            continue
        if any(abs(a.ply_index - anchor.ply_index) < 4 for a in chosen):
            continue
        chosen.append(anchor)
    chosen.sort(key=lambda a: a.ply_index)
    return chosen
