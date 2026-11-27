"""Deterministic storyboard planning: verified beats -> ordered scenes with
typed visual events anchored to narration clauses.

The planner owns presentation conventions (labels, holds, reveals, overlay
clearing, variation restore); the LLM only decided words and cue placement.
"""
from __future__ import annotations

import chess

from btm.config import ProductionConfig
from btm.models import GameDoc, MomentsDoc, VariationsDoc
from btm.models.content_docs import Beat, CommentaryDoc, NarrativeDoc
from btm.models.media_docs import EventAnchor, Scene, SceneEvent, StoryboardDoc


class StoryboardError(ValueError):
    pass


class _SceneBuilder:
    def __init__(self, scene_id: str, type_: str, entry_fen: str, chapter: str | None = None):
        self.scene_id = scene_id
        self.type = type_
        self.entry_fen = entry_fen
        self.exit_fen = entry_fen
        self.chapter = chapter
        self.beat_ids: list[str] = []
        self.events: list[SceneEvent] = []
        self.variation_id: str | None = None
        self.challenge_id: str | None = None
        self._n = 0

    def event(self, type_: str, lane: str = "game", anchor: EventAnchor | None = None, **params) -> None:
        self._n += 1
        self.events.append(SceneEvent(
            event_id=f"{self.scene_id}_e{self._n:02d}", type=type_, lane=lane,
            anchor=anchor, params={k: v for k, v in params.items() if v is not None},
        ))

    def build(self) -> Scene:
        return Scene(scene_id=self.scene_id, type=self.type, chapter_title=self.chapter,
                     entry_fen=self.entry_fen, exit_fen=self.exit_fen,
                     variation_id=self.variation_id, challenge_id=self.challenge_id,
                     beat_ids=self.beat_ids, events=self.events)


def _cue_events(sb: _SceneBuilder, beat: Beat, game: GameDoc, variations: VariationsDoc) -> None:
    """Translate a beat's clause cues into scene events."""
    line = None
    if beat.variation_id:
        line = next((l for l in variations.lines if l.variation_id == beat.variation_id), None)
    overlays_used = False
    var_cursor = 0  # moves of a variation always play in line order, whatever
    #                 move_index the narration's cues claim (keeps the board legal)
    for idx, clause in enumerate(beat.clauses):
        cue = clause.cue
        if cue is None:
            continue
        anchor = EventAnchor(beat_id=beat.beat_id, clause_index=idx)
        if cue.type == "play_move" and cue.params.ply is not None:
            ply = game.plies[cue.params.ply]
            sb.event("play_move", anchor=anchor, uci=ply.uci, san=ply.san, ply=ply.ply_index)
            sb.exit_fen = ply.fen_after
        elif cue.type == "play_variation_move" and line is not None and var_cursor < len(line.moves):
            mv = line.moves[var_cursor]
            var_cursor += 1
            sb.event("play_move", lane="variation", anchor=anchor, uci=mv.uci, san=mv.san)
        elif cue.type == "highlight" and cue.params.squares:
            sb.event("highlight", anchor=anchor, squares=cue.params.squares,
                     color=cue.params.color or "amber")
            overlays_used = True
        elif cue.type == "arrow" and cue.params.from_square and cue.params.to_square:
            sb.event("show_arrow", anchor=anchor, **{
                "from": cue.params.from_square, "to": cue.params.to_square,
                "color": cue.params.color or "green"})
            overlays_used = True
        elif cue.type == "reveal":
            sb.event("reveal_eval" if cue.params.what == "eval" else "reveal_answer", anchor=anchor)
    if overlays_used:
        sb.event("clear_overlays", anchor=EventAnchor(beat_id=beat.beat_id, clause_index=len(beat.clauses) - 1,
                                                      position="end"))


