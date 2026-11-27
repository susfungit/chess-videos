"""Deterministic storyboard planning: verified beats -> ordered scenes with
typed visual events anchored to narration clauses.

The planner owns presentation conventions (labels, holds, reveals, overlay
clearing, variation restore); the LLM only decided words and cue placement.
"""
from __future__ import annotations

import chess

from btm.config import ProductionConfig
from btm.models import AnalysisDoc, EvidenceDoc, GameDoc, MomentsDoc, VariationsDoc
from btm.models.chess_docs import Evidence
from btm.models.content_docs import Beat, CommentaryDoc, NarrativeDoc
from btm.models.media_docs import EventAnchor, Scene, SceneEvent, StoryboardDoc

# Variation presentation by purpose: explicit text labels, never color alone.
_VARIATION_LABELS = {
    "better_was": ("BETTER WAS", "betterwas"),
    "tempting_alternative": ("TEMPTING, BUT...", "tempting"),
    "pgn_annotation": ("WHAT IF?", "whatif"),
    "teaching": ("WHAT IF?", "whatif"),
}

# One auto-overlay per critical move, chosen from the strongest available
# evidence; the board stays clean because exactly one relationship is shown
# and it is cleared when the beat ends.
_OVERLAY_PRIORITY = ["fork", "mate_threat", "pin", "skewer", "discovered_attack",
                     "hanging", "rook_on_open_file", "attack"]


def _overlay_for(ev: Evidence) -> dict | None:
    p = ev.params
    if ev.type == "fork":
        return {"kind": "highlight", "squares": f"{p['square']} {p['targets']}", "color": "red"}
    if ev.type == "mate_threat":
        return {"kind": "highlight", "squares": ev.witness_squares[0], "color": "red"}
    if ev.type == "pin" and len(ev.witness_squares) >= 3:
        return {"kind": "arrow", "from": ev.witness_squares[2], "to": ev.witness_squares[0], "color": "red"}
    if ev.type == "skewer":
        return {"kind": "arrow", "from": str(p["attacker_square"]), "to": str(p["front_square"]), "color": "red"}
    if ev.type == "discovered_attack":
        return {"kind": "arrow", "from": str(p["attacker_square"]), "to": str(p["target_square"]), "color": "red"}
    if ev.type == "hanging":
        return {"kind": "highlight", "squares": str(p["square"]), "color": "red"}
    if ev.type == "rook_on_open_file":
        sq = str(p["square"])
        return {"kind": "arrow", "from": sq, "to": f"{sq[0]}{'8' if sq[1] <= '4' else '1'}", "color": "blue"}
    if ev.type == "attack":
        return {"kind": "arrow", "from": str(p["from"]), "to": str(p["square"]), "color": "red"}
    return None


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
        self.discussion_id: str | None = None
        self.investigation_id: str | None = None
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
                     discussion_id=self.discussion_id, investigation_id=self.investigation_id,
                     beat_ids=self.beat_ids, events=self.events)


def _cue_events(sb: _SceneBuilder, beat: Beat, game: GameDoc, variations: VariationsDoc,
                ctx: "_DirectorContext | None" = None) -> None:
    """Translate a beat's clause cues into scene events, adding the Video
    Director's own pacing and visualization decisions for critical moments."""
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
            pace = "normal"
            if ctx is not None and ctx.importance(ply.ply_index) >= ctx.config.importance.slow_pace_floor:
                pace = "slow"
            sb.event("play_move", anchor=anchor, uci=ply.uci, san=ply.san, ply=ply.ply_index, pace=pace)
            sb.exit_fen = ply.fen_after
            if (ctx is not None and not overlays_used
                    and ctx.importance(ply.ply_index) >= ctx.config.importance.overlay_floor):
                end_anchor = EventAnchor(beat_id=beat.beat_id, clause_index=idx, position="end")
                # Advanced visualization (Phase 3): a king-danger heatmap when the
                # moment is about the king; otherwise the Phase 2 single overlay.
                heat = (ctx.king_heatmap(ply.ply_index)
                        if ctx.config.phase3.advanced_visualizations else None)
                if heat:
                    sb.event("heatmap", anchor=end_anchor, cells=heat)
                    overlays_used = True
                else:
                    spec = ctx.auto_overlay(ply.ply_index)
                    if spec is not None:
                        if spec["kind"] == "arrow":
                            sb.event("show_arrow", anchor=end_anchor, role="threat", **{
                                "from": spec["from"], "to": spec["to"], "color": spec["color"]})
                        else:
                            sb.event("highlight", anchor=end_anchor,
                                     squares=spec["squares"], color=spec["color"])
                        overlays_used = True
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


