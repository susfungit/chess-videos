"""Commentary pass: chapter-batched beat generation, normalization, and the
verify -> targeted-rewrite loop."""
from __future__ import annotations

import json

from btm.config import ProductionConfig
from btm.editorial.prompts import (
    PROMPT_VERSION,
    SYSTEM_BASE,
    chapter_user_prompt,
    framing_user_prompt,
    rewrite_user_prompt,
)
from btm.editorial.verify import verify_commentary
from btm.models import AnalysisDoc, EvidenceDoc, GameDoc, MomentsDoc, VariationsDoc
from btm.models.content_docs import (
    Beat,
    BeatDraft,
    BeatList,
    CheckReport,
    Clause,
    CommentaryDoc,
    Cue,
    CueParams,
    DetectiveList,
    DialogueList,
    DraftList,
    HistoricalFactsDoc,
    NarrativeDoc,
)
from btm.providers.llm import LLMError, LLMProvider

_FRAMING_RESERVE_FRACTION = 0.2
_MAX_REWRITE_ROUNDS = 3
# Claim types whose missing evidence_id may be attached mechanically when the
# covered position proves exactly that fact.
_EVIDENCE_REPAIR_TYPES = {"mate", "check", "capture", "castle", "promotion", "en_passant",
                          "forced_move", "fork", "skewer", "discovered_attack", "pin"}


class ScriptError(RuntimeError):
    """Verification still failing after the rewrite budget."""

    def __init__(self, report: CheckReport, doc: CommentaryDoc | None = None):
        self.report = report
        self.doc = doc
        lines = "\n".join(f"  [{c.check_id}] {c.beat_id or '-'}: {c.message}" for c in report.failures)
        super().__init__(f"commentary failed verification:\n{lines}")


def _chapter_budgets(narrative: NarrativeDoc, moments: MomentsDoc, total_budget: int) -> dict[str, int]:
    framing = int(total_budget * _FRAMING_RESERVE_FRACTION)
    remaining = total_budget - framing
    imp = {i.ply_index: i.score for i in moments.importances}
    weights = {
        ch.chapter_id: sum(0.2 + imp.get(p, 0.0) for p in range(ch.start_ply, ch.end_ply + 1))
        for ch in narrative.chapters
    }
    total_w = sum(weights.values()) or 1.0
    return {"__framing__": framing,
            **{cid: max(60, int(remaining * w / total_w)) for cid, w in weights.items()}}


def _normalize(beats: list[Beat], game: GameDoc, variations: VariationsDoc,
               evidence=None) -> list[Beat]:
    """Deterministic repairs that are not editorial judgments: ordering,
    missing move cues, plies adopted from cues, and uniquely-resolvable
    evidence references."""
    for beat in beats:
        if beat.kind not in ("move", "challenge_reveal") or not beat.clauses:
            continue
        # A beat that cues moves but forgot to declare its plies covers them.
        if not beat.plies:
            cued = sorted({c.cue.params.ply for c in beat.clauses
                           if c.cue and c.cue.type == "play_move" and c.cue.params.ply is not None})
            beat.plies = [p for p in cued if 0 <= p < len(game.plies)]

    if evidence is not None:
        for beat in beats:
            allowed = set(beat.plies) | ({min(beat.plies) - 1} if beat.plies else set())
            kept = []
            for claim in beat.claims:
                if claim.evidence_id is None and claim.type in _EVIDENCE_REPAIR_TYPES:
                    matches = ([e for e in evidence.entries
                                if e.type == claim.type and e.ply_index in allowed]
                               if allowed else [])
                    if matches:
                        claim.evidence_id = matches[-1].evidence_id  # latest covered ply
                        kept.append(claim)
                    # else: unprovable here - drop rather than fail the run
                else:
                    kept.append(claim)
            beat.claims = kept

    # Ensure every covered ply has a play_move cue; insert at a sensible clause.
    for beat in beats:
        if beat.kind not in ("move", "challenge_reveal") or not beat.clauses:
            continue
        cued = {c.cue.params.ply for c in beat.clauses if c.cue and c.cue.type == "play_move"}
        missing = [p for p in beat.plies if p not in cued]
        for k, ply in enumerate(missing):
            idx = min(k, len(beat.clauses) - 1)
            clause = beat.clauses[idx]
            if clause.cue is None:
                clause.cue = Cue(type="play_move", params=CueParams(ply=ply))
            else:
                beat.clauses.insert(
                    idx + 1, type(clause)(text="", cue=Cue(type="play_move", params=CueParams(ply=ply)))
                )

    # Order: hook, intro, body (by ply, with variations before their anchor and
    # challenge questions before reveals), lessons, outro.
    # Detective beats travel as one block anchored after their critical ply.
    inv_group: dict[str, float] = {}
    for b in beats:
        if b.kind == "detective" and b.investigation_id:
            cur = inv_group.get(b.investigation_id, -1.0)
            inv_group[b.investigation_id] = max(cur, float(b.anchor_ply or 0))

    def sort_key(pos_beat: tuple[int, Beat]):
        pos, beat = pos_beat
        kind_rank = {"hook": 0, "intro": 1, "lessons": 3, "outro": 4}
        if beat.kind in kind_rank:
            return (kind_rank[beat.kind], 0, 0, pos)
        if beat.plies:
            return (2, float(min(beat.plies)), 1, pos)
        if beat.kind == "variation" and beat.variation_id:
            line = next((l for l in variations.lines if l.variation_id == beat.variation_id), None)
            anchor = line.anchor_ply if line else 10_000
            return (2, float(anchor), 0, pos)
        if beat.kind == "challenge_question":
            # The reveal beat carries the ply; find it among the other beats.
            return (2, float(_challenge_ply(beats, beat)), 0, pos)
        if beat.kind == "discussion":
            # Discussed position is BEFORE its anchor move: after any variation,
            # before the move itself.
            return (2, float(beat.anchor_ply or 10_000), 0.6, pos)
        if beat.kind == "detective" and beat.investigation_id:
            # Right after the investigated mistake was shown.
            return (2, inv_group.get(beat.investigation_id, 10_000.0) + 1, 0.1, pos)
        return (2, 10_000.0, 2, pos)

    ordered = [b for _, b in sorted(enumerate(beats), key=sort_key)]
    for n, beat in enumerate(ordered, start=1):
        beat.beat_id = f"b{n:03d}"
    return ordered


