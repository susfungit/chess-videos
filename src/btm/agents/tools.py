"""Shared chess tools for investigative agents (Phase 3).

One registry instance per production run. Every call is validated, budgeted,
traced, and returns a JSON-safe dict. Chess truth comes from python-chess and
the shared cached Stockfish session - agents consume results, never compute
chess themselves. Geometric attacks are always labelled as such.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, Optional

import chess

from btm.config import AgentBudget, EngineConfig
from btm.engine import EngineSession
from btm.engine.analyze import material_balance
from btm.models import AnalysisDoc, EvidenceDoc, GameDoc, VariationsDoc

_PIECE_NAMES = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
                chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king"}


def _sq(s: int) -> str:
    return chess.square_name(s)


def _board(fen: str) -> chess.Board:
    try:
        return chess.Board(fen)
    except ValueError as exc:
        raise ToolError(f"invalid FEN: {exc}") from exc


class ToolError(ValueError):
    pass


class ToolRegistry:
    def __init__(self, game: GameDoc, analysis: AnalysisDoc, evidence: EvidenceDoc,
                 variations: VariationsDoc, engine_cfg: EngineConfig,
                 budget: AgentBudget, cache_dir: Optional[Path] = None):
        self.game = game
        self.analysis = analysis
        self.evidence = evidence
        self.variations = variations
        self.budget = budget
        self._engine_cfg = engine_cfg
        self._cache_dir = cache_dir
        self._engine: Optional[EngineSession] = None
        self.trace: list[dict] = []
        self.tool_calls = 0
        self.engine_searches = 0
        self._tools: dict[str, Callable[..., dict]] = {
            "get_position": self.get_position,
            "get_position_history": self.get_position_history,
            "get_position_evaluation": self.get_position_evaluation,
            "get_candidate_moves": self.get_candidate_moves,
            "get_legal_moves": self.get_legal_moves,
            "analyze_position": self.analyze_position,
            "analyze_candidate_move": self.analyze_candidate_move,
            "get_principal_variation": self.get_principal_variation,
            "validate_variation": self.validate_variation,
            "compare_variations": self.compare_variations,
            "compare_positions": self.compare_positions,
            "get_square_control": self.get_square_control,
            "get_piece_mobility": self.get_piece_mobility,
            "get_defensive_relationships": self.get_defensive_relationships,
            "analyze_king_safety": self.analyze_king_safety,
            "analyze_pawn_structure": self.analyze_pawn_structure,
            "analyze_piece_coordination": self.analyze_piece_coordination,
            "identify_tactical_patterns": self.identify_tactical_patterns,
            "identify_defensive_resources": self.identify_defensive_resources,
            "find_forced_mate": self.find_forced_mate,
        }

    # ------------------------------------------------------------- lifecycle
    def close(self) -> None:
        if self._engine is not None:
            self._engine.__exit__(None, None, None)
            self._engine = None

    def _engine_session(self) -> EngineSession:
        if self._engine is None:
            self._engine = EngineSession(self._engine_cfg, self._cache_dir).__enter__()
        return self._engine

    def _spend_engine(self) -> None:
        if self.engine_searches >= self.budget.max_engine_searches:
            raise ToolError("engine budget exhausted for this investigation")
        self.engine_searches += 1

    # ------------------------------------------------------------- dispatch
    def call(self, name: str, args: dict) -> dict:
        if self.tool_calls >= self.budget.max_tool_calls:
            return {"error": "tool-call budget exhausted; produce your final answer "
                             "from the evidence you already have"}
        self.tool_calls += 1
        t0 = time.time()
        try:
            fn = self._tools.get(name)
            if fn is None:
                result = {"error": f"unknown tool {name}; available: {sorted(self._tools)}"}
            else:
                result = fn(**{k: v for k, v in (args or {}).items()})
        except ToolError as exc:
            result = {"error": str(exc)}
        except TypeError as exc:
            result = {"error": f"bad arguments for {name}: {exc}"}
        self.trace.append({"tool": name, "args": args, "ok": "error" not in result,
                           "seconds": round(time.time() - t0, 3)})
        return result

    def specs(self) -> str:
        """Compact tool documentation for agent prompts."""
        return """Available tools (call with exact argument names):
