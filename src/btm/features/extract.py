"""Deterministic position facts ("evidence") with witness squares.

Every fact is computed by python-chess board inspection on the position after
a given ply. Commentary may only claim what an evidence entry states, and the
verifier re-derives each entry from the board, so these functions are the
vocabulary of everything the narrator is allowed to say about the position.
"""
from __future__ import annotations

import chess

from btm.engine.analyze import material_balance
from btm.models import Evidence, EvidenceDoc, GameDoc

_PIECE_NAMES = {
    chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
    chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king",
}
_VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}


def _sq(square: int) -> str:
    return chess.square_name(square)


def _side(color: chess.Color) -> str:
    return "white" if color == chess.WHITE else "black"


class _Collector:
    def __init__(self, ply_index: int):
        self.ply = ply_index
        self.entries: list[Evidence] = []
        self._used: set[str] = set()

    def add(self, type_: str, slug: str, description: str, params: dict | None = None,
            witnesses: list[str] | None = None) -> None:
        eid = f"ev_p{self.ply}_{slug}"
        n, base = 2, eid
        while eid in self._used:
            eid, n = f"{base}{n}", n + 1
        self._used.add(eid)
        self.entries.append(
            Evidence(evidence_id=eid, ply_index=self.ply, type=type_, description=description,
                     params=params or {}, witness_squares=witnesses or [])
        )


def _event_facts(c: _Collector, before: chess.Board, after: chess.Board, move: chess.Move) -> None:
    mover = _side(before.turn)
    piece = before.piece_at(move.from_square)
    assert piece is not None
    piece_name = _PIECE_NAMES[piece.piece_type]

    if before.is_castling(move):
        wing = "kingside" if chess.square_file(move.to_square) > chess.square_file(move.from_square) else "queenside"
        rook_sq = next(
            s for s in after.pieces(chess.ROOK, piece.color)
            if before.piece_at(s) is None or before.piece_at(s).piece_type != chess.ROOK
        )
        c.add("castle", "castle", f"{mover} castles {wing}; king on {_sq(after.king(piece.color))}, rook on {_sq(rook_sq)}",
              {"side": mover, "wing": wing, "rook_square": _sq(rook_sq)},
              [_sq(after.king(piece.color)), _sq(rook_sq)])
    elif before.is_en_passant(move):
        victim_sq = move.to_square + (-8 if piece.color == chess.WHITE else 8)
        c.add("en_passant", "ep", f"{mover} captures en passant; the pawn on {_sq(victim_sq)} is removed",
              {"side": mover, "victim_square": _sq(victim_sq)}, [_sq(move.to_square), _sq(victim_sq)])
    elif before.is_capture(move):
        captured = before.piece_at(move.to_square)
        c.add("capture", "cap",
              f"{mover} {piece_name} captures the {_PIECE_NAMES[captured.piece_type]} on {_sq(move.to_square)}",
              {"side": mover, "piece": piece_name, "captured": _PIECE_NAMES[captured.piece_type],
               "square": _sq(move.to_square)},
              [_sq(move.from_square), _sq(move.to_square)])

    if move.promotion:
        c.add("promotion", "promo",
              f"{mover} pawn promotes to a {_PIECE_NAMES[move.promotion]} on {_sq(move.to_square)}",
              {"side": mover, "to_piece": _PIECE_NAMES[move.promotion]}, [_sq(move.to_square)])

    final_sq = move.to_square
    c.add("piece_on", f"on_{_sq(final_sq)}",
          f"the {mover} {_PIECE_NAMES[after.piece_at(final_sq).piece_type]} now stands on {_sq(final_sq)}",
          {"side": mover, "piece": _PIECE_NAMES[after.piece_at(final_sq).piece_type], "square": _sq(final_sq)},
          [_sq(final_sq)])

    if after.is_checkmate():
        c.add("mate", "mate", f"checkmate - the {_side(after.turn)} king on {_sq(after.king(after.turn))} has no escape",
              {"mated_side": _side(after.turn)}, [_sq(after.king(after.turn))])
    elif after.is_check():
        checkers = [_sq(s) for s in after.checkers()]
        c.add("check", "chk", f"{mover} gives check from {', '.join(checkers)}",
              {"side": mover}, checkers + [_sq(after.king(after.turn))])


