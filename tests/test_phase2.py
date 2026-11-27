"""Phase 2: tactical patterns, challenge metadata, director decisions,
evaluation timeline, visibility modes, lessons, uniqueness verification."""
import shutil

import chess
import pytest

from btm.chessio import ingest
from btm.config import ClassificationThresholds, EngineConfig, LLMConfig, ProductionConfig
from btm.features import extract_evidence
from btm.models.content_docs import Beat, Claim, Clause, NarrativePayload
from btm.moments import score_moments
from btm.storyboard import plan_storyboard

FAST = EngineConfig(depth=10, recheck_depth=12, multipv=3)

pytestmark = pytest.mark.skipif(shutil.which("stockfish") is None, reason="stockfish not installed")


def _evidence_for(pgn: str):
    game = ingest(pgn, source_name="t.pgn")
    return game, extract_evidence(game)


def _types(doc, ply):
    return {e.type for e in doc.for_ply(ply)}


# ---------------------------------------------------------------- tactics

def test_fork_detected():
    game, ev = _evidence_for(
        '[SetUp "1"]\n[FEN "r3k3/8/4N3/8/8/8/8/4K3 w - - 0 1"]\n[Result "*"]\n\n1. Nc7+ *')
    forks = [e for e in ev.for_ply(0) if e.type == "fork"]
    assert forks, "knight fork king+rook not detected"
    assert "a8" in forks[0].params["targets"]
    assert forks[0].params["geometric"] is True


def test_skewer_detected():
    game, ev = _evidence_for(
        '[SetUp "1"]\n[FEN "r7/8/8/8/k7/8/8/5RK1 w - - 0 1"]\n[Result "*"]\n\n1. Ra1+ *')
    skewers = [e for e in ev.for_ply(0) if e.type == "skewer"]
    assert skewers, "rook skewer king->rook not detected"
    assert skewers[0].params["front_square"] == "a4"
    assert skewers[0].params["behind_square"] == "a8"


def test_discovered_attack_detected():
    game, ev = _evidence_for(
        '[SetUp "1"]\n[FEN "3qk3/8/8/8/8/8/3N4/3R2K1 w - - 0 1"]\n[Result "*"]\n\n1. Nf3 *')
    disc = [e for e in ev.for_ply(0) if e.type == "discovered_attack"]
    assert disc, "discovered rook attack on the queen not detected"
    assert disc[0].params["attacker_square"] == "d1"
    assert disc[0].params["target_square"] == "d8"


def test_defense_detected():
    game, ev = _evidence_for(
        '[SetUp "1"]\n[FEN "4k3/8/8/8/2r5/2B5/8/4K1N1 w - - 0 1"]\n[Result "*"]\n\n1. Ne2 *')
    defs = [e for e in ev.for_ply(0) if e.type == "defense"]
    assert any(d.params["defended_square"] == "c3" for d in defs), \
        "knight defending the attacked bishop not detected"


def test_no_false_fork_on_opening_move():
    game, ev = _evidence_for('[Result "*"]\n\n1. e4 e5 2. Nf3 *')
    assert "fork" not in _types(ev, 0)
    assert "skewer" not in _types(ev, 0)


# ---------------------------------------------------------------- world fixture

@pytest.fixture(scope="module")
def world():
    from btm.engine import analyze_game
    from btm.variations import select_variations

    # Fried Liver-style miniature: tactics beyond ply 8 so challenges qualify.
    pgn = ('[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
           '1. e4 e5 2. Nf3 Nc6 3. Bc4 Nf6 4. Ng5 d5 5. exd5 Nxd5 '
           '6. Nxf7 Kxf7 7. Qf3+ Ke6 8. Nc3 Nb4 *')
    game = ingest(pgn, source_name="fried.pgn")
    config = ProductionConfig(engine=FAST, llm=LLMConfig(provider="fake"),
                              challenge_count=2, variation_count=1,
                              challenge_hold_seconds=7.5)
    analysis = analyze_game(game, FAST, ClassificationThresholds())
    evidence = extract_evidence(game)
    moments = score_moments(game, analysis, evidence, config)
    variations = select_variations(game, analysis, moments, FAST)
    return dict(game=game, config=config, analysis=analysis, evidence=evidence,
                moments=moments, variations=variations)


def test_importance_configurable(world):
    cfg2 = world["config"].model_copy(deep=True)
    cfg2.importance.weight_swing = 0.0
    cfg2.importance.weight_forcing = 0.0
    m2 = score_moments(world["game"], world["analysis"], world["evidence"], cfg2)
    base = {i.ply_index: i.score for i in world["moments"].importances}
    changed = {i.ply_index: i.score for i in m2.importances}
    assert base != changed
    for imp in m2.importances:
        for s in imp.signals:
            if s.name in ("swing", "forcing"):
                assert s.weight == 0.0


def test_challenge_metadata(world):
    challenges = world["moments"].challenges
    assert challenges, "no challenges selected in a tactical miniature"
    for ch in challenges:
        assert ch.answer_uci in ch.acceptable_uci
        assert len(ch.acceptable_uci) == len(ch.acceptable_san) >= 1
        assert ch.difficulty in ("easy", "medium", "hard")
        assert ch.hold_seconds == 7.5  # from config


@pytest.fixture(scope="module")
def script_and_board(world):
    from btm.editorial import generate_commentary, generate_narrative
    from btm.providers.llm import get_llm_provider

    llm = get_llm_provider(world["config"].llm)
    narrative = generate_narrative(world["game"], world["analysis"], world["moments"],
                                   None, world["config"], llm)
    commentary, report = generate_commentary(
        world["game"], world["analysis"], world["evidence"], world["moments"],
        world["variations"], narrative, None, world["config"], llm)
    assert report.ok
    return narrative, commentary


