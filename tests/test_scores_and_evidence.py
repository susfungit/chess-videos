import chess
import pytest

from btm.features import extract_evidence
from btm.models import Score, win_prob_loss


# ---------------------------------------------------------------- Score math

def test_winprob_symmetry():
    assert Score(cp=0).white_win_prob() == pytest.approx(50.0)
    up, down = Score(cp=200), Score(cp=-200)
    assert up.white_win_prob() + down.white_win_prob() == pytest.approx(100.0)
    assert up.white_win_prob() > 65


def test_winprob_mate():
    assert Score(mate=3).white_win_prob() == 100.0
    assert Score(mate=-2).white_win_prob() == 0.0
    assert Score(mate=0, mated_side="black").white_win_prob() == 100.0
    assert Score(mate=0, mated_side="white").white_win_prob() == 0.0


def test_score_validation():
    with pytest.raises(ValueError):
        Score()
    with pytest.raises(ValueError):
        Score(cp=10, mate=2)
    with pytest.raises(ValueError):
        Score(mate=0)  # needs mated_side


def test_pov_and_loss():
    best, played = Score(cp=100), Score(cp=-50)
    # White mover: loses winning chances.
    assert win_prob_loss(best, played, white_to_move=True) > 0
    # Black mover: a drop in white's eval is a gain for black, so no loss.
    assert win_prob_loss(best, played, white_to_move=False) == 0.0


def test_display():
    assert Score(cp=123).display() == "+1.23"
    assert Score(cp=-50).display() == "-0.50"
    assert Score(mate=4).display() == "#4"
    assert Score(mate=-2).display() == "#-2"


# ---------------------------------------------------------------- Evidence

def _ev(doc, ply, type_):
    return [e for e in doc.for_ply(ply) if e.type == type_]


def test_opera_evidence(opera_game):
    doc = extract_evidence(opera_game)

    # 11.Bxb5+ (ply 20): capture + check
    assert _ev(doc, 20, "capture"), "Bxb5 capture fact missing"
    assert _ev(doc, 20, "check"), "Bxb5+ check fact missing"

    # After 11...Nbd7 (ply 21): the d7 knight is pinned by the b5 bishop
    pins = _ev(doc, 21, "pin")
    assert any(e.params.get("square") == "d7" and e.params.get("side") == "black" for e in pins)

    # 12.O-O-O (ply 22): queenside castle with rook on d1
    castles = _ev(doc, 22, "castle")
    assert castles and castles[0].params["wing"] == "queenside"
    assert castles[0].params["rook_square"] == "d1"

    # Final ply (32): checkmate fact for black
    mates = _ev(doc, 32, "mate")
    assert mates and mates[0].params["mated_side"] == "black"

    # 16.Qb8+ (ply 30): black has exactly one legal reply
    assert _ev(doc, 30, "forced_move"), "forced move after Qb8+ missing"

    # Every evidence id unique
    ids = [e.evidence_id for e in doc.entries]
    assert len(ids) == len(set(ids))


def test_evidence_witnesses_are_squares(opera_game):
    doc = extract_evidence(opera_game)
    for e in doc.entries:
        for w in e.witness_squares:
            assert w in chess.SQUARE_NAMES, f"{e.evidence_id}: bad witness {w}"


def test_open_file_fact(opera_game):
    # After 5...dxe5 (ply 9) the d-file has no pawns.
    doc = extract_evidence(opera_game)
    opens = _ev(doc, 9, "open_file")
    assert any(e.params.get("file") == "d" for e in opens)