def _attack_facts(c: _Collector, after: chess.Board, move: chess.Move) -> None:
    """What the moved piece attacks from its new square (geometric attacks)."""
    piece = after.piece_at(move.to_square)
    if piece is None:
        return
    mover = _side(piece.color)
    for target_sq in after.attacks(move.to_square):
        target = after.piece_at(target_sq)
        if target and target.color != piece.color and target.piece_type != chess.KING:
            c.add("attack", f"att_{_sq(target_sq)}",
                  f"the {mover} {_PIECE_NAMES[piece.piece_type]} on {_sq(move.to_square)} attacks the "
                  f"{_PIECE_NAMES[target.piece_type]} on {_sq(target_sq)}",
                  {"attacker": _PIECE_NAMES[piece.piece_type], "from": _sq(move.to_square),
                   "target": _PIECE_NAMES[target.piece_type], "square": _sq(target_sq), "side": mover},
                  [_sq(move.to_square), _sq(target_sq)])


_SLIDERS = (chess.BISHOP, chess.ROOK, chess.QUEEN)


def _value(piece: chess.Piece) -> int:
    return 100 if piece.piece_type == chess.KING else _VALUES.get(piece.piece_type, 0)


def _tactic_facts(c: _Collector, before: chess.Board, after: chess.Board, move: chess.Move) -> None:
    """Fork / skewer / discovered attack / defensive resource created by the
    move just played. All are geometric relationships (a capture may still be
    illegal because of pins etc.); params carry geometric=True to say so."""
    piece = after.piece_at(move.to_square)
    if piece is None:
        return
    mover = piece.color
    mover_name = _side(mover)

    # FORK: the moved piece attacks two or more valuable targets at once.
    targets = [
        (sq, t) for sq in after.attacks(move.to_square)
        if (t := after.piece_at(sq)) and t.color != mover
        and (t.piece_type == chess.KING or _VALUES.get(t.piece_type, 0) >= 3)
    ]
    if len(targets) >= 2:
        names = " and ".join(f"the {_PIECE_NAMES[t.piece_type]} on {_sq(sq)}" for sq, t in targets[:3])
        c.add("fork", f"fork_{_sq(move.to_square)}",
              f"the {mover_name} {_PIECE_NAMES[piece.piece_type]} on {_sq(move.to_square)} forks {names}",
              {"side": mover_name, "piece": _PIECE_NAMES[piece.piece_type],
               "square": _sq(move.to_square), "targets": " ".join(_sq(sq) for sq, _ in targets),
               "geometric": True},
              [_sq(move.to_square)] + [_sq(sq) for sq, _ in targets])

    # DISCOVERED ATTACK: moving away opened a line for another piece.
    for s in chess.SquareSet(after.occupied_co[mover]):
        p = after.piece_at(s)
        if p is None or p.piece_type not in _SLIDERS or s == move.to_square:
            continue
        for t_sq in after.attacks(s):
            t = after.piece_at(t_sq)
            if (t is None or t.color == mover
                    or (t.piece_type != chess.KING and _VALUES.get(t.piece_type, 0) < 3)):
                continue
            ray = chess.SquareSet.between(s, t_sq)
            if move.from_square in ray and move.to_square not in ray and t_sq not in before.attacks(s):
                c.add("discovered_attack", f"disc_{_sq(s)}",
                      f"moving the {_PIECE_NAMES[piece.piece_type]} uncovered an attack: the {mover_name} "
                      f"{_PIECE_NAMES[p.piece_type]} on {_sq(s)} now attacks the "
                      f"{_PIECE_NAMES[t.piece_type]} on {_sq(t_sq)}",
                      {"side": mover_name, "attacker_square": _sq(s), "target_square": _sq(t_sq),
                       "geometric": True},
                      [_sq(s), _sq(move.from_square), _sq(t_sq)])

    # SKEWER: a slider attacks a high-value piece with a lesser piece behind it.
    for s in chess.SquareSet(after.occupied_co[mover]):
        p = after.piece_at(s)
        if p is None or p.piece_type not in _SLIDERS:
            continue
        for t_sq in after.attacks(s):
            front = after.piece_at(t_sq)
            if front is None or front.color == mover or _value(front) < 5:
                continue
            df = (chess.square_file(t_sq) > chess.square_file(s)) - (chess.square_file(t_sq) < chess.square_file(s))
            dr = (chess.square_rank(t_sq) > chess.square_rank(s)) - (chess.square_rank(t_sq) < chess.square_rank(s))
            f, r = chess.square_file(t_sq) + df, chess.square_rank(t_sq) + dr
            while 0 <= f <= 7 and 0 <= r <= 7:
                behind_sq = chess.square(f, r)
                behind = after.piece_at(behind_sq)
                if behind is not None:
                    if (behind.color != mover and 3 <= _value(behind) < _value(front)):
                        c.add("skewer", f"skw_{_sq(s)}",
                              f"the {mover_name} {_PIECE_NAMES[p.piece_type]} on {_sq(s)} skewers the "
                              f"{_PIECE_NAMES[front.piece_type]} on {_sq(t_sq)} against the "
                              f"{_PIECE_NAMES[behind.piece_type]} on {_sq(behind_sq)}",
                              {"side": mover_name, "attacker_square": _sq(s),
                               "front_square": _sq(t_sq), "behind_square": _sq(behind_sq),
                               "geometric": True},
                              [_sq(s), _sq(t_sq), _sq(behind_sq)])
                    break
                f += df
                r += dr

    # DEFENSIVE RESOURCE: the moved piece now protects a friendly piece under attack.
    defended = 0
    for sq in after.attacks(move.to_square):
        t = after.piece_at(sq)
        if t and t.color == mover and t.piece_type != chess.KING and after.attackers(not mover, sq):
            c.add("defense", f"def_{_sq(sq)}",
                  f"the {mover_name} {_PIECE_NAMES[piece.piece_type]} on {_sq(move.to_square)} "
                  f"defends the attacked {_PIECE_NAMES[t.piece_type]} on {_sq(sq)}",
                  {"side": mover_name, "defender_square": _sq(move.to_square),
                   "defended_square": _sq(sq)},
                  [_sq(move.to_square), _sq(sq)])
            defended += 1
            if defended >= 2:
                break