def _plan(world, narrative, commentary, visibility):
    cfg = world["config"].model_copy(deep=True)
    cfg.evaluation_visibility = visibility
    return plan_storyboard(world["game"], commentary, narrative, world["moments"],
                           world["variations"], cfg,
                           analysis=world["analysis"], evidence=world["evidence"])


def _events(storyboard, type_):
    return [(s, e) for s in storyboard.scenes for e in s.events if e.type == type_]


def test_visibility_selective(world, script_and_board):
    narrative, commentary = script_and_board
    sb = _plan(world, narrative, commentary, "selective")
    assert not _events(sb, "eval_bar"), "selective mode must not show a persistent bar"
    reveals = _events(sb, "reveal_eval")
    challenge_scenes = [s for s in sb.scenes if s.type == "challenge"]
    if challenge_scenes:
        assert any(s.type == "challenge" for s, _ in reveals), \
            "selective mode must reveal the eval after a challenge"
    for s in challenge_scenes:
        assert any(e.type == "graph" and e.params.get("mode") == "off" for e in s.events), \
            "graph must be hidden during a challenge question"


def test_visibility_always(world, script_and_board):
    narrative, commentary = script_and_board
    sb = _plan(world, narrative, commentary, "always")
    assert _events(sb, "eval_bar"), "always mode must emit eval_bar events"


def test_visibility_hidden(world, script_and_board):
    narrative, commentary = script_and_board
    sb = _plan(world, narrative, commentary, "hidden")
    assert not _events(sb, "eval_bar")
    assert not _events(sb, "reveal_eval")
    # The closing summary still shows the complete, now spoiler-free timeline.
    graphs = _events(sb, "graph")
    assert all(s.type in ("lessons", "outro") or e.params.get("mode") == "off"
               for s, e in graphs)


def test_variation_labels(world, script_and_board):
    narrative, commentary = script_and_board
    sb = _plan(world, narrative, commentary, "selective")
    for scene in sb.scenes:
        if scene.type != "variation":
            continue
        labels = [e for e in scene.events if e.type == "label"]
        assert labels and labels[0].params.get("style") in ("betterwas", "tempting", "whatif")


def test_graph_progressive_in_moves_scenes(world, script_and_board):
    narrative, commentary = script_and_board
    sb = _plan(world, narrative, commentary, "selective")
    moves_scenes = [s for s in sb.scenes if s.type == "moves"]
    assert moves_scenes
    for s in moves_scenes:
        assert any(e.type == "graph" and e.params.get("mode") == "progressive" for e in s.events)


# ---------------------------------------------------------------- lessons

def test_lessons_accept_plain_strings():
    payload = {"theme": "t", "hook_idea": "h", "hook_ply": 0, "chapters": [],
               "turning_points": [], "closing_idea": "c",
               "lessons": ["Develop.", {"text": "Castle early.", "ply_index": 3, "concept": "king safety"}]}
    p = NarrativePayload.model_validate(payload)
    assert p.lessons[0].text == "Develop." and p.lessons[0].ply_index is None
    assert p.lessons[1].ply_index == 3


# ---------------------------------------------------------------- verifier

def test_unverified_only_move_fails(world, script_and_board):
    from btm.editorial.verify import verify_commentary

    narrative, commentary = script_and_board
    doc = commentary.model_copy(deep=True)
    beat = next(b for b in doc.beats if b.kind == "move"
                and not world["analysis"].plies[b.plies[0]].forced
                and "only_move" not in world["analysis"].plies[b.plies[0]].tags)
    beat.clauses.append(Clause(text="This was the only move."))
    report = verify_commentary(doc, world["game"], world["analysis"], world["evidence"],
                               world["moments"], world["variations"], None, world["config"])
    assert any(c.check_id == "keywords" and "only" in c.message for c in report.failures)


def test_fork_word_needs_claim(world, script_and_board):
    from btm.editorial.verify import verify_commentary

    narrative, commentary = script_and_board
    doc = commentary.model_copy(deep=True)
    beat = next(b for b in doc.beats if b.kind == "move")
    beat.clauses.append(Clause(text="A nasty fork wins material."))
    beat.claims = [c for c in beat.claims if c.type != "fork"]
    report = verify_commentary(doc, world["game"], world["analysis"], world["evidence"],
                               world["moments"], world["variations"], None, world["config"])
    assert any(c.check_id == "keywords" and "fork" in c.message for c in report.failures)


# ---------------------------------------------------------------- graph drawing

def test_graph_composition_smoke(world, script_and_board, tmp_path):
    from btm.media.board import FrameComposer, ensure_piece_images

    pieces = ensure_piece_images(tmp_path / "assets")
    comp = FrameComposer(1920, 1080, pieces, "A", "B", "test")
    board = chess.Board()
    base = dict(piece_map={sq: pc.symbol() for sq, pc in board.piece_map().items()},
                moving=[], overlays=[], trail=None, history=["e4"], material=0,
                captured={}, caption="test", label=("GAME", (120, 170, 230)),
                hidden_from=None, card=None, countdown=None, eval_text="+1.0",
                variation_border=False)
    points = [50.0, 55.0, 40.0, 80.0, 78.0]
    img1 = comp.compose(**base, graph={"points": points, "upto": 2, "key": set(), "full": False},
                        eval_bar_wp=65.0, fade=0.5)
    img2 = comp.compose(**base, graph={"points": points, "upto": 4, "key": {2}, "full": True})
    assert img1.size == img2.size == (1920, 1080)