class _DirectorContext:
    """What the Video Director knows when decorating scenes."""

    def __init__(self, game: GameDoc, analysis: AnalysisDoc, evidence: EvidenceDoc,
                 moments: MomentsDoc, config: ProductionConfig):
        self.game = game
        self.analysis = analysis
        self.evidence = evidence
        self.config = config
        self._imp = {i.ply_index: i.score for i in moments.importances}

    def importance(self, ply_index: int) -> float:
        return self._imp.get(ply_index, 0.0)

    def auto_overlay(self, ply_index: int) -> dict | None:
        entries = {e.type: e for e in self.evidence.for_ply(ply_index)}
        for t in _OVERLAY_PRIORITY:
            if t in entries:
                spec = _overlay_for(entries[t])
                if spec is not None:
                    return spec
        return None

    def eval_after(self, ply_index: int):
        return self.analysis.plies[ply_index].eval_after

    def king_heatmap(self, ply_index: int) -> str | None:
        """Attacked squares around the defender's king, as heatmap cells -
        derived from king_exposure evidence (verified position facts)."""
        ev = next((e for e in self.evidence.for_ply(ply_index)
                   if e.type == "king_exposure"), None)
        if ev is None or len(ev.witness_squares) < 2:
            return None
        attacker = "w" if ev.params.get("side") == "black" else "b"
        return " ".join(f"{sq}:{attacker}2" for sq in ev.witness_squares[:8])


def _parallel_scene(scene_id: str, beat: Beat, line, game: GameDoc,
                    variations: VariationsDoc, config: ProductionConfig,
                    ctx, show_eval: str, chapter: str | None):
    """Parallel Universes: actual continuation (left, a COPY) vs the
    alternative line (right), synchronized move-for-move, restored at the end.
    The real game cursor never advances here - the mainline presentation
    re-tells the actual moves afterwards with full narration."""
    sb = _SceneBuilder(scene_id, "parallel", line.parent_fen, chapter)
    sb.variation_id = line.variation_id
    chip_text, _ = _VARIATION_LABELS.get(line.purpose, ("WHAT IF?", "whatif"))
    sb.event("scene_start", label="Parallel Universes", transition="fade")
    sb.event("split_start", left_label="GAME", right_label=chip_text)

    # Right board: the beat's variation cues, in line order (as in Phase 2).
    # Left board: the actual next plies, fired on the same clauses (synchronized).
    actual = [game.plies[p] for p in range(line.anchor_ply,
                                           min(line.anchor_ply + config.phase3.parallel_actual_plies,
                                               len(game.plies)))]
    var_cursor = 0
    left_cursor = 0
    for idx, clause in enumerate(beat.clauses):
        cue = clause.cue
        if cue is None or cue.type != "play_variation_move":
            continue
        anchor = EventAnchor(beat_id=beat.beat_id, clause_index=idx)
        if var_cursor < len(line.moves):
            mv = line.moves[var_cursor]
            var_cursor += 1
            sb.event("play_move", lane="variation", anchor=anchor, uci=mv.uci, san=mv.san)
        if left_cursor < len(actual):
            ply = actual[left_cursor]
            left_cursor += 1
            sb.event("play_move", lane="game", anchor=anchor, uci=ply.uci, san=ply.san,
                     ply=ply.ply_index)
    sb.beat_ids.append(beat.beat_id)

    end_anchor = EventAnchor(beat_id=beat.beat_id,
                             clause_index=len(beat.clauses) - 1, position="end")
    if line.comparison_note:
        sb.event("label", anchor=end_anchor, text=line.comparison_note, style="whatif")
    if show_eval in ("selective", "always"):
        sb.event("reveal_eval", anchor=end_anchor,
                 text=f"line: {line.eval_end.display()} · game: {line.eval_mainline.display()}",
                 wp=round(line.eval_end.white_win_prob(), 1))
    sb.event("split_end", anchor=end_anchor)
    sb.event("restore_board", anchor=end_anchor)
    sb.exit_fen = line.restore_fen
    return sb.build()


