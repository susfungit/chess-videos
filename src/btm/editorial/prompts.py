"""Prompt construction for the editorial LLM calls.

Prompts give the model only verified data (engine analysis, board evidence,
curated history) and demand typed claims for every factual statement, so the
deterministic verifier can replay everything it says.
"""
from __future__ import annotations

from btm.config import ProductionConfig
from btm.models import AnalysisDoc, EvidenceDoc, GameDoc, MomentsDoc
from btm.models.chess_docs import Challenge, VariationLine
from btm.models.content_docs import Chapter, HistoricalFactsDoc, NarrativeDoc

PROMPT_VERSION = "p2"

SYSTEM_BASE = """You are the editorial team of "Beyond the Move", a chess video studio: \
a grandmaster-level analyst, a professional coach, and a documentary storyteller working together.

You write narration for an educational chess video. Hard rules:
1. CHESS TRUTH IS NON-NEGOTIABLE. You may only state chess facts that appear in the \
provided engine analysis, evidence list, or variation lines. Never invent moves, threats, \
evaluations, or tactics.
2. Every factual chess statement in your narration must be backed by a typed claim \
referencing the evidence id, variation id, or analysis fact that proves it.
3. Historical statements may ONLY paraphrase the provided historical facts, and must carry \
a "history" claim with the fact_id. No invented quotes, dates, venues, thoughts, or drama.
4. Distinguish facts from interpretation. Strategic intent must be hedged \
("the idea is...", "this prepares...") and claims-free statements must be interpretive, not factual.
5. Write for the EAR, not the eye: short sentences, natural rhythm, no dense notation chains. \
You may write moves in SAN (like Nf3 or O-O-O) - they will be spoken aloud properly.
6. Teach. Explain what a move does, what it threatens or prevents, and what the viewer \
should learn - not just that it was played."""


def audience_style(config: ProductionConfig) -> str:
    notes = {
        "beginner": "Audience: beginners. Explain ideas in plain language, avoid long lines, define terms briefly.",
        "intermediate": "Audience: intermediate club players. Use tactical vocabulary freely, keep lines short.",
        "advanced": "Audience: advanced players. Discuss candidate moves and nuances; stay concise.",
        "expert": "Audience: experts. Precision over simplicity; cover critical alternatives.",
        "entertainment": "Audience: general viewers. Prioritize story and clarity over depth.",
    }
    return notes[config.audience] + f" Style: {config.style}. Detail level: {config.detail}."


def ply_label(game: GameDoc, ply_index: int) -> str:
    p = game.plies[ply_index]
    dots = "." if p.side == "white" else "..."
    return f"{p.fullmove_number}{dots}{p.san}"


def ply_table(game: GameDoc, analysis: AnalysisDoc, start: int, end: int) -> str:
    rows = []
    for i in range(start, end + 1):
        pa = analysis.plies[i]
        alts = ", ".join(
            f"{c.san} ({c.score.display()})" for c in pa.candidates[:3] if c.uci != game.plies[i].uci
        )
        tags = f" tags[{','.join(pa.tags)}]" if pa.tags else ""
        rows.append(
            f"ply {i}: {ply_label(game, i)} [{pa.classification}, eval after {pa.eval_after.display()}, "
            f"loss {pa.loss_win_prob:.1f}wp]{tags}"
            + (f" | alternatives: {alts}" if alts else "")
        )
    return "\n".join(rows)


def evidence_block(evidence: EvidenceDoc, ply_index: int, max_entries: int = 14) -> str:
    entries = evidence.for_ply(ply_index)
    priority = {"mate": 0, "check": 1, "capture": 1, "castle": 1, "promotion": 1, "en_passant": 1,
                "fork": 2, "skewer": 2, "discovered_attack": 2,
                "mate_threat": 2, "pin": 2, "hanging": 2, "forced_move": 2, "defense": 3, "attack": 3,
                "piece_on": 4, "rook_on_open_file": 4, "king_exposure": 4, "development": 5,
                "castling_rights": 5, "material": 5, "open_file": 6, "passed_pawn": 6,
                "isolated_pawn": 7, "doubled_pawn": 7, "phase": 8}
    entries = sorted(entries, key=lambda e: priority.get(e.type, 9))[:max_entries]
    return "\n".join(f"  {e.evidence_id} [{e.type}]: {e.description}" for e in entries)


