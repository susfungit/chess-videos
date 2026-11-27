"""Stockfish analysis of every position, with a content-addressed cache."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Optional

import chess
import chess.engine

from btm.config import ClassificationThresholds, EngineConfig
from btm.models import AnalysisDoc, Candidate, Classification, GameDoc, PlyAnalysis, Score

_PIECE_VALUES = {
    chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
    chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0,
}


def material_balance(board: chess.Board) -> int:
    """Material from White's perspective in pawn units."""
    total = 0
    for piece_type, value in _PIECE_VALUES.items():
        total += value * (
            len(board.pieces(piece_type, chess.WHITE)) - len(board.pieces(piece_type, chess.BLACK))
        )
    return total


def _score_from_pov(pov_score: chess.engine.PovScore) -> Score:
    white = pov_score.white()
    if white.is_mate():
        return Score(mate=white.mate())
    return Score(cp=white.score())


class EngineSession:
    """A UCI engine with deterministic settings and a JSON result cache."""

    def __init__(self, cfg: EngineConfig, cache_dir: Optional[Path] = None):
        self.cfg = cfg
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._engine: Optional[chess.engine.SimpleEngine] = None
        self.engine_name = "unknown"

    def __enter__(self) -> "EngineSession":
        self._engine = chess.engine.SimpleEngine.popen_uci(self.cfg.path)
        self._engine.configure({"Threads": self.cfg.threads, "Hash": self.cfg.hash_mb})
        self.engine_name = self._engine.id.get("name", "unknown")
        return self

    def __exit__(self, *exc) -> None:
        if self._engine is not None:
            self._engine.quit()
            self._engine = None

    # ------------------------------------------------------------------
    def _cache_key(self, fen: str, depth: int, multipv: int, root_moves: Optional[list[str]]) -> str:
        blob = json.dumps(
            {
                "fen": fen, "depth": depth, "multipv": multipv, "root": root_moves,
                "engine": self.engine_name, "threads": self.cfg.threads, "hash": self.cfg.hash_mb,
            },
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode()).hexdigest()

    def search(
        self,
        board: chess.Board,
        depth: Optional[int] = None,
        multipv: Optional[int] = None,
        root_moves: Optional[list[chess.Move]] = None,
    ) -> list[Candidate]:
        """MultiPV search of a position. Returns candidates ranked best-first,
        scores from White's perspective. Terminal positions return []."""
        if board.is_game_over():
            return []
        depth = depth or self.cfg.depth
        multipv = multipv or self.cfg.multipv
        multipv = min(multipv, board.legal_moves.count())
        root_uci = sorted(m.uci() for m in root_moves) if root_moves else None

        key = self._cache_key(board.fen(), depth, multipv, root_uci)
        cache_path = self.cache_dir / f"{key}.json" if self.cache_dir else None
        if cache_path and cache_path.exists():
            data = json.loads(cache_path.read_text())
            return [Candidate.model_validate(c) for c in data]

        assert self._engine is not None, "EngineSession must be used as a context manager"
        infos = self._engine.analyse(
            board,
            chess.engine.Limit(depth=depth),
            multipv=multipv,
            root_moves=root_moves,
            game=object(),  # fresh search state for cache-stable results
        )
        if isinstance(infos, dict):
            infos = [infos]

        candidates: list[Candidate] = []
        for rank, info in enumerate(infos, start=1):
            pv = info.get("pv") or []
            if not pv:
                continue
            san_board = board.copy()
            pv_san: list[str] = []
            for mv in pv:
                pv_san.append(san_board.san(mv))
                san_board.push(mv)
            candidates.append(
                Candidate(
                    rank=rank,
                    uci=pv[0].uci(),
                    san=pv_san[0],
                    score=_score_from_pov(info["score"]),
                    depth=info.get("depth", depth),
                    pv_uci=[m.uci() for m in pv[:10]],
                    pv_san=pv_san[:10],
                )
            )

        if cache_path and candidates:
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps([c.model_dump() for c in candidates]))
            tmp.replace(cache_path)
        return candidates

    def evaluate_move(self, board: chess.Board, move: chess.Move, depth: Optional[int] = None) -> Score:
        """Score one specific move at the same root (White perspective)."""
        after = board.copy()
        after.push(move)
        if after.is_checkmate():
            mover_white = board.turn == chess.WHITE
            return Score(mate=1 if mover_white else -1)
        if after.is_game_over():  # stalemate / insufficient material
            return Score(cp=0)
        found = self.search(board, depth=depth, root_moves=[move])
        if found:
            return found[0].score
        raise RuntimeError(f"engine returned no line for {move.uci()} at {board.fen()}")


def _terminal_score(board: chess.Board) -> Score:
    if board.is_checkmate():
        return Score(mate=0, mated_side="white" if board.turn == chess.WHITE else "black")
    return Score(cp=0)


def _classify(
    loss_wp: float,
    played_rank: Optional[int],
    forced: bool,
    th: ClassificationThresholds,
) -> Classification:
    if forced:
        return "forced"
    if played_rank == 1:
        return "best"
    if loss_wp < th.excellent:
        return "excellent"
    if loss_wp < th.good:
        return "good"
    if loss_wp < th.inaccuracy:
        return "inaccuracy"
    if loss_wp < th.mistake:
        return "mistake"
    return "blunder"


