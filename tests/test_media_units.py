"""Unit tests for the media layer that need no engine, network, or LLM."""
from btm.media.pronounce import expand_for_speech, spoken_san
from btm.media.subtitles import _split_lines, _ts


# ---------------------------------------------------------------- pronounce

def test_spoken_san_basic():
    assert spoken_san("Nf3") == "knight to f 3"
    assert spoken_san("Qxb7") == "queen takes b 7"
    assert spoken_san("Bxf7+") == "bishop takes f 7, check"
    assert spoken_san("Qh7#") == "queen to h 7, checkmate"
    assert spoken_san("O-O") == "castles kingside"
    assert spoken_san("O-O-O") == "castles queenside"
    assert spoken_san("O-O-O+") == "castles queenside, check"
    assert spoken_san("e8=Q") == "pawn to e 8, promoting to a queen"
    assert spoken_san("gxh8=N+") == "pawn takes h 8, promoting to a knight, check"
    assert spoken_san("Nbd7") == "knight to d 7"
    assert spoken_san("R1d2") == "rook to d 2"


def test_expand_for_speech():
    out = expand_for_speech("Morphy plays 12.O-O-O and the rook lands on d1.")
    assert "castles queenside" in out
    assert "12." not in out
    out2 = expand_for_speech("After Qxb7 Qb4+ the attack fades.")
    assert out2 == "After queen takes b 7 queen to b 4, check the attack fades."
    # Bare squares are left alone (they read naturally).
    out3 = expand_for_speech("The knight on d7 is pinned.")
    assert out3 == "The knight on d7 is pinned."


def test_expand_names():
    out = expand_for_speech("Count Isouard consulted.", {"Isouard": "Izooar"})
    assert "Izooar" in out and "Isouard" not in out


# ---------------------------------------------------------------- subtitles

def test_srt_timestamp():
    assert _ts(0, 30) == "00:00:00,000"
    assert _ts(30, 30) == "00:00:01,000"
    assert _ts(45, 30) == "00:00:01,500"
    assert _ts(30 * 3661, 30) == "01:01:01,000"


def test_split_lines_max_two():
    text = ("This is a rather long caption that would never fit on a single line "
            "of a subtitle track and must be wrapped carefully.")
    lines = _split_lines(text)
    assert 1 <= len(lines) <= 2
    assert lines[0].startswith("This is")
