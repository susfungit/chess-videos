"""Spoken forms for chess notation and names.

Narration text may contain SAN (with or without move numbers); this module
expands it into natural speech before synthesis: "12.O-O-O" -> "castles
queenside", "Qxb7+" -> "queen takes b 7, check". Display text keeps SAN.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_PIECE = {"K": "king", "Q": "queen", "R": "rook", "B": "bishop", "N": "knight"}

# SAN with an optional leading move number ("12." / "6...").
_SAN_TOKEN = re.compile(
    r"(?:\b\d{1,3}\s*\.(?:\s*\.\.)?\s*)?"
    r"\b(O-O-O|O-O|[KQRBN][a-h1-8]?(x?)[a-h][1-8](?:=[QRBN])?[+#]?"
    r"|[a-h]x[a-h][1-8](?:=[QRBN])?[+#]?|[a-h][18]=[QRBN][+#]?)(?![\w-])"
)


def spoken_square(sq: str) -> str:
    return f"{sq[0]} {sq[1]}"


def spoken_san(san: str) -> str:
    suffix = ""
    if san.endswith("#"):
        suffix = ", checkmate"
        san = san[:-1]
    elif san.endswith("+"):
        suffix = ", check"
        san = san[:-1]

    if san == "O-O":
        return "castles kingside" + suffix
    if san == "O-O-O":
        return "castles queenside" + suffix

    promo = ""
    m = re.search(r"=([QRBN])$", san)
    if m:
        promo = f", promoting to a {_PIECE[m.group(1)]}"
        san = san[:-2]

    dest = san[-2:]
    body = san[:-2]
    capture = "x" in body
    body = body.replace("x", "")

    if body and body[0] in _PIECE:
        piece = _PIECE[body[0]]
    else:
        piece = "pawn"

    verb = "takes" if capture else "to"
    return f"{piece} {verb} {spoken_square(dest)}{promo}{suffix}"


def load_name_dictionary(path: Path | None) -> dict[str, str]:
    if path is None or not Path(path).exists():
        return {}
    return json.loads(Path(path).read_text())


def expand_for_speech(text: str, names: dict[str, str] | None = None) -> str:
    """Expand SAN tokens and apply name pronunciations."""

    def repl(m: re.Match) -> str:
        return spoken_san(m.group(1))

    out = _SAN_TOKEN.sub(repl, text)
    for name, spoken in (names or {}).items():
        out = re.sub(rf"\b{re.escape(name)}\b", spoken, out)
    # Tidy doubled punctuation introduced by suffix expansion ("checkmate!." etc.)
    out = re.sub(r"\s+", " ", out).strip()
    return out
