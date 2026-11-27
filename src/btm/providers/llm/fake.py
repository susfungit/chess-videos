"""Deterministic fake LLM for tests and dry runs. Synthesizes minimal valid
responses directly from the structured context - no network, no cost."""
from __future__ import annotations

from typing import Type, TypeVar

from pydantic import BaseModel

from btm.config import LLMConfig
from btm.models.content_docs import (
    Beat,
    BeatList,
    Chapter,
    Claim,
    Clause,
    Cue,
    NarrativePayload,
    TurningPoint,
)
from btm.providers.llm.base import LLMUsage

T = TypeVar("T", bound=BaseModel)


class FakeLLMProvider:
    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg
        self.usage = LLMUsage()

    def generate(self, task: str, system: str, user: str, response_model: Type[T],
                 context: dict | None = None) -> T:
        self.usage.add(task, 0, 0, 0.0)
        assert context is not None, "fake provider needs context"
        if task == "narrative":
            return self._narrative(context)  # type: ignore[return-value]
        if task == "framing":
            return self._framing(context)  # type: ignore[return-value]
        if task.startswith("chapter"):
            return self._chapter(context)  # type: ignore[return-value]
        if task == "rewrite_beat":
            return self._rewrite(context)  # type: ignore[return-value]
        if task.startswith("dialogue:"):
            return self._dialogue(context)  # type: ignore[return-value]
        if task.startswith("detective:"):
            return self._detective_narration(context)  # type: ignore[return-value]
        raise ValueError(f"fake provider: unknown task {task}")

    # ------------------------------------------------------------ phase 3
    def converse(self, task: str, system: str, messages: list[dict],
                 context: dict | None = None) -> str:
        """Scripted agent behavior: exercises the real tool loop deterministically."""
        import json

        self.usage.add(task, 0, 0, 0.0)
        ctx = context or {}
        round_no = int(ctx.get("_round", 1))
        name = task.split(":", 1)[-1]

        def last_tool_result(tool: str) -> dict:
            for m in reversed(messages):
                if m["role"] == "user" and m["content"].startswith(f"TOOL RESULT ({tool})"):
                    try:
                        return json.loads(m["content"].split(":", 1)[1])
                    except (json.JSONDecodeError, IndexError):
                        return {}
            return {}

        if name in ("alex", "sam"):
            # State-driven (robust to interleaved error rounds): fetch
            # candidates, then the position, then validate a line, then finish.
            ply = int(ctx["ply_index"])
            cands = last_tool_result("get_candidate_moves").get("candidates", [])
            pos = last_tool_result("get_position")
            check = last_tool_result("validate_variation")
            if not cands:
                return json.dumps({"action": "tool", "tool": "get_candidate_moves",
                                   "args": {"ply_index": ply}})
            if not pos:
                return json.dumps({"action": "tool", "tool": "get_position",
                                   "args": {"ply_index": ply}})
            pick = cands[0] if name == "sam" or len(cands) < 2 else cands[1]
            if not check:
                return json.dumps({"action": "tool", "tool": "validate_variation",
                                   "args": {"fen": pos.get("fen_before"),
                                            "uci_moves": [pick["uci"]]}})
            line = {"from_ply": ply, "uci_moves": [pick["uci"]],
                    "san_line": check.get("san_line", []),
                    "end_eval": check.get("end_eval") or check.get("end", ""),
                    "purpose": "test", "validated": bool(check.get("legal"))}
            stance = ("The position demands energy." if name == "alex"
                      else "Quiet consolidation keeps control.")
            return json.dumps({"action": "final", "result": {
                "speaker": name, "ply_index": ply, "stance": stance,
                "observations": [{"statement": f"top candidate here is {cands[0]['san']}",
                                  "source": "tool:get_candidate_moves"}],
                "proposed_lines": [line], "confidence": "medium"}})

        if name.endswith("_review"):
            speaker = name.split("_")[0]
            return json.dumps({"action": "final", "result": {
                "speaker": speaker,
                "agreements": ["the engine's top line is sound"],
                "challenges": [] if speaker == "alex" else [
                    {"point": "the attack may be premature", "reason": "defensive resources exist",
                     "requested_check": None}],
                "verdict": "agreed on the essentials"}})

        if name == "detective":
            critical = int(ctx["critical_ply"])
            if round_no == 1:
                return json.dumps({"action": "tool", "tool": "get_position_evaluation",
                                   "args": {"ply_index": critical}})
            ev = last_tool_result("get_position_evaluation")
            return json.dumps({"action": "final", "result": {
                "schema_version": "btm-0.1", "kind": "investigation",
                "game_id": ctx.get("game_id", "g"),
                "investigation_id": f"inv_{critical}", "objective": "test objective",
                "critical_ply": critical,
                "positions_examined": [max(0, critical - 2), critical],
                "observations": [{"statement": f"the move lost {ev.get('loss_win_prob', '?')} win points",
                                  "source": "tool:get_position_evaluation"}],
                "contributing_decisions": [
                    {"ply_index": critical, "role": "immediate_cause",
                     "explanation": "the mistake itself was the decisive moment",
                     "sources": ["tool:get_position_evaluation"]}],
                "alternatives": [], "confidence": "medium",
                "limitations": "test fixture investigation",
                "lessons": ["check forcing replies before committing"],
                "recommended_visuals": []}})

        if name == "explorer":
            existing = ctx.get("existing")
            proposals = []
            for l in (existing.lines if existing else [])[:2]:
                proposals.append({"anchor_ply": l.anchor_ply,
                                  "uci_moves": [m.uci for m in l.moves],
                                  "purpose": l.purpose, "split_screen": True,
                                  "comparison_note": "test comparison",
                                  "rationale": "kept automatic line"})
            return json.dumps({"action": "final", "result": {
                "schema_version": "btm-0.1", "kind": "explorer",
                "game_id": ctx.get("game_id", "g"), "proposals": proposals}})

        raise ValueError(f"fake converse: unknown agent task {task}")

    def _dialogue(self, ctx: dict) -> BeatList:
        disc = ctx["discussion"]
        a_line = disc.finding_alex.proposed_lines
        s_line = disc.finding_sam.proposed_lines
        a_san = " ".join(a_line[0].san_line) if a_line else "the forcing try"
        s_san = " ".join(s_line[0].san_line) if s_line else "the quiet path"
        return BeatList(beats=[
            Beat(beat_id="d1", kind="discussion", speaker="alex",
                 discussion_id=disc.discussion_id, anchor_ply=disc.ply_index,
                 clauses=[Clause(text=f"I love the energy of {a_san} here.")]),
            Beat(beat_id="d2", kind="discussion", speaker="sam",
                 discussion_id=disc.discussion_id, anchor_ply=disc.ply_index,
                 clauses=[Clause(text=f"Tempting, but {s_san} keeps everything under control.")]),
            Beat(beat_id="d3", kind="discussion", speaker="alex",
                 discussion_id=disc.discussion_id, anchor_ply=disc.ply_index,
                 clauses=[Clause(text="Fair enough. Back to the game.")]),
        ])

    def _detective_narration(self, ctx: dict) -> BeatList:
        inv = ctx["investigation"]
        earliest = min(inv.positions_examined)
        return BeatList(beats=[
            Beat(beat_id="t1", kind="detective", investigation_id=inv.investigation_id,
                 anchor_ply=inv.critical_ply,
                 clauses=[Clause(text="Where did this really go wrong? Let's rewind.")]),
            Beat(beat_id="t2", kind="detective", investigation_id=inv.investigation_id,
                 anchor_ply=earliest,
                 clauses=[Clause(text="A few moves earlier, the warning signs were already there.")]),
            Beat(beat_id="t3", kind="detective", investigation_id=inv.investigation_id,
                 anchor_ply=inv.critical_ply,
                 clauses=[Clause(text="The verdict: the final mistake was the decisive one.")]),
        ])

    def _narrative(self, ctx: dict) -> NarrativePayload:
        game = ctx["game"]
        moments = ctx["moments"]
        n = len(game.plies)
        mid = n // 2
        hook_ply = moments.key_moments[0] if moments.key_moments else n - 1
        return NarrativePayload(
            theme=moments.theme,
            hook_idea="Show the key position and ask what happens next.",
            hook_ply=hook_ply,
            chapters=[
                Chapter(chapter_id="c1", title="The Opening", start_ply=0, end_ply=mid - 1,
                        summary="Both sides develop.", teaching_points=["Develop your pieces."]),
                Chapter(chapter_id="c2", title="The Finish", start_ply=mid, end_ply=n - 1,
                        summary="The game is decided.", teaching_points=["Convert your advantage."]),
            ],
            turning_points=[TurningPoint(ply_index=hook_ply, why="largest evaluation swing")],
            lessons=["Develop quickly.", "Keep your king safe.", "Calculate forcing moves."],
            closing_idea="Recap the lessons.",
        )

    def _framing(self, ctx: dict) -> BeatList:
        facts = ctx.get("facts")
        intro_claims = []
        intro_text = "Welcome to the game."
        if facts and facts.facts:
            intro_claims = [Claim(type="history", fact_id=facts.facts[0].fact_id)]
            intro_text = facts.facts[0].statement
        return BeatList(beats=[
            Beat(beat_id="hook", kind="hook",
                 clauses=[Clause(text="Watch this position closely. What would you play?")]),
            Beat(beat_id="intro", kind="intro",
                 clauses=[Clause(text=intro_text)], claims=intro_claims),
            Beat(beat_id="lessons", kind="lessons",
                 clauses=[Clause(text=f"Lesson: {l.text}") for l in ctx["narrative"].lessons[:3]]),
            Beat(beat_id="outro", kind="outro",
                 clauses=[Clause(text="Thanks for watching. How many challenges did you solve?")]),
        ])

    def _chapter(self, ctx: dict) -> BeatList:
        game = ctx["game"]
        evidence = ctx["evidence"]
        chapter: Chapter = ctx["chapter"]
        challenge_plies = {c.ply_index: c for c in ctx.get("challenges", [])}
        variations = ctx.get("variations", [])
        beats: list[Beat] = []
        for ply in game.plies:
            if not (chapter.start_ply <= ply.ply_index <= chapter.end_ply):
                continue
            side = "White" if ply.side == "white" else "Black"
            ev = next((e for e in evidence.for_ply(ply.ply_index) if e.type == "piece_on"), None)
            claims = [Claim(type="piece_on", evidence_id=ev.evidence_id)] if ev else []
            if ply.ply_index in challenge_plies:
                ch = challenge_plies[ply.ply_index]
                beats.append(Beat(
                    beat_id=f"q{ply.ply_index}", kind="challenge_question",
                    chapter_id=chapter.chapter_id, challenge_id=ch.challenge_id,
                    clauses=[Clause(text="Here is a challenge. What is the strongest move? Pause if you need more time.")],
                ))
                beats.append(Beat(
                    beat_id=f"r{ply.ply_index}", kind="challenge_reveal",
                    chapter_id=chapter.chapter_id, challenge_id=ch.challenge_id,
                    plies=[ply.ply_index],
                    clauses=[Clause(text=f"The answer is {ply.san}.",
                                    cue=Cue(type="play_move", params={"ply": ply.ply_index}))],
                    claims=claims,
                ))
            else:
                beats.append(Beat(
                    beat_id=f"m{ply.ply_index}", kind="move", chapter_id=chapter.chapter_id,
                    plies=[ply.ply_index],
                    clauses=[Clause(text=f"{side} plays {ply.san}.",
                                    cue=Cue(type="play_move", params={"ply": ply.ply_index}))],
                    claims=claims,
                ))
            for line in variations:
                if line.anchor_ply == ply.ply_index:
                    beats.append(Beat(
                        beat_id=f"v{ply.ply_index}", kind="variation",
                        chapter_id=chapter.chapter_id, variation_id=line.variation_id,
                        clauses=[
                            Clause(text=f"Instead, consider {line.moves[0].san}.",
                                   cue=Cue(type="play_variation_move", params={"move_index": 0})),
                            Clause(text="Back to the game.")],
                        claims=[Claim(type="variation", variation_id=line.variation_id)],
                    ))
        return BeatList(beats=beats)

    def _rewrite(self, ctx: dict) -> Beat:
        beat: Beat = ctx["beat"]
        fixed = beat.model_copy(deep=True)
        fixed.clauses = [Clause(text="The game continues.", cue=c.cue) for c in beat.clauses[:1]]
        fixed.claims = []
        return fixed