def variation_block(game: GameDoc, lines: list[VariationLine]) -> str:
    out = []
    for line in lines:
        moves = " ".join(m.san for m in line.moves)
        out.append(
            f"{line.variation_id} (anchor ply {line.anchor_ply}, instead of {ply_label(game, line.anchor_ply)}): "
            f'"{line.label}" moves: {moves} | end eval {line.eval_end.display()} '
            f"vs game move eval {line.eval_mainline.display()} | purpose: {line.purpose}"
        )
    return "\n".join(out)


def challenge_block(game: GameDoc, challenges: list[Challenge]) -> str:
    out = []
    for ch in challenges:
        out.append(
            f"{ch.challenge_id} at ply {ch.ply_index} ({ply_label(game, ch.ply_index)}): type {ch.question_type}, "
            f"the answer is {ch.answer_san} - the question text must NOT name or hint the answer move or its "
            f"destination square; the reveal beat covers ply {ch.ply_index} and explains why it works"
        )
    return "\n".join(out)


def facts_block(facts: HistoricalFactsDoc | None) -> str:
    if facts is None or not facts.facts:
        return "(no verified historical facts available - make NO historical statements)"
    rows = [f"  {f.fact_id}: {f.statement}" for f in facts.facts]
    if facts.notes:
        rows.append(f"  NOTE: {facts.notes}")
    return "\n".join(rows)


# ------------------------------------------------------------------ narrative

def narrative_user_prompt(game: GameDoc, analysis: AnalysisDoc, moments: MomentsDoc,
                          facts: HistoricalFactsDoc | None, config: ProductionConfig) -> str:
    h = game.headers
    n = len(game.plies)
    key = ", ".join(f"ply {k} ({ply_label(game, k)})" for k in sorted(moments.key_moments))
    return f"""Plan the narrative for one chess video.

GAME: {h.get('White', '?')} vs {h.get('Black', '?')}, {h.get('Event', '?')}, {h.get('Date', '?')}.
Result {game.result} by {game.termination}. {n} half-moves (ply 0..{n - 1}).
Requested theme: {moments.theme}
{audience_style(config)}

VERIFIED HISTORICAL FACTS (the only permitted history):
{facts_block(facts)}

FULL MOVE LIST WITH ENGINE ANALYSIS:
{ply_table(game, analysis, 0, n - 1)}

KEY MOMENTS (by importance): {key}

TASK: produce the narrative plan.
- narrative_category: the game's central story pattern in 2-5 words, chosen to fit
  the evidence (examples: the sacrifice, the comeback, the collapse, the positional
  squeeze, the great escape, the opening trap, the missed opportunity, the battle
  for initiative, the endgame masterpiece - or your own honest description).
  Never manufacture drama the analysis does not support.
- theme: one sentence refining the requested theme to fit what actually happened.
- hook_idea: a cold open concept. hook_ply: the mainline ply whose BEFORE-position the hook shows \
(pick a dramatic key moment; do not spoil its answer in the hook idea).
- chapters: 3 to 6 chapters that partition plies 0..{n - 1} contiguously with no gaps or overlaps \
(start_ply of the first chapter is 0, end_ply of the last is {n - 1}). Give each a short evocative \
title, a summary, and 1-3 teaching points grounded in the analysis above.
- turning_points: 1-3 plies where the game's direction changed, with why.
- lessons: 3-5 practical takeaways a viewer can use in their own games. Each lesson has
  text, the underlying chess concept (one or two words, e.g. "development", "king safety"),
  and ply_index: the ply whose resulting position best illustrates the lesson (or null).
- closing_idea: how to end the film."""


# ------------------------------------------------------------------ framing

