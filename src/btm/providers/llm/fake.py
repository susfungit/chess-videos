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
        raise ValueError(f"fake provider: unknown task {task}")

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