- get_position(ply_index): FEN/move/side/eval at a mainline half-move (0-based)
- get_position_history(ply_index, count=6): the moves leading up to a position
- get_position_evaluation(ply_index): evals before/after, loss, classification
- get_candidate_moves(ply_index): engine's top candidates with lines
- get_legal_moves(fen): all legal moves
- analyze_position(fen): fresh engine search of any verified position (budgeted)
- analyze_candidate_move(fen, uci): engine score of one specific move (budgeted)
- get_principal_variation(fen): engine best line from a position (budgeted)
- validate_variation(fen, uci_moves): legality check + end evaluation (budgeted)
- compare_variations(fen, line_a, line_b): two lines' outcomes side by side (budgeted)
- compare_positions(ply_a, ply_b): material/pawn/eval differences between two mainline positions
- get_square_control(fen, square=null): attacker counts per side (geometric, NOT proof of safety)
- get_piece_mobility(fen, square): where a piece attacks vs may legally move
- get_defensive_relationships(fen, square=null): who defends whom
- analyze_king_safety(fen, side)
- analyze_pawn_structure(fen)
- analyze_piece_coordination(fen, side)
- identify_tactical_patterns(ply_index): verified fork/pin/skewer/etc facts at a half-move
- identify_defensive_resources(ply_index)
- find_forced_mate(fen): is there a forced mate here (budgeted)"""

    # ------------------------------------------------------------- game data
    def _ply(self, ply_index) -> int:
        i = int(ply_index)
        if not 0 <= i < len(self.game.plies):
            raise ToolError(f"ply_index {i} out of range 0..{len(self.game.plies) - 1}")
        return i

    def get_position(self, ply_index) -> dict:
        i = self._ply(ply_index)
        p, a = self.game.plies[i], self.analysis.plies[i]
        return {"ply_index": i, "move_number": p.fullmove_number, "side": p.side,
                "san": p.san, "uci": p.uci, "fen_before": p.fen_before,
                "fen_after": p.fen_after, "eval_after": a.eval_after.display(),
                "white_win_prob_after": round(a.eval_after.white_win_prob(), 1)}

    def get_position_history(self, ply_index, count=6) -> dict:
        i = self._ply(ply_index)
        start = max(0, i - int(count) + 1)
        return {"moves": [{"ply_index": j, "san": self.game.plies[j].san,
                           "side": self.game.plies[j].side,
                           "eval_after": self.analysis.plies[j].eval_after.display()}
                          for j in range(start, i + 1)]}

    def get_position_evaluation(self, ply_index) -> dict:
        i = self._ply(ply_index)
        a = self.analysis.plies[i]
        return {"ply_index": i, "san": self.game.plies[i].san,
                "eval_before": a.eval_before.display(), "eval_after": a.eval_after.display(),
                "played_score": a.played_score.display(),
                "loss_win_prob": a.loss_win_prob, "classification": a.classification,
                "tags": a.tags, "depth": a.depth}

    def get_candidate_moves(self, ply_index) -> dict:
        i = self._ply(ply_index)
        return {"ply_index": i, "candidates": [
            {"rank": c.rank, "san": c.san, "uci": c.uci, "eval": c.score.display(),
             "line": c.pv_san[:6]} for c in self.analysis.plies[i].candidates]}

    def identify_tactical_patterns(self, ply_index) -> dict:
        i = self._ply(ply_index)
        wanted = {"fork", "pin", "skewer", "discovered_attack", "hanging", "mate_threat"}
        return {"ply_index": i, "patterns": [
            {"type": e.type, "description": e.description, "evidence_id": e.evidence_id,
             "squares": e.witness_squares}
            for e in self.evidence.for_ply(i) if e.type in wanted]}

    def identify_defensive_resources(self, ply_index) -> dict:
        i = self._ply(ply_index)
        wanted = {"defense", "forced_move"}
        res = [{"type": e.type, "description": e.description, "evidence_id": e.evidence_id}
               for e in self.evidence.for_ply(i) if e.type in wanted]
        a = self.analysis.plies[i]
        return {"ply_index": i, "resources": res, "forced": a.forced,
                "only_move": "only_move" in a.tags}

    def compare_positions(self, ply_a, ply_b) -> dict:
        ia, ib = self._ply(ply_a), self._ply(ply_b)
        ba, bb = chess.Board(self.game.plies[ia].fen_after), chess.Board(self.game.plies[ib].fen_after)
        aa, ab = self.analysis.plies[ia].eval_after, self.analysis.plies[ib].eval_after

        def placement(b: chess.Board) -> dict:
            return {_sq(s): p.symbol() for s, p in b.piece_map().items()}

        pa, pb = placement(ba), placement(bb)
        moved_away = {k: v for k, v in pa.items() if pb.get(k) != v}
        arrived = {k: v for k, v in pb.items() if pa.get(k) != v}
        return {"ply_a": ia, "ply_b": ib,
                "material_white_pov": {"a": material_balance(ba), "b": material_balance(bb)},
                "eval": {"a": aa.display(), "b": ab.display()},
                "white_win_prob": {"a": round(aa.white_win_prob(), 1), "b": round(ab.white_win_prob(), 1)},
                "squares_changed_from": moved_away, "squares_changed_to": arrived,
                "pawn_structure": {"a": self.analyze_pawn_structure(ba.fen()),
                                   "b": self.analyze_pawn_structure(bb.fen())}}

    # ------------------------------------------------------------- board math
    def get_legal_moves(self, fen) -> dict:
        b = _board(fen)
        return {"side_to_move": "white" if b.turn else "black",
                "legal_moves": [b.san(m) for m in b.legal_moves],
                "count": b.legal_moves.count()}

    def get_square_control(self, fen, square=None) -> dict:
        b = _board(fen)

        def control(sq: int) -> dict:
            return {"white_attackers": len(b.attackers(chess.WHITE, sq)),
                    "black_attackers": len(b.attackers(chess.BLACK, sq))}

        note = ("geometric attack counts; a controlled square is not automatically "
                "safe or winnable - pins and tactics can change what is legal")
        if square is not None:
            sq = chess.parse_square(str(square))
            return {"square": str(square), **control(sq), "note": note}
        contested = {}
        for sq in chess.SQUARES:
            c = control(sq)
            if c["white_attackers"] or c["black_attackers"]:
                contested[_sq(sq)] = [c["white_attackers"], c["black_attackers"]]
        return {"control": contested, "format": "[white_attackers, black_attackers]", "note": note}

    def get_piece_mobility(self, fen, square) -> dict:
        b = _board(fen)
        sq = chess.parse_square(str(square))
        piece = b.piece_at(sq)
        if piece is None:
            raise ToolError(f"no piece on {square}")
        legal = [_sq(m.to_square) for m in b.legal_moves if m.from_square == sq]
        geometric = [_sq(s) for s in b.attacks(sq)]
        return {"square": str(square), "piece": piece.symbol(),
                "geometric_attacks": geometric, "legal_destinations": legal,
                "note": "geometric attacks include squares the piece hits but may not legally move to"}

    def get_defensive_relationships(self, fen, square=None) -> dict:
        b = _board(fen)
        pairs = []
        targets = [chess.parse_square(str(square))] if square is not None else list(b.piece_map())
        for sq in targets:
            piece = b.piece_at(sq)
            if piece is None:
                continue
            defenders = [_sq(d) for d in b.attackers(piece.color, sq)]
            attackers = [_sq(d) for d in b.attackers(not piece.color, sq)]
            if defenders or attackers:
                pairs.append({"square": _sq(sq), "piece": piece.symbol(),
                              "defenders": defenders, "attackers": attackers})
        return {"relationships": pairs}

    def analyze_king_safety(self, fen, side) -> dict:
        b = _board(fen)
        color = chess.WHITE if str(side).lower().startswith("w") else chess.BLACK
        king = b.king(color)
        if king is None:
            raise ToolError("no king on the board")
        zone = list(chess.SquareSet(chess.BB_KING_ATTACKS[king])) + [king]
        attacked = [_sq(s) for s in zone if b.attackers(not color, s)]
        shield = [_sq(s) for s in zone
                  if (p := b.piece_at(s)) and p.color == color and p.piece_type == chess.PAWN]
        return {"side": "white" if color else "black", "king_square": _sq(king),
                "castled_or_moved": not b.has_castling_rights(color),
                "zone_squares_attacked": attacked, "pawn_shield": shield,
                "in_check": b.is_check() and b.turn == color}

    def analyze_pawn_structure(self, fen) -> dict:
        b = _board(fen)
        out = {}
        for color in (chess.WHITE, chess.BLACK):
            own = b.pieces(chess.PAWN, color)
            opp = b.pieces(chess.PAWN, not color)
            files = sorted({chess.square_file(s) for s in own})
            islands, prev = 0, None
            for f in files:
                if prev is None or f > prev + 1:
                    islands += 1
                prev = f
            passed, isolated, doubled = [], [], []
            per_file: dict[int, int] = {}
            for s in own:
                f, r = chess.square_file(s), chess.square_rank(s)
                per_file[f] = per_file.get(f, 0) + 1
                ahead = range(r + 1, 8) if color == chess.WHITE else range(r - 1, -1, -1)
                if not any(chess.square(ff, rr) in opp
                           for rr in ahead for ff in (f - 1, f, f + 1) if 0 <= ff <= 7):
                    passed.append(_sq(s))
                if not any(chess.square_file(p) in (f - 1, f + 1) for p in own):
                    isolated.append(_sq(s))
            doubled = [chr(ord("a") + f) for f, n in per_file.items() if n > 1]
            out["white" if color else "black"] = {
                "pawns": [_sq(s) for s in sorted(own)], "islands": islands,
                "passed": passed, "isolated": isolated, "doubled_files": doubled}
        return out

    def analyze_piece_coordination(self, fen, side) -> dict:
        b = _board(fen)
        color = chess.WHITE if str(side).lower().startswith("w") else chess.BLACK
        links = []
        for sq, piece in b.piece_map().items():
            if piece.color != color or piece.piece_type == chess.KING:
                continue
            supporters = [_sq(d) for d in b.attackers(color, sq)]
            if supporters:
                links.append({"piece": piece.symbol(), "square": _sq(sq), "supported_by": supporters})
        return {"side": "white" if color else "black", "mutual_support": links,
                "unsupported": [
                    _sq(sq) for sq, p in b.piece_map().items()
                    if p.color == color and p.piece_type not in (chess.KING, chess.PAWN)
                    and not b.attackers(color, sq)]}

    # ------------------------------------------------------------- engine
    def analyze_position(self, fen, depth=None) -> dict:
        b = _board(fen)
        self._spend_engine()
        d = min(int(depth or self.budget.engine_depth), self.budget.engine_depth + 6)
        cands = self._engine_session().search(b, depth=d, multipv=3)
        return {"fen": fen, "depth": d, "candidates": [
            {"rank": c.rank, "san": c.san, "uci": c.uci, "eval": c.score.display(),
             "line": c.pv_san[:6]} for c in cands]}

    def analyze_candidate_move(self, fen, uci) -> dict:
        b = _board(fen)
        try:
            move = chess.Move.from_uci(str(uci))
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        if move not in b.legal_moves:
            raise ToolError(f"{uci} is not legal in this position")
        self._spend_engine()
        score = self._engine_session().evaluate_move(b, move, depth=self.budget.engine_depth)
        return {"fen": fen, "move_san": b.san(move), "uci": str(uci),
                "eval": score.display(), "white_win_prob": round(score.white_win_prob(), 1)}

    def get_principal_variation(self, fen) -> dict:
        res = self.analyze_position(fen)
        best = res["candidates"][0] if res["candidates"] else None
        return {"fen": fen, "best": best}

    def validate_variation(self, fen, uci_moves) -> dict:
        b = _board(fen)
        sans = []
        for u in list(uci_moves):
            try:
                move = chess.Move.from_uci(str(u))
            except ValueError as exc:
                return {"legal": False, "error": f"bad uci {u}: {exc}", "valid_prefix": sans}
            if move not in b.legal_moves:
                return {"legal": False, "error": f"{u} illegal after {' '.join(sans) or '(start)'}",
                        "valid_prefix": sans}
            sans.append(b.san(move))
            b.push(move)
        result = {"legal": True, "san_line": sans, "end_fen": b.fen(),
                  "end_material_white_pov": material_balance(b)}
        if b.is_checkmate():
            result["end"] = "checkmate"
        elif not b.is_game_over():
            self._spend_engine()
            cands = self._engine_session().search(b, multipv=1)
            if cands:
                result["end_eval"] = cands[0].score.display()
                result["end_white_win_prob"] = round(cands[0].score.white_win_prob(), 1)
        return result

    def compare_variations(self, fen, line_a, line_b) -> dict:
        return {"line_a": self.validate_variation(fen, line_a),
                "line_b": self.validate_variation(fen, line_b)}

    def find_forced_mate(self, fen) -> dict:
        b = _board(fen)
        if b.is_game_over():
            return {"fen": fen, "forced_mate": b.is_checkmate(), "note": "position is terminal"}
        self._spend_engine()
        cands = self._engine_session().search(b, depth=self.budget.engine_depth + 4, multipv=1)
        if cands and cands[0].score.mate is not None and cands[0].score.mate != 0:
            return {"fen": fen, "forced_mate": True, "mate_in": abs(cands[0].score.mate),
                    "for": "white" if cands[0].score.mate > 0 else "black",
                    "first_move": cands[0].san}
        return {"fen": fen, "forced_mate": False,
                "note": f"no forced mate found at depth {self.budget.engine_depth + 4}"}
