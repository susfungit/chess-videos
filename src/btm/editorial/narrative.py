"""Narrative pass: one whole-game LLM call producing the story plan."""
from __future__ import annotations

from btm.config import ProductionConfig
from btm.editorial.prompts import SYSTEM_BASE, narrative_user_prompt
from btm.models import AnalysisDoc, GameDoc, MomentsDoc
from btm.models.content_docs import HistoricalFactsDoc, NarrativeDoc, NarrativePayload
from btm.providers.llm import LLMError, LLMProvider


def _validate(payload: NarrativePayload, n_plies: int) -> list[str]:
    errors: list[str] = []
    chapters = payload.chapters
    if not 2 <= len(chapters) <= 6:
        errors.append(f"need 2-6 chapters, got {len(chapters)}")
    expected = 0
    for ch in chapters:
        if ch.start_ply != expected:
            errors.append(f"chapter {ch.chapter_id} starts at ply {ch.start_ply}, expected {expected}")
        if ch.end_ply < ch.start_ply:
            errors.append(f"chapter {ch.chapter_id} has end before start")
        expected = ch.end_ply + 1
    if chapters and chapters[-1].end_ply != n_plies - 1:
        errors.append(f"last chapter must end at ply {n_plies - 1}")
    if not 0 <= payload.hook_ply < n_plies:
        errors.append(f"hook_ply {payload.hook_ply} out of range")
    if not 3 <= len(payload.lessons) <= 5:
        errors.append(f"need 3-5 lessons, got {len(payload.lessons)}")
    for tp in payload.turning_points:
        if not 0 <= tp.ply_index < n_plies:
            errors.append(f"turning point ply {tp.ply_index} out of range")
    return errors


def generate_narrative(
    game: GameDoc,
    analysis: AnalysisDoc,
    moments: MomentsDoc,
    facts: HistoricalFactsDoc | None,
    config: ProductionConfig,
    llm: LLMProvider,
) -> NarrativeDoc:
    context = {"game": game, "analysis": analysis, "moments": moments, "facts": facts}
    user = narrative_user_prompt(game, analysis, moments, facts, config)
    payload = llm.generate("narrative", SYSTEM_BASE, user, NarrativePayload, context=context)
    errors = _validate(payload, len(game.plies))
    if errors:
        retry_user = user + "\n\nYour previous plan had these problems - fix them:\n" + "\n".join(
            f"- {e}" for e in errors
        )
        payload = llm.generate("narrative", SYSTEM_BASE, retry_user, NarrativePayload, context=context)
        errors = _validate(payload, len(game.plies))
        if errors:
            raise LLMError(f"narrative plan invalid after retry: {errors}")
    return NarrativeDoc(game_id=game.game_id, **payload.model_dump())