def framing_user_prompt(game: GameDoc, analysis: AnalysisDoc, narrative: NarrativeDoc,
                        facts: HistoricalFactsDoc | None, challenge_count: int,
                        config: ProductionConfig, word_budget: int) -> str:
    hook_ply = narrative.hook_ply
    hook_pos_evidence = f"The hook shows the position before ply {hook_ply} ({ply_label(game, hook_ply)})."
    return f"""Write the framing beats of the video: hook, intro, lessons, outro.

{audience_style(config)}
Narrative theme: {narrative.theme}
Hook idea: {narrative.hook_idea}  {hook_pos_evidence}
IMPORTANT: the hook must NOT reveal which move is played at ply {hook_ply} or name its destination square.
Closing idea: {narrative.closing_idea}
Lessons to deliver (use these, polished for speech, one clause per lesson, in order):
{chr(10).join(f'- {l.text}' + (f' (illustrated at ply {l.ply_index})' if l.ply_index is not None else '') for l in narrative.lessons)}
The video contains {challenge_count} viewer challenges; the outro should invite viewers to count how many they solved.

VERIFIED HISTORICAL FACTS (the only permitted history; cite fact_id in a "history" claim for each historical statement):
{facts_block(facts)}

OUTPUT: a list of beats, in order:
1. one "hook" beat (no plies; 2-4 clauses; may reference what is visible in the hook position in general terms)
2. one "intro" beat (no plies; introduce players/event from the facts, with history claims)
3. one "lessons" beat (no plies; 3-5 lessons, one clause each)
4. one "outro" beat (no plies; closing + challenge count invitation + "Every move has a story" sign-off)
Total across all four beats: at most {word_budget} words.
Claims: every historical statement needs {{"type": "history", "fact_id": ...}}. Keep chess statements general \
in the hook (no concrete move claims). beat_id: short unique strings. Leave cue fields null."""


# ------------------------------------------------------------------ chapters

def _pacing_class(score: float) -> str:
    if score >= 0.6:
        return "CRITICAL - spend 45-80 words, consider a highlight/arrow cue"
    if score >= 0.35:
        return "notable - 25-45 words"
    return "routine - one short sentence (12-22 words)"


def chapter_user_prompt(game: GameDoc, analysis: AnalysisDoc, evidence: EvidenceDoc,
                        chapter: Chapter, variations: list[VariationLine],
                        challenges: list[Challenge], narrative: NarrativeDoc,
                        config: ProductionConfig, word_budget: int,
                        importances: dict[int, float] | None = None) -> str:
    importances = importances or {}
    sections = []
    for i in range(chapter.start_ply, chapter.end_ply + 1):
        pacing = f"\nPACING: {_pacing_class(importances.get(i, 0.0))}" if importances else ""
        sections.append(
            f"--- ply {i}: {ply_label(game, i)}{pacing}\n{ply_table(game, analysis, i, i)}\nEVIDENCE:\n{evidence_block(evidence, i)}"
        )
    plies_detail = "\n".join(sections)
    var_text = variation_block(game, variations) or "(none in this chapter)"
    ch_text = challenge_block(game, challenges) or "(none in this chapter)"
    challenge_rule = ""
    if challenges:
        challenge_rule = """
For each challenge listed: produce a "challenge_question" beat (challenge_id set, NO plies, question in 2-3 clauses,
ending with an invitation to pause; never name the answer move or its destination square) immediately followed by a
"challenge_reveal" beat (challenge_id set, plies = [the answer ply], a clause with cue {"type":"play_move","params":{"ply":N}}
announcing the answer, then clauses explaining why it works and, briefly, why a tempting alternative fails if the
analysis shows one). The challenge replaces the ordinary move beat for that ply."""
    var_rule = ""
    if variations:
        var_rule = """
For each variation listed: after the move beat of the ply BEFORE the anchor ply (i.e. before the game move it replaces
is played), insert one "variation" beat: variation_id set, no plies, a claim {"type":"variation","variation_id":...}.
Step through the line's moves with cues {"type":"play_variation_move","params":{"move_index":k}} (0-based, one per move,
on the clause that discusses that move). State the line's outcome using its end evaluation, then a final clause
returning to the game ("Back to the game..."). Only name moves that are in the given line."""
    return f"""Write the narration beats for chapter "{chapter.title}" ({chapter.chapter_id}), plies {chapter.start_ply}-{chapter.end_ply}.

{audience_style(config)}
Narrative theme: {narrative.theme}
Chapter summary: {chapter.summary}
Teaching points: {chapter.teaching_points}
Word budget for this chapter: about {word_budget} words total (hard max {int(word_budget * 1.2)}).

MOVES AND EVIDENCE (the complete truth you may draw on):
{plies_detail}

VARIATIONS AVAILABLE:
{var_text}

CHALLENGES IN THIS CHAPTER:
{ch_text}

OUTPUT RULES:
- One "move" beat per half-move, in order, covering EVERY ply {chapter.start_ply}-{chapter.end_ply} exactly once
  (except plies owned by a challenge_reveal). A move beat may cover TWO consecutive plies when the reply is routine
  (plies=[i, i+1]) - then give each ply its own play_move cue on the clause where it is discussed.
- Each move beat: plies set; the clause where the move happens carries cue {{"type":"play_move","params":{{"ply":N}}}}.
  Spend words according to importance: routine moves one short sentence, critical moments several.
- Claims: every concrete chess fact you state (check, capture, pin, threat, material, open file, development,
  king danger, mate threat, where a piece stands...) must have a claim with the matching evidence_id from that
  ply's EVIDENCE list. An engine-preference statement uses {{"type":"best_move"}}; who stands better uses
  {{"type":"eval","params":{{"leader":"white"|"black"|"equal"}}}}. Don't state facts you cannot claim.
- Optional highlight/arrow cues: {{"type":"highlight","params":{{"squares":"d1 d7","color":"red"}}}} or
  {{"type":"arrow","params":{{"from_square":"d1","to_square":"d7","color":"green"}}}} where they genuinely help teaching (max ~1 per beat).
- WORD DISCIPLINE (strict): a routine move beat is 12-25 words; an important move 35-60; only the single
  most critical moment of the chapter may reach 90. Challenges: question 25-40 words, reveal 50-90.
  Variations: 50-90 words. Exceeding the chapter budget is a verification failure - count as you write.
{challenge_rule}{var_rule}
- beat_id: short unique strings (renumbered later). speaker: "narrator"."""


