"""Integration tests that exercise the real Stockfish binary at low depth."""
import shutil

import pytest

from btm.chessio import ingest
from btm.config import ClassificationThresholds, EngineConfig, ProductionConfig
from btm.engine import analyze_game
from btm.features import extract_evidence
from btm.moments import score_moments
from btm.variations import select_variations

pytestmark = pytest.mark.skipif(shutil.which("stockfish") is None, reason="stockfish not installed")

FAST = EngineConfig(depth=10, recheck_depth=12, multipv=3)
TH = ClassificationThresholds()


@pytest.fixture(scope="module")
def mini_analysis():
    # Scholar's mate: a short decisive game with a known blunder.
    pgn = '[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0'
    game = ingest(pgn, source_name="scholars.pgn")
    analysis = analyze_game(game, FAST, TH)
    return game, analysis


def test_mini_analysis_shape(mini_analysis):
    game, analysis = mini_analysis
    assert len(analysis.plies) == len(game.plies) == 7
    assert analysis.final_is_checkmate
    final = analysis.plies[-1]
    # The mating move scores as mate for white.
    assert final.played_score.mate == 1
    assert final.eval_after.mate == 0 and final.eval_after.mated_side == "black"


def test_blunder_detected(mini_analysis):
    _, analysis = mini_analysis
    nf6 = analysis.plies[5]  # 3...Nf6 allows mate in one
    assert nf6.classification == "blunder"
    assert nf6.loss_win_prob > 25


def test_evals_are_white_pov(mini_analysis):
    _, analysis = mini_analysis
    # After 3...Nf6?? white is mating: eval_after of ply 5 must favor white.
    assert analysis.plies[5].eval_after.mate is not None and analysis.plies[5].eval_after.mate > 0


def test_moments_and_challenge(mini_analysis):
    game, analysis = mini_analysis
    evidence = extract_evidence(game)
    config = ProductionConfig(engine=FAST)
    moments = score_moments(game, analysis, evidence, config)
    assert len(moments.importances) == 7
    # The mate (ply 6) must rank among the key moments.
    assert 6 in moments.key_moments
    assert all(0.0 <= i.score <= 1.0 for i in moments.importances)


def test_variations_legal_and_restorable(mini_analysis):
    import chess

    game, analysis = mini_analysis
    evidence = extract_evidence(game)
    config = ProductionConfig(engine=FAST, variation_count=2)
    moments = score_moments(game, analysis, evidence, config)
    variations = select_variations(game, analysis, moments, FAST)
    for line in variations.lines:
        board = chess.Board(line.parent_fen)
        assert board.fen() == game.plies[line.anchor_ply].fen_before
        for mv in line.moves:
            move = chess.Move.from_uci(mv.uci)
            assert move in board.legal_moves
            board.push(move)
            assert board.fen() == mv.fen_after
        assert line.restore_fen == game.plies[line.anchor_ply].fen_before


def test_forced_move_classification(opera_game):
    # The Opera finale from a custom FEN: after 16.Qb8+ black's only move is Nxb8.
    fen = opera_game.plies[30].fen_before  # position before 16.Qb8+
    pgn = f'[SetUp "1"]\n[FEN "{fen}"]\n[Result "1-0"]\n\n16. Qb8+ Nxb8 17. Rd8# 1-0'
    game = ingest(pgn, source_name="finale.pgn")
    analysis = analyze_game(game, FAST, TH)
    assert [p.san for p in game.plies] == ["Qb8+", "Nxb8", "Rd8#"]
    nxb8 = analysis.plies[1]
    assert nxb8.forced and nxb8.classification == "forced"
    # The queen sacrifice holds its evaluation and gives up material: sacrifice tag.
    qb8 = analysis.plies[0]
    assert qb8.played_score.mate is not None and qb8.played_score.mate > 0
    assert "tactical_sacrifice" in qb8.tags
    assert analysis.plies[2].eval_after.mated_side == "black"
