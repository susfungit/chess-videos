import chess
import pytest

from btm.chessio import IngestError, ingest


def test_opera_shape(opera_game):
    g = opera_game
    assert len(g.plies) == 33
    assert g.position_count == 34
    assert g.result == "1-0"
    assert g.termination == "checkmate"
    assert g.plies[-1].san == "Rd8#"
    assert g.plies[-1].is_mate and g.plies[-1].is_check
    assert g.headers["White"].startswith("Morphy")


def test_opera_fen_chain(opera_game):
    board = chess.Board(opera_game.setup_fen)
    for ply in opera_game.plies:
        assert board.fen() == ply.fen_before
        move = chess.Move.from_uci(ply.uci)
        assert board.san(move) == ply.san
        board.push(move)
        assert board.fen() == ply.fen_after
    assert board.is_checkmate()


def test_opera_known_positions(opera_game):
    # Independent spot checks of reconstructed positions.
    after_castle = opera_game.plies[22]  # 12.O-O-O is ply index 22
    assert after_castle.san == "O-O-O"
    assert after_castle.is_castle
    board = chess.Board(after_castle.fen_after)
    assert board.piece_at(chess.C1).symbol() == "K"
    assert board.piece_at(chess.D1).symbol() == "R"
    final = chess.Board(opera_game.plies[-1].fen_after)
    assert final.piece_at(chess.D8).symbol() == "R"
    assert final.is_checkmate()


def test_stdin_equivalence(opera_pgn):
    a = ingest(opera_pgn, source_name="file")
    b = ingest(opera_pgn, source_name="stdin")
    assert a.plies == b.plies
    assert a.source_sha256 == b.source_sha256


def test_empty_input():
    with pytest.raises(IngestError, match="empty"):
        ingest("   \n ")


def test_illegal_move():
    with pytest.raises(IngestError):
        ingest('[Result "*"]\n\n1. e4 e4 2. Nf3 *')  # Black cannot play e4


def test_multi_game_requires_index():
    two = '[Result "*"]\n\n1. e4 *\n\n[Result "*"]\n\n1. d4 *\n'
    with pytest.raises(IngestError, match="--game-index"):
        ingest(two)
    g = ingest(two, game_index=1)
    assert g.plies[0].san == "d4"


def test_contradictory_result():
    pgn = '[Result "0-1"]\n\n1. f3 e5 2. g4 Qh4# 0-1'
    g = ingest(pgn)  # consistent: black mates
    assert g.termination == "checkmate"
    with pytest.raises(IngestError, match="contradicts"):
        ingest('[Result "1-0"]\n\n1. f3 e5 2. g4 Qh4# 1-0')


def test_custom_fen_black_to_move():
    pgn = (
        '[SetUp "1"]\n'
        '[FEN "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"]\n'
        '[Result "*"]\n\n1... c5 2. Nf3 *'
    )
    g = ingest(pgn)
    assert g.plies[0].side == "black"
    assert g.plies[0].san == "c5"
    assert g.plies[1].side == "white"
    assert g.termination == "unterminated"


def test_pgn_variations_collected():
    pgn = '[Result "*"]\n\n1. e4 e5 (1... c5 2. Nf3 d6) 2. Nf3 *'
    g = ingest(pgn)
    assert len(g.pgn_variations) == 1
    seed = g.pgn_variations[0]
    assert seed.parent_ply == 1
    assert seed.san_moves == ["c5", "Nf3", "d6"]


def test_en_passant():
    g = ingest('[Result "*"]\n\n1. e4 Nf6 2. e5 d5 3. exd6 exd6 *')
    ep = g.plies[4]
    assert ep.san == "exd6" and ep.is_en_passant and ep.is_capture


def test_underpromotion():
    g = ingest('[Result "*"]\n\n1. g4 h5 2. gxh5 g6 3. hxg6 Nf6 4. g7 e6 5. gxh8=N *')
    promo = g.plies[8]
    assert promo.promotion == "n" and promo.san.endswith("=N")
    assert promo.is_capture


def test_clock_and_comment_parsing():
    pgn = '[Result "*"]\n\n1. e4 {[%clk 0:03:00] a fine start} e5 *'
    g = ingest(pgn)
    assert g.plies[0].clock_seconds == 180.0
    assert g.plies[0].comment == "a fine start"