# ------------------------------------------------------------------ phase 3

def dialogue_user_prompt(game: GameDoc, analysis: AnalysisDoc, discussion,
                         config: ProductionConfig) -> str:
    ply = discussion.ply_index
    return f"""Turn a verified analytical discussion between two commentators into natural
spoken dialogue for the video. The position on screen is BEFORE {ply_label(game, ply)}
(ply {ply}).

{audience_style(config)}

THE VERIFIED DISCUSSION (the only material you may use):
{discussion.model_dump_json(indent=1)}

OUTPUT: 3-6 beats of kind "discussion", alternating speakers, each beat:
- speaker: "alex" or "sam" (match whose point it voices)
- discussion_id: "{discussion.discussion_id}", anchor_ply: {ply}, plies: [] (empty)
- 1-2 clauses of natural speech, 12-40 words per beat. Alex is energetic and
  tactical; Sam is calm and positional. Real colleagues, not a script-reading
  pair: they may agree, build on each other, or push back - exactly as the
  discussion's resolution records. If the resolution lists unresolved points,
  the dialogue acknowledges the disagreement honestly (e.g. "we'll agree to
  disagree") rather than faking a winner.
- Only name moves that appear in the discussion (candidates, proposed lines)
  or the actual move {game.plies[ply].san}. Do not reveal that {game.plies[ply].san}
  is what will actually be played.
- End on a natural hand-back to the game.
Claims: none required - every statement must still stay within the discussion's
verified content. beat_id: short unique strings. No cues."""


def detective_user_prompt(game: GameDoc, investigation, config: ProductionConfig) -> str:
    return f"""Narrate a Chess Detective segment: a retrospective investigation the viewer
watches as the board rewinds to earlier positions.

{audience_style(config)}

THE VERIFIED INVESTIGATION (the only material you may use):
{investigation.model_dump_json(indent=1)}

OUTPUT: 3-5 beats of kind "detective", speaker "narrator", each:
- investigation_id: "{investigation.investigation_id}",
  anchor_ply: the ply_index of the position that beat discusses (from
  positions_examined / contributing_decisions), plies: [] (empty)
- 1-3 clauses, 15-45 words per beat. Structure: (1) pose the question from the
  objective, (2) walk the earlier evidence in chronological order, (3) verdict:
  immediate cause vs contributing factors, honestly reflecting the
  investigation's confidence and limitations. Speculative points must sound
  speculative ("may have", "perhaps"). Never claim to know what the player thought.
- Only name moves that appear in the investigation or the mainline moves at the
  plies being discussed.
beat_id: short unique strings. No cues (the Director stages the rewind visuals)."""


# ------------------------------------------------------------------ rewrite

def rewrite_user_prompt(game: GameDoc, analysis: AnalysisDoc, evidence: EvidenceDoc,
                        beat_json: str, errors: list[str], config: ProductionConfig) -> str:
    return f"""One narration beat failed verification. Rewrite ONLY this beat, keeping its beat_id, kind,
plies, variation_id, challenge_id and cues structurally intact, fixing the listed problems.

{audience_style(config)}

THE BEAT:
{beat_json}

VERIFICATION FAILURES TO FIX:
{chr(10).join('- ' + e for e in errors)}

Remember: every factual chess statement needs a matching claim; remove or hedge anything you cannot claim.
Return the corrected beat only."""