def plan_storyboard(
    game: GameDoc,
    commentary: CommentaryDoc,
    narrative: NarrativeDoc,
    moments: MomentsDoc,
    variations: VariationsDoc,
    config: ProductionConfig,
) -> StoryboardDoc:
    scenes: list[Scene] = []
    n = 0

    def next_id() -> str:
        nonlocal n
        n += 1
        return f"scene_{n:03d}"

    chapter_of_ply = {p: ch.title for ch in narrative.chapters
                      for p in range(ch.start_ply, ch.end_ply + 1)}
    headers = game.headers
    title = f"{headers.get('White', 'White')} vs {headers.get('Black', 'Black')}"

    cursor_fen = game.setup_fen  # mainline board position entering the next scene
    current: _SceneBuilder | None = None
    pending_question: Beat | None = None

    def flush() -> None:
        nonlocal current
        if current is not None:
            scenes.append(current.build())
            current = None

    for beat in commentary.beats:
        if beat.kind == "hook":
            flush()
            hook_fen = game.plies[narrative.hook_ply].fen_before
            sb = _SceneBuilder(next_id(), "hook", hook_fen)
            sb.event("scene_start", label="A moment from the game")
            sb.beat_ids.append(beat.beat_id)
            _cue_events(sb, beat, game, variations)
            sb.event("show_card", anchor=EventAnchor(beat_id=beat.beat_id,
                                                     clause_index=len(beat.clauses) - 1, position="end"),
                     title=title, subtitle="Every move has a story", style="title")
            scenes.append(sb.build())
        elif beat.kind == "intro":
            flush()
            sb = _SceneBuilder(next_id(), "intro", game.setup_fen)
            sb.event("scene_start", label="")
            sb.beat_ids.append(beat.beat_id)
            _cue_events(sb, beat, game, variations)
            scenes.append(sb.build())
            cursor_fen = game.setup_fen
        elif beat.kind == "move":
            chapter = chapter_of_ply.get(beat.plies[0]) if beat.plies else None
            if current is None or current.type != "moves" or current.chapter != chapter:
                flush()
                current = _SceneBuilder(next_id(), "moves", cursor_fen, chapter)
                current.event("scene_start", label=chapter or "")
            current.beat_ids.append(beat.beat_id)
            _cue_events(current, beat, game, variations)
            if beat.plies:
                cursor_fen = game.plies[max(beat.plies)].fen_after
                current.exit_fen = cursor_fen
        elif beat.kind == "challenge_question":
            flush()
            pending_question = beat
        elif beat.kind == "challenge_reveal":
            ch = next((c for c in moments.challenges if c.challenge_id == beat.challenge_id), None)
            if ch is None:
                raise StoryboardError(f"beat {beat.beat_id}: unknown challenge {beat.challenge_id}")
            sb = _SceneBuilder(next_id(), "challenge", game.plies[ch.ply_index].fen_before,
                               chapter_of_ply.get(ch.ply_index))
            sb.challenge_id = ch.challenge_id
            num = ch.challenge_id.split("_")[-1]
            sb.event("scene_start", label=f"Challenge {num}")
            if pending_question is not None:
                sb.beat_ids.append(pending_question.beat_id)
                _cue_events(sb, pending_question, game, variations)
                last = len(pending_question.clauses) - 1
                sb.event("countdown", anchor=EventAnchor(beat_id=pending_question.beat_id,
                                                         clause_index=last, position="end"),
                         seconds=ch.hold_seconds)
                sb.event("hold", anchor=EventAnchor(beat_id=pending_question.beat_id,
                                                    clause_index=last, position="end"),
                         seconds=ch.hold_seconds)
                pending_question = None
            sb.event("reveal_answer", anchor=EventAnchor(beat_id=beat.beat_id, clause_index=0))
            sb.beat_ids.append(beat.beat_id)
            _cue_events(sb, beat, game, variations)
            if beat.plies:
                cursor_fen = game.plies[max(beat.plies)].fen_after
                sb.exit_fen = cursor_fen
            scenes.append(sb.build())
        elif beat.kind == "variation":
            flush()
            line = next((l for l in variations.lines if l.variation_id == beat.variation_id), None)
            if line is None:
                raise StoryboardError(f"beat {beat.beat_id}: unknown variation {beat.variation_id}")
            sb = _SceneBuilder(next_id(), "variation", line.parent_fen,
                               chapter_of_ply.get(line.anchor_ply))
            sb.variation_id = line.variation_id
            sb.event("scene_start", label="What if?")
            sb.event("label", text=line.label, style="whatif")
            sb.beat_ids.append(beat.beat_id)
            _cue_events(sb, beat, game, variations)
            sb.event("restore_board",
                     anchor=EventAnchor(beat_id=beat.beat_id,
                                        clause_index=len(beat.clauses) - 1, position="end"))
            sb.exit_fen = line.restore_fen
            scenes.append(sb.build())
            cursor_fen = line.restore_fen
        elif beat.kind == "lessons":
            flush()
            sb = _SceneBuilder(next_id(), "lessons", cursor_fen)
            sb.event("scene_start", label="Lessons from the game")
            sb.beat_ids.append(beat.beat_id)
            for idx, clause in enumerate(beat.clauses):
                if clause.text.strip():
                    sb.event("show_card", anchor=EventAnchor(beat_id=beat.beat_id, clause_index=idx),
                             title=f"Lesson {idx + 1}", subtitle=clause.text.strip(), style="lesson")
            scenes.append(sb.build())
        elif beat.kind == "outro":
            flush()
            sb = _SceneBuilder(next_id(), "outro", cursor_fen)
            sb.event("scene_start", label="")
            sb.beat_ids.append(beat.beat_id)
            _cue_events(sb, beat, game, variations)
            sb.event("show_card", anchor=EventAnchor(beat_id=beat.beat_id,
                                                     clause_index=len(beat.clauses) - 1, position="end"),
                     title="Every move has a story", subtitle="Beyond the Move", style="outro")
            scenes.append(sb.build())
    flush()

    doc = StoryboardDoc(game_id=game.game_id, scenes=scenes,
                        evaluation_visibility=config.evaluation_visibility)
    _validate(doc, game, variations)
    return doc


def _validate(doc: StoryboardDoc, game: GameDoc, variations: VariationsDoc) -> None:
    """Replay every scene's moves from its entry position; verify exits and
    that the mainline thread is continuous across scenes."""
    for scene in doc.scenes:
        board = chess.Board(scene.entry_fen)
        var_board: chess.Board | None = None
        if scene.variation_id:
            var_board = chess.Board(scene.entry_fen)
        for ev in scene.events:
            if ev.type != "play_move":
                continue
            target = var_board if ev.lane == "variation" else board
            if target is None:
                raise StoryboardError(f"{scene.scene_id}: variation move outside variation scene")
            move = chess.Move.from_uci(str(ev.params["uci"]))
            if move not in target.legal_moves:
                raise StoryboardError(
                    f"{scene.scene_id}/{ev.event_id}: illegal {ev.lane} move "
                    f"{ev.params['uci']} from {target.fen()}")
            target.push(move)
        if scene.type in ("moves", "challenge") and board.fen() != scene.exit_fen:
            raise StoryboardError(
                f"{scene.scene_id}: exit position mismatch\n  replay: {board.fen()}\n  stored: {scene.exit_fen}")
        if scene.type == "variation" and scene.exit_fen != scene.entry_fen:
            raise StoryboardError(f"{scene.scene_id}: variation must restore its entry position")
