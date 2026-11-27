"""Milestone 2: script generation with the fake provider + adversarial verifier tests."""
import shutil

import pytest

from btm.chessio import ingest
from btm.config import ClassificationThresholds, EngineConfig, LLMConfig, ProductionConfig
from btm.editorial import generate_commentary, generate_narrative
from btm.editorial.verify import verify_commentary
from btm.engine import analyze_game
from btm.features import extract_evidence
from btm.models.content_docs import Beat, Claim, Clause, Cue, HistoricalFact, HistoricalFactsDoc
from btm.moments import score_moments
from btm.providers.llm import get_llm_provider
from btm.variations import select_variations

pytestmark = pytest.mark.skipif(shutil.which("stockfish") is None, reason="stockfish not installed")

FAST = EngineConfig(depth=10, recheck_depth=12, multipv=3)


@pytest.fixture(scope="module")
def world():
    pgn = '[White "Hero"]\n[Black "Villain"]\n[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0'
    game = ingest(pgn, source_name="scholars.pgn")
    config = ProductionConfig(engine=FAST, llm=LLMConfig(provider="fake"), challenge_count=1,
                              variation_count=1, word_budget=400)
    analysis = analyze_game(game, FAST, ClassificationThresholds())
    evidence = extract_evidence(game)
    moments = score_moments(game, analysis, evidence, config)
    variations = select_variations(game, analysis, moments, FAST)
    facts = HistoricalFactsDoc(game_id=game.game_id, facts=[
        HistoricalFact(fact_id="hist_demo", statement="This demonstration game was composed for testing.",
                       source="test fixture")])
    return dict(game=game, config=config, analysis=analysis, evidence=evidence,
                moments=moments, variations=variations, facts=facts)


@pytest.fixture(scope="module")
def script(world):
    llm = get_llm_provider(world["config"].llm)
    narrative = generate_narrative(world["game"], world["analysis"], world["moments"],
                                   world["facts"], world["config"], llm)
    commentary, report = generate_commentary(
        world["game"], world["analysis"], world["evidence"], world["moments"],
        world["variations"], narrative, world["facts"], world["config"], llm)
    return narrative, commentary, report


def test_fake_script_passes_verification(script):
    narrative, commentary, report = script
    assert report.ok
    assert 3 <= len(narrative.lessons) <= 5


def test_full_coverage(script, world):
    _, commentary, _ = script
    covered = sorted(p for b in commentary.beats if b.kind in ("move", "challenge_reveal") for p in b.plies)
    assert covered == list(range(len(world["game"].plies)))


def test_beats_ordered_and_ids_unique(script):
    _, commentary, _ = script
    ids = [b.beat_id for b in commentary.beats]
    assert len(ids) == len(set(ids))
    assert commentary.beats[0].kind == "hook"
    assert commentary.beats[-1].kind == "outro"


def _reverify(world, commentary):
    return verify_commentary(commentary, world["game"], world["analysis"], world["evidence"],
                             world["moments"], world["variations"], world["facts"], world["config"])


def _fails(report, check_id):
    return [c for c in report.failures if c.check_id == check_id]


def test_injected_missing_coverage(script, world):
    _, commentary, _ = script
    doc = commentary.model_copy(deep=True)
    doc.beats = [b for b in doc.beats if not (b.kind == "move" and 0 in b.plies)]
    report = _reverify(world, doc)
    assert _fails(report, "coverage")


def test_injected_bogus_evidence(script, world):
    _, commentary, _ = script
    doc = commentary.model_copy(deep=True)
    move_beat = next(b for b in doc.beats if b.kind == "move")
    move_beat.claims.append(Claim(type="pin", evidence_id="ev_p0_pin_zz"))
    report = _reverify(world, doc)
    assert _fails(report, "claims")


def test_injected_flipped_eval(script, world):
    # After 3...Nf6?? white is mating; claiming black leads must fail.
    _, commentary, _ = script
    doc = commentary.model_copy(deep=True)
    beat = next(b for b in doc.beats if b.kind in ("move", "challenge_reveal") and 5 in b.plies)
    beat.claims.append(Claim(type="eval", params={"leader": "black"}))
    report = _reverify(world, doc)
    assert _fails(report, "claims")


def test_injected_hallucinated_move(script, world):
    _, commentary, _ = script
    doc = commentary.model_copy(deep=True)
    beat = next(b for b in doc.beats if b.kind == "move")
    beat.clauses.append(Clause(text="And next comes Rxh8 winning the rook."))
    report = _reverify(world, doc)
    assert _fails(report, "moves_spoken")


def test_injected_false_keyword(script, world):
    _, commentary, _ = script
    doc = commentary.model_copy(deep=True)
    beat = next(b for b in doc.beats if b.kind == "move" and not world["game"].plies[b.plies[0]].is_capture
                and len(b.plies) == 1)
    beat.clauses.append(Clause(text="White takes a pawn here."))
    beat.claims = [c for c in beat.claims if c.type not in ("capture", "attack", "hanging")]
    report = _reverify(world, doc)
    assert _fails(report, "keywords")


def test_injected_invented_year(script, world):
    _, commentary, _ = script
    doc = commentary.model_copy(deep=True)
    beat = next(b for b in doc.beats if b.kind == "move")
    beat.clauses.append(Clause(text="This echoes a famous game from 1851."))
    report = _reverify(world, doc)
    assert _fails(report, "history")


def test_injected_answer_leak(script, world):
    _, commentary, _ = script
    if not world["moments"].challenges:
        pytest.skip("no challenge selected in this game")
    ch = world["moments"].challenges[0]
    doc = commentary.model_copy(deep=True)
    q = next(b for b in doc.beats if b.kind == "challenge_question" and b.challenge_id == ch.challenge_id)
    q.clauses.append(Clause(text=f"Hint: think about {ch.answer_san}."))
    report = _reverify(world, doc)
    assert _fails(report, "challenges")


def test_injected_wrong_cue(script, world):
    _, commentary, _ = script
    doc = commentary.model_copy(deep=True)
    beat = next(b for b in doc.beats if b.kind == "move")
    other_ply = (beat.plies[0] + 5) % len(world["game"].plies)
    beat.clauses.append(Clause(text="", cue=Cue(type="play_move", params={"ply": other_ply})))
    report = _reverify(world, doc)
    assert _fails(report, "cues")


def test_injected_unknown_variation(script, world):
    _, commentary, _ = script
    doc = commentary.model_copy(deep=True)
    beat = next(b for b in doc.beats if b.kind == "move")
    beat.claims.append(Claim(type="variation", variation_id="var_nonexistent"))
    report = _reverify(world, doc)
    assert _fails(report, "claims")


def test_answer_leak_detector():
    from btm.editorial.verify import _answer_leak

    assert _answer_leak("The answer is Qb3!", "Qb3")
    assert _answer_leak("Move your queen to b3 now.", "Qb3")
    assert _answer_leak("queen takes b7 wins", "Qxb7")
    assert _answer_leak("you should castle long here", "O-O-O")
    assert not _answer_leak("Where can the queen go to create two threats?", "Qb3")
    assert not _answer_leak("How does White pile on the pinned knight?", "Rd1")
    assert not _answer_leak("Find the strongest square for the bishop.", "Qb3")