def analyze_game(
    game: GameDoc,
    cfg: EngineConfig,
    thresholds: ClassificationThresholds,
    cache_dir: Optional[Path] = None,
    progress=None,
) -> AnalysisDoc:
    """Analyze every half-move of the mainline."""
    plies_out: list[PlyAnalysis] = []

    with EngineSession(cfg, cache_dir) as eng:
        # One MultiPV search per distinct mainline position.
        position_candidates: list[list[Candidate]] = []
        boards: list[chess.Board] = []
        board = chess.Board(game.setup_fen)
        boards.append(board.copy())
        for ply in game.plies:
            board.push(chess.Move.from_uci(ply.uci))
            boards.append(board.copy())
        for i, b in enumerate(boards):
            position_candidates.append(eng.search(b))
            if progress:
                progress(f"engine: position {i + 1}/{len(boards)}")

        for ply in game.plies:
            i = ply.ply_index
            before, after = boards[i], boards[i + 1]
            cands = position_candidates[i]
            if not cands:
                raise RuntimeError(f"no candidates for non-terminal position at ply {i}")
            best = cands[0]
            white_to_move = ply.side == "white"

            played_rank = next((c.rank for c in cands if c.uci == ply.uci), None)
            if played_rank is not None:
                played_score = next(c.score for c in cands if c.uci == ply.uci)
            else:
                played_score = eng.evaluate_move(before, chess.Move.from_uci(ply.uci))

            eval_before = best.score
            next_cands = position_candidates[i + 1]
            eval_after = next_cands[0].score if next_cands else _terminal_score(after)

            loss_wp = max(
                0.0,
                eval_before.pov_win_prob(white_to_move) - played_score.pov_win_prob(white_to_move),
            )
            loss_cp = None
            if eval_before.cp is not None and played_score.cp is not None:
                sign = 1 if white_to_move else -1
                loss_cp = max(0, sign * (eval_before.cp - played_score.cp))

            forced = before.legal_moves.count() == 1
            tags: list[str] = []

            # Practically forced: every alternative collapses.
            if not forced and len(cands) > 1 and played_rank == 1:
                second = cands[1].score.pov_win_prob(white_to_move)
                if best.score.pov_win_prob(white_to_move) - second >= 25.0:
                    tags.append("only_move")

            # Sacrifice: evaluation holds while the opponent's best reply wins material.
            if next_cands and loss_wp <= 2.0:
                mover_sign = 1 if white_to_move else -1
                bal_before = mover_sign * material_balance(before)
                reply = chess.Move.from_uci(next_cands[0].uci)
                after_reply = after.copy()
                after_reply.push(reply)
                bal_after_reply = mover_sign * material_balance(after_reply)
                if bal_before - bal_after_reply >= 2:
                    tags.append("tactical_sacrifice")

            # Missed opportunity: a clearly better move existed in a promising position.
            if loss_wp >= thresholds.good and eval_before.pov_win_prob(white_to_move) >= 65.0:
                tags.append("missed_opportunity")

            # Mate-state transitions.
            if eval_before.mate is None and (eval_after.mate is not None or played_score.mate is not None):
                tags.append("enters_mate_line")
            if eval_before.mate is not None and played_score.mate is None:
                tags.append("lost_forced_mate")

            classification = _classify(loss_wp, played_rank, forced, thresholds)

            # Deeper recheck for featured labels so headline claims rest on a stabler search.
            rechecked_depth = None
            if classification in ("mistake", "blunder") or "tactical_sacrifice" in tags:
                deep = eng.search(before, depth=cfg.recheck_depth)
                if deep:
                    deep_best = deep[0]
                    deep_played = (
                        next((c.score for c in deep if c.uci == ply.uci), None)
                        or eng.evaluate_move(before, chess.Move.from_uci(ply.uci), depth=cfg.recheck_depth)
                    )
                    loss_wp = max(
                        0.0,
                        deep_best.score.pov_win_prob(white_to_move) - deep_played.pov_win_prob(white_to_move),
                    )
                    played_rank = next((c.rank for c in deep if c.uci == ply.uci), None)
                    classification = _classify(loss_wp, played_rank, forced, thresholds)
                    eval_before, played_score, cands = deep_best.score, deep_played, deep
                    rechecked_depth = cfg.recheck_depth

            plies_out.append(
                PlyAnalysis(
                    ply_index=i,
                    side=ply.side,
                    eval_before=eval_before,
                    eval_after=eval_after,
                    played_score=played_score,
                    played_rank=played_rank,
                    candidates=cands,
                    depth=rechecked_depth or cfg.depth,
                    loss_cp=loss_cp,
                    loss_win_prob=round(loss_wp, 2),
                    classification=classification,
                    tags=tags,
                    forced=forced,
                    rechecked_depth=rechecked_depth,
                )
            )
            if progress:
                progress(f"analysis: ply {i + 1}/{len(game.plies)}")

        return AnalysisDoc(
            game_id=game.game_id,
            engine_name=eng.engine_name,
            engine_options={"Threads": cfg.threads, "Hash": cfg.hash_mb},
            depth=cfg.depth,
            multipv=cfg.multipv,
            plies=plies_out,
            final_fen=boards[-1].fen(),
            final_is_checkmate=boards[-1].is_checkmate(),
        )