def _challenge_ply(beats: list[Beat], question: Beat) -> int:
    for b in beats:
        if b.kind == "challenge_reveal" and b.challenge_id == question.challenge_id and b.plies:
            return min(b.plies)
    return 10_000


def generate_commentary(
    game: GameDoc,
    analysis: AnalysisDoc,
    evidence: EvidenceDoc,
    moments: MomentsDoc,
    variations: VariationsDoc,
    narrative: NarrativeDoc,
    facts: HistoricalFactsDoc | None,
    config: ProductionConfig,
    llm: LLMProvider,
    log=lambda msg: None,
    initial_doc: CommentaryDoc | None = None,
    collaboration=None,      # Phase 3: CollaborationDoc -> dialogue beats
    investigations=None,     # Phase 3: InvestigationsDoc -> detective beats
) -> tuple[CommentaryDoc, CheckReport]:
    budgets = _chapter_budgets(narrative, moments, config.word_budget)

    if initial_doc is not None:
        # Repair path: resume from a previously generated (possibly failing)
        # document instead of paying for regeneration.
        log(f"script: repairing previous attempt ({len(initial_doc.beats)} beats)")
        beats = [b.model_copy(deep=True) for b in initial_doc.beats]
    else:
        # Generation uses lean draft schemas (the API rejects over-complex
        # response schemas); drafts convert to full Beats, whose Phase 3
        # fields are set programmatically below.
        framing_ctx = {"game": game, "narrative": narrative, "facts": facts, "moments": moments}
        framing = llm.generate(
            "framing", SYSTEM_BASE,
            framing_user_prompt(game, analysis, narrative, facts, len(moments.challenges),
                                config, budgets["__framing__"]),
            DraftList, context=framing_ctx,
        )
        log(f"framing: {len(framing.beats)} beats")

        beats = [d.to_beat() for d in framing.beats]
        for chapter in narrative.chapters:
            ch_vars = [l for l in variations.lines if chapter.start_ply <= l.anchor_ply <= chapter.end_ply]
            ch_chal = [c for c in moments.challenges if chapter.start_ply <= c.ply_index <= chapter.end_ply]
            ctx = {"game": game, "analysis": analysis, "evidence": evidence, "chapter": chapter,
                   "variations": ch_vars, "challenges": ch_chal, "narrative": narrative}
            imp_by_ply = {i.ply_index: i.score for i in moments.importances}
            result = llm.generate(
                f"chapter:{chapter.chapter_id}", SYSTEM_BASE,
                chapter_user_prompt(game, analysis, evidence, chapter, ch_vars, ch_chal,
                                    narrative, config, budgets[chapter.chapter_id],
                                    importances=imp_by_ply),
                DraftList, context=ctx,
            )
            log(f"chapter {chapter.chapter_id} ({chapter.title}): {len(result.beats)} beats")
            beats.extend(d.to_beat() for d in result.beats)

    if initial_doc is None:
        from btm.editorial.prompts import detective_user_prompt, dialogue_user_prompt

        for di, disc in enumerate(collaboration.discussions if collaboration else []):
            result = llm.generate(
                f"dialogue:{disc.discussion_id}", SYSTEM_BASE,
                dialogue_user_prompt(game, analysis, disc, config),
                DialogueList, context={"discussion": disc, "game": game})
            for n, line in enumerate(result.lines[:6]):
                beats.append(Beat(
                    beat_id=f"dlg{di}_{n}", kind="discussion", speaker=line.speaker,
                    discussion_id=disc.discussion_id, anchor_ply=disc.ply_index,
                    clauses=[Clause(text=line.text)]))
            log(f"dialogue {disc.discussion_id}: {len(result.lines)} lines")
        for inv in (investigations.investigations if investigations else []):
            result = llm.generate(
                f"detective:{inv.investigation_id}", SYSTEM_BASE,
                detective_user_prompt(game, inv, config),
                DetectiveList, context={"investigation": inv, "game": game})
            allowed = set(inv.positions_examined) | {inv.critical_ply}
            for n, line in enumerate(result.lines[:5]):
                anchor = line.anchor_ply if line.anchor_ply in allowed else inv.critical_ply
                beats.append(Beat(
                    beat_id=f"det_{inv.investigation_id}_{n}", kind="detective",
                    investigation_id=inv.investigation_id, anchor_ply=anchor,
                    clauses=[Clause(text=line.text)]))
            log(f"detective {inv.investigation_id}: {len(result.lines)} lines")

    beats = _normalize(beats, game, variations, evidence)
    doc = CommentaryDoc(
        game_id=game.game_id, beats=beats,
        model=(initial_doc.model if initial_doc is not None
               else getattr(getattr(llm, "cfg", None), "model", "unknown")),
        prompt_version=PROMPT_VERSION,
        total_words=sum(b.word_count() for b in beats),
    )

    report = verify_commentary(doc, game, analysis, evidence, moments, variations, facts, config, collaboration=collaboration, investigations=investigations)
    rounds = 0
    chapters_regenerated: set[str] = set()
    while not report.ok and rounds < _MAX_REWRITE_ROUNDS:
        rounds += 1
        by_beat: dict[str, list[str]] = {}
        doc_level: list[str] = []
        for c in report.failures:
            if c.beat_id:
                by_beat.setdefault(c.beat_id, []).append(f"[{c.check_id}] {c.message}")
            else:
                doc_level.append(f"[{c.check_id}] {c.message}")
        if initial_doc is None and len(by_beat) > max(6, len(doc.beats) // 3):
            # Systemic failure - per-beat rewrites would burn budget without
            # fixing the root cause. Stop and report. (Repair mode is exempt:
            # many small targeted fixes are exactly what repairs are for, and
            # the round limit still bounds the spend.)
            raise ScriptError(report, doc)
        # Coverage gaps are chapter-level: regenerate the affected chapter(s)
        # once, with the missing plies named explicitly.
        covered = {p for b in doc.beats if b.kind in ("move", "challenge_reveal") for p in b.plies}
        missing = sorted(set(range(len(game.plies))) - covered)
        if missing:
            fixed_any = False
            for chapter in narrative.chapters:
                ch_missing = [p for p in missing if chapter.start_ply <= p <= chapter.end_ply]
                if not ch_missing or chapter.chapter_id in chapters_regenerated:
                    continue
                chapters_regenerated.add(chapter.chapter_id)
                fixed_any = True
                log(f"coverage repair: regenerating chapter {chapter.chapter_id} "
                    f"(missing plies {ch_missing[0]}..{ch_missing[-1]})")
                ch_vars = [l for l in variations.lines
                           if chapter.start_ply <= l.anchor_ply <= chapter.end_ply]
                ch_chal = [c for c in moments.challenges
                           if chapter.start_ply <= c.ply_index <= chapter.end_ply]
                imp_by_ply = {i.ply_index: i.score for i in moments.importances}
                prompt = chapter_user_prompt(
                    game, analysis, evidence, chapter, ch_vars, ch_chal, narrative,
                    config, budgets.get(chapter.chapter_id, 200), importances=imp_by_ply)
                prompt += ("\n\nPREVIOUS ATTEMPT FAILED COVERAGE: plies "
                           f"{ch_missing} were never explained. Every ply "
                           f"{chapter.start_ply}-{chapter.end_ply} MUST appear in exactly one beat.")
                result = llm.generate(f"chapter:{chapter.chapter_id}:coverage", SYSTEM_BASE,
                                      prompt, DraftList,
                                      context={"game": game, "analysis": analysis,
                                               "evidence": evidence, "chapter": chapter,
                                               "variations": ch_vars, "challenges": ch_chal,
                                               "narrative": narrative})
                in_range = set(range(chapter.start_ply, chapter.end_ply + 1))
                chal_ids = {c.challenge_id for c in ch_chal}
                var_ids = {l.variation_id for l in ch_vars}

                def _owned(b) -> bool:
                    if b.kind == "move":
                        return bool(b.plies) and set(b.plies) <= in_range
                    if b.kind in ("challenge_question", "challenge_reveal"):
                        return b.challenge_id in chal_ids
                    if b.kind == "variation":
                        return b.variation_id in var_ids
                    return False

                doc.beats = [b for b in doc.beats if not _owned(b)]
                doc.beats.extend(d.to_beat() for d in result.beats)
            if fixed_any:
                doc.beats = _normalize(doc.beats, game, variations, evidence)
                doc.total_words = sum(b.word_count() for b in doc.beats)
                report = verify_commentary(doc, game, analysis, evidence, moments, variations,
                                           facts, config, collaboration=collaboration,
                                           investigations=investigations)
                continue
        if not by_beat:
            break  # only doc-level failures remain; rewriting beats won't help
        log(f"verification round {rounds}: rewriting {len(by_beat)} beats "
            f"({sum(len(v) for v in by_beat.values())} failures)")
        for beat_id, errors in by_beat.items():
            beat = doc.beat_by_id(beat_id)
            if beat is None:
                continue
            draft = llm.generate(
                "rewrite_beat", SYSTEM_BASE,
                rewrite_user_prompt(game, analysis, evidence,
                                    json.dumps(beat.model_dump(), indent=2), errors, config),
                BeatDraft, context={"beat": beat, "errors": errors, "game": game, "evidence": evidence},
            )
            fixed = draft.to_beat()
            fixed.beat_id, fixed.kind = beat.beat_id, beat.kind
            fixed.discussion_id, fixed.investigation_id = beat.discussion_id, beat.investigation_id
            fixed.anchor_ply = beat.anchor_ply
            idx = doc.beats.index(beat)
            doc.beats[idx] = fixed
        doc.beats = _normalize(doc.beats, game, variations, evidence)
        doc.total_words = sum(b.word_count() for b in doc.beats)
        report = verify_commentary(doc, game, analysis, evidence, moments, variations, facts, config, collaboration=collaboration, investigations=investigations)

    # Budget-only trimming: shorten the longest beats, leave the rest intact.
    trim_rounds = 0
    while (not report.ok and trim_rounds < 2
           and all(c.check_id == "budget" for c in report.failures)):
        trim_rounds += 1
        target_total = int(config.word_budget * 1.05)
        cut_needed = doc.total_words - target_total
        candidates = sorted(
            (b for b in doc.beats if b.kind in ("move", "variation", "challenge_reveal", "intro", "hook")),
            key=lambda b: b.word_count(), reverse=True,
        )
        to_trim: list[Beat] = []
        for b in candidates:
            if cut_needed <= 0:
                break
            reducible = max(0, b.word_count() - 20)
            if reducible > 10:
                to_trim.append(b)
                cut_needed -= int(reducible * 0.45)
        log(f"trim round {trim_rounds}: shortening {len(to_trim)} beats "
            f"({doc.total_words} words, target {target_total})")
        for beat in to_trim:
            target = max(18, int(beat.word_count() * 0.55))
            draft = llm.generate(
                "rewrite_beat", SYSTEM_BASE,
                rewrite_user_prompt(game, analysis, evidence,
                                    json.dumps(beat.model_dump(), indent=2),
                                    [f"too long: shorten this beat to at most {target} words; keep the "
                                     "cues, keep only the claims your shorter text still makes"],
                                    config),
                BeatDraft, context={"beat": beat, "errors": ["too long"], "game": game, "evidence": evidence},
            )
            fixed = draft.to_beat()
            fixed.beat_id, fixed.kind = beat.beat_id, beat.kind
            fixed.discussion_id, fixed.investigation_id = beat.discussion_id, beat.investigation_id
            fixed.anchor_ply = beat.anchor_ply
            doc.beats[doc.beats.index(beat)] = fixed
        doc.beats = _normalize(doc.beats, game, variations, evidence)
        doc.total_words = sum(b.word_count() for b in doc.beats)
        report = verify_commentary(doc, game, analysis, evidence, moments, variations, facts, config, collaboration=collaboration, investigations=investigations)

    if not report.ok:
        raise ScriptError(report, doc)
    return doc, report