def plan_storyboard(
    game: GameDoc,
    commentary: CommentaryDoc,
    narrative: NarrativeDoc,
    moments: MomentsDoc,
    variations: VariationsDoc,
    config: ProductionConfig,
    analysis: AnalysisDoc | None = None,
    evidence: EvidenceDoc | None = None,
    collaboration=None,
    investigations=None,
) -> StoryboardDoc:
    ctx = None
    if analysis is not None and evidence is not None:
        ctx = _DirectorContext(game, analysis, evidence, moments, config)
    show_eval = config.evaluation_visibility  # "always" | "selective" | "hidden"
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
    pu_count = 0
    # Director fallback: if Parallel Universes is enabled but no line was
    # marked for it, promote multi-move lines (the explorer can still opt
    # lines out by marking at least one).
    pu_promoted: set[str] = set()
    if (config.phase3.parallel_universes
            and not any(l.split_screen for l in variations.lines)):
        pu_promoted = {l.variation_id for l in variations.lines if len(l.moves) >= 2}

    def flush() -> None:
        nonlocal current
        if current is not None:
            if current.type == "detective" and current.events:
                # Return to the present: the board snaps back to where the
                # investigation started, chronology restored.
                last_beat = current.beat_ids[-1]
                last_len = len(beats_by_id[last_beat].clauses)
                end_anchor = EventAnchor(beat_id=last_beat, clause_index=last_len - 1,
                                         position="end")
                current.event("label", anchor=end_anchor, text="BACK TO THE PRESENT",
                              style="chapter")
                current.event("show_position", anchor=end_anchor, fen=current.entry_fen)
                current.exit_fen = current.entry_fen
            scenes.append(current.build())
            current = None

    beats_by_id = {b.beat_id: b for b in commentary.beats}

    for beat in commentary.beats:
        if beat.kind == "hook":
            flush()
            hook_fen = game.plies[narrative.hook_ply].fen_before
            sb = _SceneBuilder(next_id(), "hook", hook_fen)
            sb.event("scene_start", label="A moment from the game", transition="fade")
            sb.beat_ids.append(beat.beat_id)
            _cue_events(sb, beat, game, variations, ctx)
            sb.event("show_card", anchor=EventAnchor(beat_id=beat.beat_id,
                                                     clause_index=len(beat.clauses) - 1, position="end"),
                     title=title, subtitle="Every move has a story", style="title")
            scenes.append(sb.build())
        elif beat.kind == "intro":
            flush()
            sb = _SceneBuilder(next_id(), "intro", game.setup_fen)
            sb.event("scene_start", label="", transition="fade")
            sb.beat_ids.append(beat.beat_id)
            _cue_events(sb, beat, game, variations, ctx)
            scenes.append(sb.build())
            cursor_fen = game.setup_fen
        elif beat.kind == "move":
            chapter = chapter_of_ply.get(beat.plies[0]) if beat.plies else None
            if current is None or current.type != "moves" or current.chapter != chapter:
                flush()
                current = _SceneBuilder(next_id(), "moves", cursor_fen, chapter)
                current.event("scene_start", label=chapter or "", transition="fade")
                if show_eval != "hidden":
                    current.event("graph", mode="progressive")
                if show_eval == "always":
                    current.event("eval_bar", visible=1)
            current.beat_ids.append(beat.beat_id)
            _cue_events(current, beat, game, variations, ctx)
            if beat.plies:
                cursor_fen = game.plies[max(beat.plies)].fen_after
                current.exit_fen = cursor_fen
                if show_eval == "always" and ctx is not None:
                    score = ctx.eval_after(max(beat.plies))
                    current.event("eval_bar",
                                  anchor=EventAnchor(beat_id=beat.beat_id,
                                                     clause_index=len(beat.clauses) - 1, position="end"),
                                  visible=1, wp=round(score.white_win_prob(), 1), text=score.display())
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
            sb.event("scene_start",
                     label=f"Challenge {num} · {ch.category.title()} · {ch.difficulty.upper()}",
                     transition="fade")
            sb.event("graph", mode="off")  # the eval curve would hint at the answer
            if pending_question is not None:
                sb.beat_ids.append(pending_question.beat_id)
                _cue_events(sb, pending_question, game, variations, ctx)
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
            _cue_events(sb, beat, game, variations, ctx)
            if beat.plies:
                cursor_fen = game.plies[max(beat.plies)].fen_after
                sb.exit_fen = cursor_fen
                if show_eval in ("selective", "always") and ctx is not None:
                    score = ctx.eval_after(max(beat.plies))
                    sb.event("reveal_eval",
                             anchor=EventAnchor(beat_id=beat.beat_id,
                                                clause_index=len(beat.clauses) - 1, position="end"),
                             text=score.display(), wp=round(score.white_win_prob(), 1))
            scenes.append(sb.build())
        elif beat.kind == "variation":
            flush()
            line = next((l for l in variations.lines if l.variation_id == beat.variation_id), None)
            if line is None:
                raise StoryboardError(f"beat {beat.beat_id}: unknown variation {beat.variation_id}")
            if (config.phase3.parallel_universes
                    and (line.split_screen or line.variation_id in pu_promoted)
                    and pu_count < config.phase3.max_parallel_universe_scenes):
                pu_count += 1
                scenes.append(_parallel_scene(next_id(), beat, line, game, variations,
                                              config, ctx, show_eval,
                                              chapter_of_ply.get(line.anchor_ply)))
                cursor_fen = line.restore_fen
                continue
            chip_text, chip_style = _VARIATION_LABELS.get(line.purpose, ("WHAT IF?", "whatif"))
            sb = _SceneBuilder(next_id(), "variation", line.parent_fen,
                               chapter_of_ply.get(line.anchor_ply))
            sb.variation_id = line.variation_id
            sb.event("scene_start", label=chip_text.title(), transition="fade")
            sb.event("label", text=line.label, style=chip_style)
            sb.beat_ids.append(beat.beat_id)
            _cue_events(sb, beat, game, variations, ctx)
            end_anchor = EventAnchor(beat_id=beat.beat_id,
                                     clause_index=len(beat.clauses) - 1, position="end")
            if show_eval in ("selective", "always"):
                sb.event("reveal_eval", anchor=end_anchor,
                         text=f"line: {line.eval_end.display()} · game: {line.eval_mainline.display()}",
                         wp=round(line.eval_end.white_win_prob(), 1))
            sb.event("restore_board", anchor=end_anchor)
            sb.exit_fen = line.restore_fen
            scenes.append(sb.build())
            cursor_fen = line.restore_fen
        elif beat.kind == "discussion":
            if (current is None or current.type != "discussion"
                    or current.discussion_id != beat.discussion_id):
                flush()
                current = _SceneBuilder(next_id(), "discussion", cursor_fen,
                                        chapter_of_ply.get(beat.anchor_ply or 0))
                current.discussion_id = beat.discussion_id
                current.event("scene_start", label="Alex & Sam", transition="fade")
                current.event("graph", mode="off")
                # One arrow per commentator's top validated line, clearly colored.
                disc = None
                if collaboration is not None:
                    disc = next((d for d in collaboration.discussions
                                 if d.discussion_id == beat.discussion_id), None)
                if disc is not None:
                    for finding, color in ((disc.finding_alex, "amber"), (disc.finding_sam, "green")):
                        if finding.proposed_lines and finding.proposed_lines[0].uci_moves:
                            u = finding.proposed_lines[0].uci_moves[0]
                            current.event("show_arrow", **{"from": u[:2], "to": u[2:4],
                                                           "color": color, "role": "plan"})
            current.beat_ids.append(beat.beat_id)
            current.event("speaker", anchor=EventAnchor(beat_id=beat.beat_id, clause_index=0),
                          name=beat.speaker)
            current.exit_fen = current.entry_fen  # nothing moves on the main board
        elif beat.kind == "detective":
            if (current is None or current.type != "detective"
                    or current.investigation_id != beat.investigation_id):
                flush()
                current = _SceneBuilder(next_id(), "detective", cursor_fen,
                                        chapter_of_ply.get(beat.anchor_ply or 0))
                current.investigation_id = beat.investigation_id
                current.event("scene_start", label="Chess Detective", transition="fade")
                current.event("graph", mode="off")
                current._detective_prev = None  # type: ignore[attr-defined]
            inv = None
            if investigations is not None:
                inv = next((i for i in investigations.investigations
                            if i.investigation_id == beat.investigation_id), None)
            current.beat_ids.append(beat.beat_id)
            anchor_pos = beat.anchor_ply
            prev = getattr(current, "_detective_prev", None)
            if anchor_pos is not None and prev is not None and anchor_pos != prev:
                fen = game.plies[anchor_pos].fen_after
                ev_type = "rewind" if anchor_pos < prev else "show_position"
                kwargs = {"fen": fen}
                if ev_type == "rewind":
                    kwargs["to_ply"] = anchor_pos
                current.event(ev_type, anchor=EventAnchor(beat_id=beat.beat_id, clause_index=0),
                              **kwargs)
                if inv is not None:
                    for vis in inv.recommended_visuals:
                        if vis.ply_index == anchor_pos and vis.squares:
                            current.event("highlight",
                                          anchor=EventAnchor(beat_id=beat.beat_id, clause_index=0),
                                          squares=" ".join(vis.squares), color="red")
                            break
            current._detective_prev = anchor_pos  # type: ignore[attr-defined]
        elif beat.kind == "lessons":
            if current is None or current.type != "lessons":
                flush()
                current = _SceneBuilder(next_id(), "lessons", cursor_fen)
                current.event("scene_start", label="Lessons from the game", transition="fade")
                current.event("graph", mode="full")  # the complete, now spoiler-free story
                current._lesson_idx = 0  # type: ignore[attr-defined]
            sb = current
            sb.beat_ids.append(beat.beat_id)
            lesson_positions = [l.ply_index for l in narrative.lessons]
            spoken_idx = getattr(sb, "_lesson_idx", 0)
            for idx, clause in enumerate(beat.clauses):
                if not clause.text.strip():
                    continue
                anchor = EventAnchor(beat_id=beat.beat_id, clause_index=idx)
                if spoken_idx < len(lesson_positions) and lesson_positions[spoken_idx] is not None:
                    p = lesson_positions[spoken_idx]
                    if 0 <= p < len(game.plies):
                        sb.event("show_position", anchor=anchor, fen=game.plies[p].fen_after)
                        sb.exit_fen = game.plies[p].fen_after
                sb.event("show_card", anchor=anchor,
                         title=f"Lesson {spoken_idx + 1}", subtitle=clause.text.strip(), style="lesson")
                spoken_idx += 1
            sb._lesson_idx = spoken_idx  # type: ignore[attr-defined]
            cursor_fen = sb.exit_fen
        elif beat.kind == "outro":
            flush()
            sb = _SceneBuilder(next_id(), "outro", cursor_fen)
            sb.event("scene_start", label="", transition="fade")
            sb.event("graph", mode="full")
            sb.beat_ids.append(beat.beat_id)
            _cue_events(sb, beat, game, variations, ctx)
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
        if scene.type == "parallel":
            _validate_parallel(scene, game)
            continue
        board = chess.Board(scene.entry_fen)
        var_board: chess.Board | None = None
        if scene.variation_id:
            var_board = chess.Board(scene.entry_fen)
        verified_fens = {game.setup_fen} | {p.fen_after for p in game.plies}
        for ev in scene.events:
            if ev.type in ("show_position", "rewind"):
                fen = str(ev.params["fen"])
                if scene.type in ("detective", "lessons") and fen not in verified_fens:
                    raise StoryboardError(
                        f"{scene.scene_id}/{ev.event_id}: {ev.type} targets an unverified position")
                board = chess.Board(fen)
                continue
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
        if scene.type in ("moves", "challenge", "lessons", "detective", "discussion") and board.fen() != scene.exit_fen:
            raise StoryboardError(
                f"{scene.scene_id}: exit position mismatch\n  replay: {board.fen()}\n  stored: {scene.exit_fen}")
        if scene.type == "variation" and scene.exit_fen != scene.entry_fen:
            raise StoryboardError(f"{scene.scene_id}: variation must restore its entry position")