def _pin_facts(c: _Collector, board: chess.Board) -> None:
    for color in (chess.WHITE, chess.BLACK):
        king_sq = board.king(color)
        if king_sq is None:
            continue
        for sq in chess.SquareSet(board.occupied_co[color]):
            piece = board.piece_at(sq)
            if piece.piece_type == chess.KING or not board.is_pinned(color, sq):
                continue
            ray = board.pin(color, sq)
            attacker_sq = next(
                (a for a in ray if (p := board.piece_at(a)) and p.color != color
                 and p.piece_type in (chess.BISHOP, chess.ROOK, chess.QUEEN)),
                None,
            )
            witnesses = [_sq(sq), _sq(king_sq)] + ([_sq(attacker_sq)] if attacker_sq is not None else [])
            attacker_txt = (
                f" by the {_PIECE_NAMES[board.piece_at(attacker_sq).piece_type]} on {_sq(attacker_sq)}"
                if attacker_sq is not None else ""
            )
            c.add("pin", f"pin_{_sq(sq)}",
                  f"the {_side(color)} {_PIECE_NAMES[piece.piece_type]} on {_sq(sq)} is pinned to its king{attacker_txt}",
                  {"side": _side(color), "piece": _PIECE_NAMES[piece.piece_type], "square": _sq(sq)},
                  witnesses)


def _hanging_facts(c: _Collector, board: chess.Board) -> None:
    for color in (chess.WHITE, chess.BLACK):
        for sq in chess.SquareSet(board.occupied_co[color]):
            piece = board.piece_at(sq)
            if piece.piece_type == chess.KING:
                continue
            attackers = board.attackers(not color, sq)
            if attackers and not board.attackers(color, sq):
                c.add("hanging", f"hang_{_sq(sq)}",
                      f"the {_side(color)} {_PIECE_NAMES[piece.piece_type]} on {_sq(sq)} is attacked and undefended",
                      {"side": _side(color), "piece": _PIECE_NAMES[piece.piece_type], "square": _sq(sq)},
                      [_sq(sq)] + [_sq(a) for a in attackers])


