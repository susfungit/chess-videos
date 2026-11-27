"""Build and verify the alternative lines chosen by the moment selector.

Every line is replayed move-by-move from its exact parent position; anything
illegal is a hard error, never silently repaired. Each line records the
mainline position the presentation must restore afterwards.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import chess

from btm.config import EngineConfig
from btm.engine import EngineSession
from btm.models import (
    AnalysisDoc,
    GameDoc,
    MomentsDoc,
    Score,
    VariationLine,
    VariationMove,
    VariationsDoc,
)

_MAX_PLIES = 6
_MIN_PLIES = 2


class VariationError(ValueError):
    pass


def _move_label(game: GameDoc, anchor_ply: int, first_san: str) -> str:
    ply = game.plies[anchor_ply]
    number = f"{ply.fullmove_number}." if ply.side == "white" else f"{ply.fullmove_number}..."
    return f"What if {number}{first_san}?"


def _replay(parent_fen: str, uci_moves: list[str]) -> list[VariationMove]:
    board = chess.Board(parent_fen)
    out: list[VariationMove] = []
    for uci in uci_moves:
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            raise VariationError(f"illegal variation move {uci} at {board.fen()}")
        san = board.san(move)
        board.push(move)
        out.append(VariationMove(san=san, uci=uci, fen_after=board.fen()))
    return out


def _trim(moves: list[str], parent_fen: str) -> list[str]:
    """Keep the line short and stop immediately after a mate."""
    board = chess.Board(parent_fen)
    kept: list[str] = []
    for uci in moves[:_MAX_PLIES]:
        board.push(chess.Move.from_uci(uci))
        kept.append(uci)
        if board.is_checkmate():
            break
    return kept


def _end_eval(eng: EngineSession, parent_fen: str, moves: list[VariationMove]) -> Score:
    board = chess.Board(moves[-1].fen_after if moves else parent_fen)
    if board.is_checkmate():
        return Score(mate=0, mated_side="white" if board.turn == chess.WHITE else "black")
    if board.is_game_over():
        return Score(cp=0)
    found = eng.search(board, multipv=1)
    if not found:
        raise VariationError(f"engine returned no evaluation for {board.fen()}")
    return found[0].score


def select_variations(
    game: GameDoc,
    analysis: AnalysisDoc,
    moments: MomentsDoc,
    engine_cfg: EngineConfig,
    cache_dir: Optional[Path] = None,
) -> VariationsDoc:
    lines: list[VariationLine] = []
    with EngineSession(engine_cfg, cache_dir) as eng:
        for anchor in moments.variation_anchors:
            pa = analysis.plies[anchor.ply_index]
            ply = game.plies[anchor.ply_index]
            parent_fen = ply.fen_before
            white = pa.side == "white"

            uci_moves: Optional[list[str]] = None
            if anchor.reason == "better_was":
                uci_moves = list(pa.candidates[0].pv_uci)
            elif anchor.reason == "pgn_annotation":
                seed = next(s for s in game.pgn_variations if s.parent_ply == anchor.ply_index)
                board = chess.Board(parent_fen)
                uci_moves = []
                for san in seed.san_moves:
                    move = board.parse_san(san)
                    uci_moves.append(move.uci())
                    board.push(move)
            elif anchor.reason == "tempting_alternative":
                played_wp = pa.played_score.pov_win_prob(white)
                tempting = next(
                    (c for c in pa.candidates[1:]
                     if "x" in c.san and played_wp - c.score.pov_win_prob(white) >= 10.0),
                    None,
                )
                if tempting is not None:
                    uci_moves = list(tempting.pv_uci)
            else:  # teaching
                if len(pa.candidates) >= 2:
                    alt = pa.candidates[1] if pa.candidates[0].uci == ply.uci else pa.candidates[0]
                    uci_moves = list(alt.pv_uci)

            if not uci_moves:
                continue
            uci_moves = _trim(uci_moves, parent_fen)
            if len(uci_moves) < _MIN_PLIES:
                # A one-move line teaches nothing visual; extend with the engine reply.
                board = chess.Board(parent_fen)
                board.push(chess.Move.from_uci(uci_moves[0]))
                if not board.is_game_over():
                    reply = eng.search(board, multipv=1)
                    if reply:
                        uci_moves.append(reply[0].uci)
            moves = _replay(parent_fen, uci_moves)
            if len(moves) < _MIN_PLIES and not chess.Board(moves[-1].fen_after).is_game_over():
                continue

            eval_end = _end_eval(eng, parent_fen, moves)
            lines.append(
                VariationLine(
                    variation_id=f"var_{anchor.ply_index}",
                    anchor_ply=anchor.ply_index,
                    parent_fen=parent_fen,
                    purpose=anchor.reason,
                    label=_move_label(game, anchor.ply_index, moves[0].san),
                    moves=moves,
                    eval_end=eval_end,
                    eval_mainline=pa.played_score,
                    depth=engine_cfg.depth,
                    restore_fen=ply.fen_before,
                    # Phase 3: a line of 2+ moves diverging from the game is a
                    # candidate for split-screen; the Variation Explorer agent
                    # refines this choice when enabled.
                    split_screen=len(moves) >= 2,
                    comparison_note=f"line {eval_end.display()} vs game {pa.played_score.display()}",
                )
            )
    return VariationsDoc(game_id=game.game_id, lines=lines)
