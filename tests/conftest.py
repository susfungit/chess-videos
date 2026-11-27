import sys
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

OPERA_PGN = (PROJECT / "fixtures" / "opera.pgn").read_text()


@pytest.fixture(scope="session")
def opera_pgn() -> str:
    return OPERA_PGN


@pytest.fixture(scope="session")
def opera_game():
    from btm.chessio import ingest

    return ingest(OPERA_PGN, source_name="opera.pgn")