def _file_facts(c: _Collector, board: chess.Board) -> None:
    for file_idx in range(8):
        file_mask = chess.BB_FILES[file_idx]
        pawns = (board.pieces_mask(chess.PAWN, chess.WHITE) | board.pieces_mask(chess.PAWN, chess.BLACK)) & file_mask
        if pawns:
            continue
        file_name = "abcdefgh"[file_idx]
        c.add("open_file", f"open_{file_name}", f"the {file_name}-file has no pawns (open file)",
              {"file": file_name}, [])
        for color in (chess.WHITE, chess.BLACK):
            for sq in chess.SquareSet(
                (board.pieces_mask(chess.ROOK, color) | board.pieces_mask(chess.QUEEN, color)) & file_mask
            ):
                c.add("rook_on_open_file", f"rof_{_sq(sq)}",
                      f"the {_side(color)} {_PIECE_NAMES[board.piece_at(sq).piece_type]} on {_sq(sq)} "
                      f"stands on the open {file_name}-file",
                      {"side": _side(color), "file": file_name, "square": _sq(sq)}, [_sq(sq)])


def _pawn_facts(c: _Collector, board: chess.Board) -> None:
    for color in (chess.WHITE, chess.BLACK):
        own = board.pieces(chess.PAWN, color)
        opp = board.pieces(chess.PAWN, not color)
        for sq in own:
            f = chess.square_file(sq)
            r = chess.square_rank(sq)
            ahead = range(r + 1, 8) if color == chess.WHITE else range(r - 1, -1, -1)
            blockers = any(
                chess.square(ff, rr) in opp
                for rr in ahead for ff in (f - 1, f, f + 1) if 0 <= ff <= 8 - 1
            )
            if not blockers:
                c.add("passed_pawn", f"pass_{_sq(sq)}",
                      f"the {_side(color)} pawn on {_sq(sq)} is passed (no enemy pawn can stop it)",
                      {"side": _side(color), "square": _sq(sq)}, [_sq(sq)])
            neighbors = any(
                chess.square_file(p) in (f - 1, f + 1) for p in own
            )
            if not neighbors:
                c.add("isolated_pawn", f"iso_{_sq(sq)}",
                      f"the {_side(color)} pawn on {_sq(sq)} is isolated",
                      {"side": _side(color), "square": _sq(sq)}, [_sq(sq)])
        for f in range(8):
            file_pawns = [s for s in own if chess.square_file(s) == f]
            if len(file_pawns) > 1:
                c.add("doubled_pawn", f"dbl_{_side(color)[0]}{'abcdefgh'[f]}",
                      f"{_side(color)} has doubled pawns on the {'abcdefgh'[f]}-file",
                      {"side": _side(color), "file": "abcdefgh"[f]},
                      [_sq(s) for s in file_pawns])


_BACK_RANK_MINORS = {
    chess.WHITE: [chess.B1, chess.C1, chess.F1, chess.G1, chess.D1],
    chess.BLACK: [chess.B8, chess.C8, chess.F8, chess.G8, chess.D8],
}


def _development_facts(c: _Collector, board: chess.Board) -> None:
    for color in (chess.WHITE, chess.BLACK):
        home = _BACK_RANK_MINORS[color]
        developed = 0
        for sq in home[:4]:  # minor-piece home squares
            p = board.piece_at(sq)
            if p is None or p.color != color or p.piece_type not in (chess.KNIGHT, chess.BISHOP):
                developed += 1
        castled = board.king(color) not in (chess.E1, chess.E8) and not board.has_castling_rights(color)
        c.add("development", f"dev_{_side(color)[0]}",
              f"{_side(color)} has developed {developed} of 4 minor pieces"
              + ("; king already castled or moved" if castled else ""),
              {"side": _side(color), "developed_minors": developed, "castled_or_moved": castled}, [])
        if board.has_castling_rights(color):
            k = board.has_kingside_castling_rights(color)
            q = board.has_queenside_castling_rights(color)
            wings = " and ".join(w for w, ok in (("kingside", k), ("queenside", q)) if ok)
            c.add("castling_rights", f"cr_{_side(color)[0]}",
                  f"{_side(color)} can still castle {wings}", {"side": _side(color)}, [])
        elif board.king(color) in (chess.E1, chess.E8):
            c.add("castling_rights", f"cr_{_side(color)[0]}",
                  f"{_side(color)} has lost the right to castle and the king is still in the center",
                  {"side": _side(color), "stuck_in_center": True}, [_sq(board.king(color))])


