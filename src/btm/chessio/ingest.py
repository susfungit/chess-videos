"""PGN ingestion and validation -> GameDoc.

The GameDoc is the single source of chess truth downstream: every ply is
replayed with python-chess, and every stored FEN/SAN comes from that replay,
never from the raw text.
"""
from __future__ import annotations

import hashlib
import io
import re
from typing import Optional

import chess
import chess.pgn

from btm.models import GameDoc, PlyRecord, Termination, VariationSeed


class IngestError(ValueError):
    """Invalid or ambiguous PGN input. Message includes location detail."""


def _count_games(pgn_text: str) -> int:
    stream = io.StringIO(pgn_text)
    n = 0
    while True:
        headers = chess.pgn.read_headers(stream)
        if headers is None:
            break
        n += 1
    return n


_CLOCK_RE = re.compile(r"\[%clk\s+(\d+):(\d+):(\d+(?:\.\d+)?)\]")


def _parse_clock(comment: str) -> Optional[float]:
    m = _CLOCK_RE.search(comment or "")
    if not m:
        return None
    h, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
    return h * 3600 + mins * 60 + secs


def _clean_comment(comment: str) -> Optional[str]:
    cleaned = re.sub(r"\[%[^\]]*\]", "", comment or "").strip()
    return cleaned or None


def _termination(board: chess.Board, result: str) -> Termination:
    if board.is_checkmate():
        return "checkmate"
    if board.is_stalemate():
        return "stalemate"
    if (
        board.is_insufficient_material()
        or board.can_claim_fifty_moves()
        or board.can_claim_threefold_repetition()
    ):
        return "draw"
    if result in ("1-0", "0-1"):
        return "resignation"  # decisive without a mate on the board
    if result == "1/2-1/2":
        return "draw"  # agreed
    return "unterminated"


def ingest(pgn_text: str, source_name: str = "<input>", game_index: Optional[int] = None) -> GameDoc:
    """Parse and fully validate one game from PGN text.

    game_index is required (0-based) when the input contains several games.
    """
    if not pgn_text.strip():
        raise IngestError(f"{source_name}: input is empty")

    n_games = _count_games(pgn_text)
    if n_games == 0:
        raise IngestError(f"{source_name}: no PGN game found in input")
    if n_games > 1 and game_index is None:
        raise IngestError(
            f"{source_name}: file contains {n_games} games; select one with --game-index"
        )
    index = game_index or 0
    if index >= n_games:
        raise IngestError(f"{source_name}: game index {index} out of range (file has {n_games})")

    stream = io.StringIO(pgn_text)
    game = None
    for _ in range(index + 1):
        game = chess.pgn.read_game(stream)
    if game is None:
        raise IngestError(f"{source_name}: failed to read game {index}")

    if game.errors:
        msgs = "; ".join(str(e) for e in game.errors)
        raise IngestError(f"{source_name}: PGN parse errors: {msgs}")

    headers = dict(game.headers)
    result = headers.get("Result", "*")

    board = game.board()  # honors a [FEN]/[SetUp] custom start
    setup_fen = board.fen()

    plies: list[PlyRecord] = []
    pgn_variations: list[VariationSeed] = []

    node = game
    ply_index = 0
    while node.variations:
        next_node = node.variation(0)
        move = next_node.move
        if move not in board.legal_moves:
            raise IngestError(
                f"{source_name}: illegal move at ply {ply_index} "
                f"(move {board.fullmove_number}, {'White' if board.turn else 'Black'}): "
                f"{move.uci()} from {board.fen()}"
            )

        # Sibling variations in the source PGN become seeds for the selector.
        for alt in node.variations[1:]:
            var_board = board.copy()
            san_moves: list[str] = []
            try:
                alt_node = alt
                while True:
                    san_moves.append(var_board.san(alt_node.move))
                    var_board.push(alt_node.move)
                    if not alt_node.variations:
                        break
                    alt_node = alt_node.variation(0)
            except (ValueError, AssertionError) as exc:
                raise IngestError(
                    f"{source_name}: illegal PGN variation at ply {ply_index}: {exc}"
                ) from exc
            pgn_variations.append(
                VariationSeed(parent_ply=ply_index, san_moves=san_moves, comment=_clean_comment(alt.comment))
            )

        san = board.san(move)
        fen_before = board.fen()
        side = "white" if board.turn == chess.WHITE else "black"
        fullmove = board.fullmove_number
        is_capture = board.is_capture(move)
        is_ep = board.is_en_passant(move)
        is_castle = board.is_castling(move)
        board.push(move)

        plies.append(
            PlyRecord(
                ply_index=ply_index,
                fullmove_number=fullmove,
                side=side,
                san=san,
                uci=move.uci(),
                fen_before=fen_before,
                fen_after=board.fen(),
                is_capture=is_capture,
                is_check=board.is_check(),
                is_mate=board.is_checkmate(),
                is_castle=is_castle,
                is_en_passant=is_ep,
                promotion=chess.piece_symbol(move.promotion) if move.promotion else None,
                comment=_clean_comment(next_node.comment),
                nags=sorted(next_node.nags),
                clock_seconds=_parse_clock(next_node.comment),
            )
        )
        node = next_node
        ply_index += 1

    if not plies:
        raise IngestError(f"{source_name}: game contains no moves")

    # Cross-check the terminal state against the declared result.
    if board.is_checkmate():
        winner = "1-0" if board.turn == chess.BLACK else "0-1"
        if result not in ("*", winner):
            raise IngestError(
                f"{source_name}: result header {result!r} contradicts checkmate on the board ({winner})"
            )
        result = winner
    if board.is_stalemate() and result in ("1-0", "0-1"):
        raise IngestError(f"{source_name}: result header {result!r} contradicts stalemate on the board")

    white = headers.get("White", "White")
    black = headers.get("Black", "Black")
    date = headers.get("Date", "").replace("?", "").strip(".")
    slug = re.sub(r"[^a-z0-9]+", "-", f"{white}-{black}-{date}".lower()).strip("-")[:60]

    return GameDoc(
        game_id=slug or "game",
        source_name=source_name,
        source_sha256=hashlib.sha256(pgn_text.encode()).hexdigest(),
        raw_pgn=pgn_text,
        headers=headers,
        setup_fen=setup_fen,
        plies=plies,
        result=result,
        termination=_termination(board, result),
        pgn_variations=pgn_variations,
    )
