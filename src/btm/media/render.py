"""Frame production: walk the timeline's events and emit raw RGB frames.

The renderer is a deterministic state machine over the timeline. It also
records the board position at each scene end for the quality report.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

import chess

from btm.config import ProductionConfig
from btm.media.board import SQ, FrameComposer, ease, ensure_piece_images, square_xy, AMBER, ACCENT_BLUE, PURPLE
from btm.models import GameDoc
from btm.models.media_docs import StoryboardDoc, TimelineDoc

ANIM_FRAMES = 12
CARD_SECONDS = 4.5
EVAL_SECONDS = 4.0


class Renderer:
    def __init__(self, timeline: TimelineDoc, storyboard: StoryboardDoc, game: GameDoc,
                 config: ProductionConfig, assets_cache: Path,
                 analysis=None, moments=None):
        self.tl = timeline
        self.game = game
        self.config = config
        self.scenes = {s.scene_id: s for s in storyboard.scenes}
        self.spans = {s.scene_id: s for s in timeline.scenes}
        headers = game.headers
        pieces = ensure_piece_images(assets_cache, SQ)
        event_line = " · ".join(
            x for x in (headers.get("Event", ""), headers.get("Date", "").split(".")[0])
            if x and x.strip("?."))
        self.composer = FrameComposer(config.video.width, config.video.height, pieces,
                                      headers.get("White", "White"), headers.get("Black", "Black"),
                                      event_line)
        self.events_by_frame: dict[int, list] = {}
        for ev in timeline.events:
            self.events_by_frame.setdefault(ev.frame, []).append(ev)
        self.scene_end_fens: dict[str, str] = {}  # recorded during iteration (game lane)
        self._scene_ends = {s.end_frame - 1: s.scene_id for s in timeline.scenes}

        # mutable state
        self.board = chess.Board(game.setup_fen)
        self.var_board: chess.Board | None = None
        self.lane = "game"
        self.anims: list[dict] = []
        self.overlays: list[dict] = []
        self.trail: tuple[int, int] | None = None
        self.history_plies: list[int] = []
        self.label: tuple[str, tuple] | None = None
        self.card: dict | None = None
        self.card_until = -1
        self.countdown: tuple[int, float] | None = None  # (start_frame, seconds)
        self.eval_until = -1
        self.eval_text: str | None = None
        self.captions = sorted(timeline.captions, key=lambda c: c.start_frame)
        self._cap_idx = 0
        self._mat_dirty = True
        self._mat_cache: tuple[int, dict[str, int]] = (0, {})

        # Evaluation timeline data (white winning chances; index 0 = start position).
        self.graph_points: list[float] = []
        self.graph_key: set[int] = set()
        if analysis is not None:
            self.graph_points = [50.0] + [round(p.eval_after.white_win_prob(), 1)
                                          for p in analysis.plies]
            if moments is not None:
                self.graph_key = set(moments.key_moments)
        self.graph_mode = "off"
        self.bar_wp: float | None = None       # persistent eval bar (visibility: always)
        self.bar_temp: tuple[float, int] | None = None  # (wp, until_frame) for reveals
        self.fade_start = -100
        # Parallel Universes: both boards are COPIES; the real game state
        # (self.board) is never touched while split is active.
        self.split: dict | None = None
        self.speaker_tag: str | None = None  # "ALEX"/"SAM" chip during dialogue

    # ---------------------------------------------------------------- events
    def _apply_event(self, ev, frame: int) -> None:
        fps = self.tl.fps
        p = ev.params
        if ev.type == "scene_start":
            scene = self.scenes[ev.scene_id]
            self.overlays = []
            self.anims = []
            self.countdown = None
            self.speaker_tag = None
            self.split = None
            if p.get("transition") == "fade":
                self.fade_start = frame
            if scene.type == "variation":
                self.lane = "variation"
                self.var_board = chess.Board(scene.entry_fen)
                self.label = ("WHAT IF?", AMBER)
            else:
                self.lane = "game"
                self.var_board = None
                self.board = chess.Board(scene.entry_fen)
                self.trail = None
                if scene.type == "challenge":
                    num = (scene.challenge_id or "ch").split("_")[-1]
                    self.label = (f"CHALLENGE {num}", AMBER)
                elif scene.type == "discussion":
                    self.label = ("ALEX & SAM", AMBER)
                elif scene.type == "detective":
                    self.label = ("CHESS DETECTIVE", PURPLE)
                elif scene.type in ("moves", "intro"):
                    self.label = ("GAME", ACCENT_BLUE)
                else:
                    self.label = None
                if scene.type in ("hook", "intro"):
                    self.history_plies = []
                # Moves/challenge scenes continue the running history: rebuild it
                # from the ply before the scene's first move for continuity.
            if scene.type in ("moves", "challenge"):
                first_ply = self._first_ply_of_scene(scene)
                if first_ply is not None:
                    self.history_plies = list(range(first_ply))
        elif ev.type == "play_move":
            if self.split is not None:
                side = "left" if ev.lane == "game" else "right"
                self._split_move(side, str(p["uci"]), frame)
                return
            target = self.var_board if ev.lane == "variation" else self.board
            if target is None:
                return
            move = chess.Move.from_uci(str(p["uci"]))
            dur = int(ANIM_FRAMES * (5 / 3)) if p.get("pace") == "slow" else ANIM_FRAMES
            self._start_anim(target, move, frame, dur)
            target.push(move)
            if ev.lane == "game" and "ply" in p:
                self.history_plies.append(int(p["ply"]))
            self.trail = (move.from_square, move.to_square)
        elif ev.type == "split_start":
            scene = self.scenes[ev.scene_id]
            self.split = {
                "left": chess.Board(scene.entry_fen), "right": chess.Board(scene.entry_fen),
                "left_label": str(p.get("left_label", "GAME")),
                "right_label": str(p.get("right_label", "WHAT IF?")),
                "left_anims": [], "right_anims": [],
                "left_trail": None, "right_trail": None,
                "focus": "both",
            }
        elif ev.type == "split_end":
            self.split = None  # copies discarded; the real game state was never touched
        elif ev.type == "focus_board":
            if self.split is not None:
                self.split["focus"] = str(p.get("side", "both"))
        elif ev.type == "rewind":
            # Detective: jump the displayed board to an earlier verified position.
            self.board = chess.Board(str(p["fen"]))
            self.var_board = None
            self.lane = "game"
            self.anims = []
            self.overlays = []
            self.trail = None
        elif ev.type in ("heatmap", "route"):
            self.overlays.append({"type": ev.type, **p})
        elif ev.type == "speaker":
            name = str(p.get("name", "narrator"))
            self.speaker_tag = None if name == "narrator" else name.upper()
        elif ev.type == "restore_board":
            self.lane = "game"
            self.var_board = None
            self.anims = []
            self.overlays = []
            self.trail = None
            self.label = ("GAME", ACCENT_BLUE)
        elif ev.type == "highlight":
            self.overlays.append({"type": "highlight", **p})
        elif ev.type == "show_arrow":
            self.overlays.append({"type": "arrow", **p})
        elif ev.type == "clear_overlays":
            self.overlays = []
        elif ev.type == "label":
            if p.get("style") == "whatif":
                self.label = ("WHAT IF?", AMBER)
        elif ev.type == "countdown":
            self.countdown = (frame, float(p.get("seconds", 6.0)))
        elif ev.type == "reveal_answer":
            self.countdown = None
            scene = self.scenes[ev.scene_id]
            if scene.type == "challenge":
                num = (scene.challenge_id or "ch").split("_")[-1]
                self.label = (f"CHALLENGE {num} - ANSWER", AMBER)
        elif ev.type == "reveal_eval":
            self.eval_text = str(p.get("text", "")) or None
            self.eval_until = frame + int(EVAL_SECONDS * fps)
            if "wp" in p:
                self.bar_temp = (float(p["wp"]), self.eval_until)
        elif ev.type == "eval_bar":
            if int(p.get("visible", 1)):
                if "wp" in p:
                    self.bar_wp = float(p["wp"])
                elif self.bar_wp is None:
                    self.bar_wp = 50.0
                if p.get("text"):
                    self.eval_text = str(p["text"])
                    self.eval_until = 10 ** 9  # persistent while mode is "always"
            else:
                self.bar_wp = None
        elif ev.type == "graph":
            self.graph_mode = str(p.get("mode", "off"))
        elif ev.type == "show_position":
            self.board = chess.Board(str(p["fen"]))
            self.var_board = None
            self.lane = "game"
            self.anims = []
            self.trail = None
        elif ev.type == "show_card":
            self.card = dict(p)
            span = self.spans[ev.scene_id]
            self.card_until = min(frame + int(CARD_SECONDS * fps), span.end_frame)

    def _first_ply_of_scene(self, scene) -> int | None:
        plies = [int(e.params["ply"]) for e in scene.events
                 if e.type == "play_move" and e.lane == "game" and "ply" in e.params]
        return min(plies) if plies else None

    def _split_move(self, side: str, uci: str, frame: int) -> None:
        """Animate a move on one Parallel Universes board (square-unit coords)."""
        assert self.split is not None
        board: chess.Board = self.split["left" if side == "left" else "right"]
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            return  # storyboard validation should prevent this; never corrupt a board
        piece = board.piece_at(move.from_square)

        def fr(sq: int) -> tuple[float, float]:
            return (chess.square_file(sq), 7 - chess.square_rank(sq))

        movers, vanish = [], []
        if board.is_castling(move):
            wing = chess.square_file(move.to_square) > chess.square_file(move.from_square)
            rank = chess.square_rank(move.from_square)
            rook_from = chess.square(7 if wing else 0, rank)
            rook_to = chess.square(5 if wing else 3, rank)
            rook = board.piece_at(rook_from)
            movers.append((piece.symbol(), fr(move.from_square), fr(move.to_square)))
            if rook:
                movers.append((rook.symbol(), fr(rook_from), fr(rook_to)))
        else:
            if board.is_en_passant(move):
                victim_sq = move.to_square + (-8 if piece.color == chess.WHITE else 8)
                victim = board.piece_at(victim_sq)
                if victim:
                    vanish.append((victim.symbol(), victim_sq))
            elif board.is_capture(move):
                victim = board.piece_at(move.to_square)
                if victim:
                    vanish.append((victim.symbol(), move.to_square))
            movers.append((piece.symbol(), fr(move.from_square), fr(move.to_square)))
        board.push(move)
        self.split[f"{side}_anims"].append(
            {"start": frame, "dur": ANIM_FRAMES, "movers": movers, "vanish": vanish})
        self.split[f"{side}_trail"] = (move.from_square, move.to_square)

    def _split_view(self, side: str, frame: int) -> dict:
        assert self.split is not None
        board: chess.Board = self.split[side]
        anims = [a for a in self.split[f"{side}_anims"] if frame < a["start"] + a["dur"]]
        self.split[f"{side}_anims"] = anims
        piece_map = {sq: pc.symbol() for sq, pc in board.piece_map().items()}
        moving = []
        for anim in anims:
            t = ease(min(1.0, (frame - anim["start"] + 1) / anim["dur"]))
            for sym, (f1, r1), (f2, r2) in anim["movers"]:
                dest = chess.square(int(f2), 7 - int(r2))
                piece_map.pop(dest, None)
                moving.append((sym, f1 + (f2 - f1) * t, r1 + (r2 - r1) * t))
            if t < 0.8:
                for sym, sq in anim["vanish"]:
                    piece_map[sq] = sym
        from btm.engine.analyze import material_balance

        bal = material_balance(board)
        sub = "material even" if bal == 0 else f"{'White' if bal > 0 else 'Black'} +{abs(bal)}"
        return {"piece_map": piece_map, "moving": moving,
                "trail": self.split[f"{side}_trail"], "overlays": [],
                "label": self.split[f"{side}_label"], "sublabel": sub}

    def _start_anim(self, board: chess.Board, move: chess.Move, frame: int,
                    dur: int = ANIM_FRAMES) -> None:
        movers: list[tuple[str, tuple, tuple]] = []
        vanish: list[tuple[str, int]] = []
        piece = board.piece_at(move.from_square)
        if piece is None:
            return
        if board.is_castling(move):
            king_sym = piece.symbol()
            wing_king = chess.square_file(move.to_square) > chess.square_file(move.from_square)
            rank = chess.square_rank(move.from_square)
            rook_from = chess.square(7 if wing_king else 0, rank)
            rook_to = chess.square(5 if wing_king else 3, rank)
            rook = board.piece_at(rook_from)
            movers.append((king_sym, square_xy(move.from_square), square_xy(move.to_square)))
            if rook:
                movers.append((rook.symbol(), square_xy(rook_from), square_xy(rook_to)))
        else:
            if board.is_en_passant(move):
                victim_sq = move.to_square + (-8 if piece.color == chess.WHITE else 8)
                victim = board.piece_at(victim_sq)
                if victim:
                    vanish.append((victim.symbol(), victim_sq))
            elif board.is_capture(move):
                victim = board.piece_at(move.to_square)
                if victim:
                    vanish.append((victim.symbol(), move.to_square))
            movers.append((piece.symbol(), square_xy(move.from_square), square_xy(move.to_square)))
        self.anims.append({"start": frame, "dur": dur, "movers": movers, "vanish": vanish,
                           "dests": {m[2] for m in movers}})

    # ---------------------------------------------------------------- frames
    def _caption_at(self, frame: int) -> str | None:
        while (self._cap_idx < len(self.captions)
               and self.captions[self._cap_idx].end_frame <= frame):
            self._cap_idx += 1
        if (self._cap_idx < len(self.captions)
                and self.captions[self._cap_idx].start_frame <= frame):
            return self.captions[self._cap_idx].text
        return None

    def _material_and_captured(self, board: chess.Board) -> tuple[int, dict[str, int]]:
        from btm.engine.analyze import material_balance

        start = chess.Board(self.game.setup_fen)
        captured: dict[str, int] = {}
        for sym in "PNBRQpnbrq":
            diff = len(_squares(start, sym)) - len(_squares(board, sym))
            if diff > 0:
                captured[sym] = diff
        return material_balance(board), captured

    def frames(self) -> Iterator[bytes]:
        fps = self.tl.fps
        for frame in range(self.tl.total_frames):
            for ev in self.events_by_frame.get(frame, []):
                self._apply_event(ev, frame)
                if ev.type in ("scene_start", "play_move", "restore_board"):
                    self._mat_dirty = True

            if self.split is not None:
                img = self.composer.compose_split(
                    self._split_view("left", frame), self._split_view("right", frame),
                    caption=self._caption_at(frame), focus=self.split["focus"],
                    fade=min(1.0, (frame - self.fade_start + 1) / 10.0),
                )
                if frame in self._scene_ends:
                    self.scene_end_fens[self._scene_ends[frame]] = self.board.fen()
                yield img.tobytes()
                continue

            display = self.var_board if (self.lane == "variation" and self.var_board) else self.board
            self.anims = [a for a in self.anims if frame < a["start"] + a["dur"]]

            piece_map = {sq: pc.symbol() for sq, pc in display.piece_map().items()}
            moving: list[tuple[str, float, float]] = []
            for anim in self.anims:
                t = ease(min(1.0, (frame - anim["start"] + 1) / anim["dur"]))
                for sym, (x1, y1), (x2, y2) in anim["movers"]:
                    dest_sq = _xy_square(x2, y2)
                    piece_map.pop(dest_sq, None)
                    moving.append((sym, x1 + (x2 - x1) * t, y1 + (y2 - y1) * t))
                if t < 0.8:
                    for sym, sq in anim["vanish"]:
                        piece_map[sq] = sym

            history = [self.game.plies[p].san for p in self.history_plies]
            if self._mat_dirty:
                self._mat_cache = self._material_and_captured(display)
                self._mat_dirty = False
            material, captured = self._mat_cache

            countdown = None
            if self.countdown is not None:
                start, secs = self.countdown
                remaining = secs - (frame - start) / fps
                if remaining > 0:
                    countdown = (remaining, secs)

            bar_wp = self.bar_wp
            if bar_wp is None and self.bar_temp is not None and frame < self.bar_temp[1]:
                bar_wp = self.bar_temp[0]
            graph = None
            if self.graph_mode != "off" and len(self.graph_points) >= 2:
                graph = {"points": self.graph_points,
                         "upto": len(self.history_plies),
                         "key": self.graph_key,
                         "full": self.graph_mode == "full"}
            img = self.composer.compose(
                piece_map=piece_map,
                moving=moving,
                overlays=self.overlays,
                trail=self.trail,
                history=history,
                material=material,
                captured=captured,
                caption=self._caption_at(frame),
                label=self.label,
                hidden_from=None,
                card=self.card if frame < self.card_until else None,
                countdown=countdown,
                eval_text=self.eval_text if frame < self.eval_until else None,
                variation_border=self.lane == "variation",
                eval_bar_wp=bar_wp,
                graph=graph,
                fade=min(1.0, (frame - self.fade_start + 1) / 10.0),
                speaker_tag=self.speaker_tag,
            )
            if frame in self._scene_ends:
                self.scene_end_fens[self._scene_ends[frame]] = self.board.fen()
            yield img.tobytes()


def _squares(board: chess.Board, sym: str) -> list[int]:
    piece = chess.Piece.from_symbol(sym)
    return list(board.pieces(piece.piece_type, piece.color))


def _xy_square(x: float, y: float) -> int:
    from btm.media.board import BOARD_X, BOARD_Y

    file_idx = int(round((x - BOARD_X) / SQ))
    rank_idx = 7 - int(round((y - BOARD_Y) / SQ))
    return chess.square(file_idx, rank_idx)