def _king_exposure(c: _Collector, board: chess.Board) -> None:
    for color in (chess.WHITE, chess.BLACK):
        king_sq = board.king(color)
        if king_sq is None:
            continue
        zone = chess.SquareSet(chess.BB_KING_ATTACKS[king_sq]) | {king_sq}
        attacked = [s for s in zone if board.attackers(not color, s)]
        if len(attacked) >= 2:
            c.add("king_exposure", f"kx_{_side(color)[0]}",
                  f"{len(attacked)} squares around the {_side(color)} king on {_sq(king_sq)} are attacked",
                  {"side": _side(color), "attacked_zone_squares": len(attacked)},
                  [_sq(s) for s in attacked])


def _mate_threat(c: _Collector, board: chess.Board) -> None:
    """Does the side that just moved threaten mate in one (if it could move again)?"""
    if board.is_game_over() or board.is_check():
        return
    probe = board.copy()
    probe.push(chess.Move.null())
    for mv in list(probe.legal_moves):
        san = probe.san(mv)
        probe.push(mv)
        if probe.is_checkmate():
            c.add("mate_threat", "matethreat",
                  f"{_side(not board.turn)} threatens checkmate in one with {san}",
                  {"side": _side(not board.turn), "mating_move": mv.uci()},
                  [_sq(mv.to_square)])
            probe.pop()
            return
        probe.pop()


def _phase(c: _Collector, board: chess.Board, ply_index: int) -> None:
    npm = sum(
        _VALUES[pt] * (len(board.pieces(pt, chess.WHITE)) + len(board.pieces(pt, chess.BLACK)))
        for pt in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)
    )
    queens = len(board.pieces(chess.QUEEN, chess.WHITE)) + len(board.pieces(chess.QUEEN, chess.BLACK))
    if npm <= 26 or queens == 0:
        phase = "endgame"
    elif ply_index < 16:
        phase = "opening"
    else:
        phase = "middlegame"
    c.add("phase", "phase", f"game phase: {phase}", {"phase": phase}, [])


def _material(c: _Collector, board: chess.Board) -> None:
    bal = material_balance(board)
    counts = {}
    for color in (chess.WHITE, chess.BLACK):
        for pt in (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN):
            counts[f"{_side(color)}_{_PIECE_NAMES[pt]}s"] = len(board.pieces(pt, color))
    lead = "equal material" if bal == 0 else (
        f"{'white' if bal > 0 else 'black'} is up {abs(bal)} point{'s' if abs(bal) != 1 else ''} of material"
    )
    c.add("material", "mat", lead, {"balance_white_pov": bal, **counts}, [])


def _forced(c: _Collector, board: chess.Board) -> None:
    if not board.is_game_over() and board.legal_moves.count() == 1:
        only = next(iter(board.legal_moves))
        c.add("forced_move", "forced",
              f"{_side(board.turn)} has exactly one legal move: {board.san(only)}",
              {"side": _side(board.turn), "move": only.uci()}, [_sq(only.to_square)])


def extract_evidence(game: GameDoc) -> EvidenceDoc:
    entries: list[Evidence] = []
    board = chess.Board(game.setup_fen)
    for ply in game.plies:
        before = board.copy()
        move = chess.Move.from_uci(ply.uci)
        board.push(move)
        c = _Collector(ply.ply_index)
        _event_facts(c, before, board, move)
        _attack_facts(c, board, move)
        _tactic_facts(c, before, board, move)
        _pin_facts(c, board)
        _hanging_facts(c, board)
        _file_facts(c, board)
        _pawn_facts(c, board)
        _development_facts(c, board)
        _king_exposure(c, board)
        _mate_threat(c, board)
        _material(c, board)
        _forced(c, board)
        _phase(c, board, ply.ply_index)
        entries.extend(c.entries)
    return EvidenceDoc(game_id=game.game_id, entries=entries)
