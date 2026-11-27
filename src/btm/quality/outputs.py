"""Derived outputs: transcript, annotated PGN, YouTube description and titles.

All deterministic - generated from verified artifacts, no extra LLM calls.
"""
from __future__ import annotations

import io
from pathlib import Path

import chess
import chess.pgn

from btm.models import AnalysisDoc, GameDoc
from btm.models.content_docs import CommentaryDoc, NarrativeDoc
from btm.models.media_docs import TimelineDoc

_NAGS = {
    "blunder": chess.pgn.NAG_BLUNDER,
    "mistake": chess.pgn.NAG_MISTAKE,
    "inaccuracy": chess.pgn.NAG_DUBIOUS_MOVE,
    "excellent": chess.pgn.NAG_GOOD_MOVE,
}


def write_transcript(commentary: CommentaryDoc, out_path: Path) -> None:
    lines = []
    for beat in commentary.beats:
        text = beat.spoken_text()
        if text:
            lines.append(text)
    out_path.write_text("\n\n".join(lines) + "\n", encoding="utf-8")


def write_annotated_pgn(game: GameDoc, analysis: AnalysisDoc, out_path: Path) -> None:
    pgn_game = chess.pgn.Game()
    for k, v in game.headers.items():
        pgn_game.headers[k] = v
    board = chess.Board(game.setup_fen)
    if game.setup_fen != chess.STARTING_FEN:
        pgn_game.setup(board)
    node: chess.pgn.GameNode = pgn_game
    for ply, pa in zip(game.plies, analysis.plies):
        node = node.add_variation(chess.Move.from_uci(ply.uci))
        if pa.classification in _NAGS:
            node.nags.add(_NAGS[pa.classification])
        comment = f"[{pa.eval_after.display()}]"
        if pa.classification not in ("best", "good", "excellent", "forced") and pa.candidates:
            best = pa.candidates[0]
            if best.uci != ply.uci:
                comment += f" better was {best.san}"
        if "tactical_sacrifice" in pa.tags:
            comment += " (sacrifice)"
        node.comment = comment
    out_path.write_text(str(pgn_game) + "\n", encoding="utf-8")


def write_youtube_pack(game: GameDoc, narrative: NarrativeDoc, timeline: TimelineDoc,
                       chapters_text: str, out_dir: Path) -> None:
    h = game.headers
    white, black = h.get("White", "White"), h.get("Black", "Black")
    year = h.get("Date", "").split(".")[0]
    titles = [
        f"{narrative.theme.rstrip('.')} | {white} vs {black}",
        f"Can You Find What {white.split(',')[0]} Found? ({year})",
        f"Every Move Explained: {white.split(',')[0]} vs {black.split('/')[0].strip()} {year}",
    ]
    minutes = int(timeline.total_frames / timeline.fps // 60)
    seconds = int(timeline.total_frames / timeline.fps % 60)
    description = "\n".join([
        f"{white} vs {black}" + (f", {year}." if year and year != "?" else "."),
        "",
        narrative.theme,
        "",
        "Chapters:",
        chapters_text.strip(),
        "",
        "Lessons from this game:",
        *[f"- {l.text}" for l in narrative.lessons],
        "",
        f"Runtime {minutes}:{seconds:02d}. Narration is synthetic (text-to-speech).",
        "Analysis verified with Stockfish. Board pieces: Cburnett chess set (CC BY-SA).",
        "",
        "Every move has a story. | Beyond the Move",
    ])
    (out_dir / "youtube_description.txt").write_text(description, encoding="utf-8")
    (out_dir / "youtube_titles.txt").write_text("\n".join(titles) + "\n", encoding="utf-8")