def _validate_parallel(scene: Scene, game: GameDoc) -> None:
    """Both boards replay legally from the shared entry position; the left
    board must be exactly the actual game's continuation; the scene restores."""
    left = chess.Board(scene.entry_fen)
    right = chess.Board(scene.entry_fen)
    left_plies: list[int] = []
    for ev in scene.events:
        if ev.type != "play_move":
            continue
        target = left if ev.lane == "game" else right
        move = chess.Move.from_uci(str(ev.params["uci"]))
        if move not in target.legal_moves:
            raise StoryboardError(
                f"{scene.scene_id}/{ev.event_id}: illegal {ev.lane} move on the "
                f"{'left' if ev.lane == 'game' else 'right'} board from {target.fen()}")
        if ev.lane == "game":
            if "ply" not in ev.params:
                raise StoryboardError(f"{scene.scene_id}: left-board move missing its ply reference")
            p = int(ev.params["ply"])
            if not 0 <= p < len(game.plies) or game.plies[p].uci != str(ev.params["uci"]):
                raise StoryboardError(
                    f"{scene.scene_id}: left-board move {ev.params['uci']} is not the actual "
                    f"game move at ply {p}")
            if game.plies[p].fen_before != target.fen():
                raise StoryboardError(
                    f"{scene.scene_id}: left board out of step with the actual game at ply {p}")
            if left_plies and p != left_plies[-1] + 1:
                raise StoryboardError(f"{scene.scene_id}: left-board plies not consecutive")
            left_plies.append(p)
        target.push(move)
    if scene.exit_fen != scene.entry_fen:
        raise StoryboardError(f"{scene.scene_id}: parallel scene must restore its entry position")
    if not any(e.type == "split_end" for e in scene.events):
        raise StoryboardError(f"{scene.scene_id}: missing split_end")
