"""Phase 3: agent tools/runtime, collaboration, detective, explorer,
Parallel Universes state independence, dual voice, config gating."""
import shutil

import chess
import pytest

from btm.chessio import ingest
from btm.config import (AgentBudget, ClassificationThresholds, EngineConfig, LLMConfig,
                        ProductionConfig, TTSConfig)
from btm.engine import analyze_game
from btm.features import extract_evidence
from btm.moments import score_moments
from btm.providers.llm import get_llm_provider
from btm.variations import select_variations

pytestmark = pytest.mark.skipif(shutil.which("stockfish") is None, reason="stockfish not installed")

FAST = EngineConfig(depth=10, recheck_depth=12, multipv=3)


@pytest.fixture(scope="module")
def world():
    pgn = ('[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
           '1. e4 e5 2. Nf3 Nc6 3. Bc4 Nf6 4. Ng5 d5 5. exd5 Nxd5 '
           '6. Nxf7 Kxf7 7. Qf3+ Ke6 8. Nc3 Nb4 *')
    game = ingest(pgn, source_name="fried.pgn")
    config = ProductionConfig(engine=FAST, llm=LLMConfig(provider="fake"),
                              tts=TTSConfig(provider="fake"),
                              challenge_count=1, variation_count=2, word_budget=600)
    config.phase3.parallel_universes = True
    config.phase3.dual_commentators = True
    config.phase3.chess_detective = True
    config.phase3.variation_explorer = True
    config.phase3.agent_budget = AgentBudget(max_rounds=6, max_tool_calls=30,
                                             max_engine_searches=12, engine_depth=8)
    analysis = analyze_game(game, FAST, ClassificationThresholds())
    evidence = extract_evidence(game)
    moments = score_moments(game, analysis, evidence, config)
    variations = select_variations(game, analysis, moments, FAST)
    return dict(game=game, config=config, analysis=analysis, evidence=evidence,
                moments=moments, variations=variations)


@pytest.fixture(scope="module")
def registry(world):
    from btm.agents.tools import ToolRegistry

    reg = ToolRegistry(world["game"], world["analysis"], world["evidence"],
                       world["variations"], FAST, world["config"].phase3.agent_budget)
    yield reg
    reg.close()


# ---------------------------------------------------------------- tools

def test_tool_validation_and_trace(registry):
    r = registry.call("get_position", {"ply_index": 0})
    assert r["san"] == "e4" and r["fen_before"].startswith("rnbqkbnr")
    bad = registry.call("get_position", {"ply_index": 999})
    assert "error" in bad
    unknown = registry.call("no_such_tool", {})
    assert "error" in unknown
    assert registry.trace[-1]["tool"] == "no_such_tool" and not registry.trace[-1]["ok"]


def test_tool_square_control_is_geometric(registry, world):
    r = registry.call("get_square_control", {"fen": world["game"].plies[5].fen_after,
                                             "square": "f7"})
    assert "note" in r and "geometric" in r["note"]


def test_validate_variation_tool(registry, world):
    fen = world["game"].plies[9].fen_before  # before 5...Nxd5
    good = registry.call("validate_variation", {"fen": fen, "uci_moves": ["f6d5"]})
    bad = registry.call("validate_variation", {"fen": fen, "uci_moves": ["e8e1"]})
    assert good["legal"] is True and good["san_line"]
    assert bad["legal"] is False


def test_engine_budget_enforced(world):
    from btm.agents.tools import ToolRegistry

    tight = AgentBudget(max_tool_calls=50, max_engine_searches=1, engine_depth=6)
    reg = ToolRegistry(world["game"], world["analysis"], world["evidence"],
                       world["variations"], FAST, tight)
    try:
        fen = world["game"].plies[0].fen_after
        first = reg.call("analyze_position", {"fen": fen})
        second = reg.call("analyze_position", {"fen": world["game"].plies[2].fen_after})
        assert "error" not in first
        assert "error" in second and "budget" in second["error"]
    finally:
        reg.close()


def test_tool_call_budget_enforced(world):
    from btm.agents.tools import ToolRegistry

    tight = AgentBudget(max_tool_calls=2, max_engine_searches=0)
    reg = ToolRegistry(world["game"], world["analysis"], world["evidence"],
                       world["variations"], FAST, tight)
    reg.call("get_position", {"ply_index": 0})
    reg.call("get_position", {"ply_index": 1})
    out = reg.call("get_position", {"ply_index": 2})
    assert "error" in out and "budget" in out["error"]


# ---------------------------------------------------------------- runtime

def test_runtime_rejects_garbage_then_recovers(world, registry):
    from btm.agents.runtime import run_agent
    from btm.models.agent_docs import CommentatorFinding

    class Flaky:
        usage = get_llm_provider(world["config"].llm).usage

        def __init__(self):
            self.inner = get_llm_provider(world["config"].llm)
            self.usage = self.inner.usage
            self.first = True

        def converse(self, task, system, messages, context=None):
            if self.first:
                self.first = False
                return "I think I'll just chat instead of following the protocol!"
            return self.inner.converse(task, system, messages, context=context)

        def generate(self, *a, **k):
            return self.inner.generate(*a, **k)

    finding, trace = run_agent("alex", Flaky(), registry,
                               world["config"].phase3.agent_budget,
                               "persona", "objective", CommentatorFinding,
                               context={"ply_index": 10, "speaker": "alex"})
    assert finding.speaker == "alex"
    assert any("error" in e for e in trace.events)  # the garbage round was recorded
    assert trace.terminated == "final"


def test_runtime_round_exhaustion(world, registry):
    from btm.agents.runtime import AgentRunError, run_agent
    from btm.models.agent_docs import CommentatorFinding

    class NeverFinal:
        def __init__(self):
            self.usage = get_llm_provider(world["config"].llm).usage

        def converse(self, task, system, messages, context=None):
            return '{"action": "tool", "tool": "get_position", "args": {"ply_index": 0}}'

    with pytest.raises(AgentRunError, match="rounds_exhausted"):
        run_agent("alex", NeverFinal(), registry, AgentBudget(max_rounds=2, max_tool_calls=99),
                  "p", "o", CommentatorFinding, context={"ply_index": 0})


# ---------------------------------------------------------------- orchestration

@pytest.fixture(scope="module")
def agent_outputs(world, registry):
    from btm.agents.orchestrate import run_collaboration, run_detective, run_explorer

    llm = get_llm_provider(world["config"].llm)
    variations2, explorer_doc, _ = run_explorer(world["game"], world["analysis"],
                                                world["moments"], world["variations"],
                                                world["config"], llm, registry)
    collab, _ = run_collaboration(world["game"], world["analysis"], world["moments"],
                                  world["config"], llm, registry)
    invs, _ = run_detective(world["game"], world["analysis"], world["moments"],
                            world["config"], llm, registry)
    return variations2, collab, invs


def test_collaboration_structure(agent_outputs, world):
    _, collab, _ = agent_outputs
    assert collab.discussions, "no discussions produced"
    for d in collab.discussions:
        assert d.finding_alex.speaker == "alex" and d.finding_sam.speaker == "sam"
        for f in (d.finding_alex, d.finding_sam):
            assert all(l.validated for l in f.proposed_lines)
            assert all(o.source for o in f.observations)
        # transparent disagreement handling
        assert isinstance(d.resolution.unresolved, list)


def test_detective_sanitized(agent_outputs, world):
    _, _, invs = agent_outputs
    assert invs.investigations
    inv = invs.investigations[0]
    n = len(world["game"].plies)
    assert all(0 <= p < n for p in inv.positions_examined)
    assert inv.critical_ply in inv.positions_examined
    assert all(l.validated for l in inv.alternatives)
    assert inv.limitations  # honesty required


def test_explorer_validates_proposals(agent_outputs, world):
    variations2, _, _ = agent_outputs
    for line in variations2.lines:
        board = chess.Board(line.parent_fen)
        for mv in line.moves:
            move = chess.Move.from_uci(mv.uci)
            assert move in board.legal_moves
            board.push(move)


def test_explorer_rejects_illegal(world, registry):
    from btm.agents.orchestrate import run_explorer

    class BadExplorer:
        def __init__(self):
            self.usage = get_llm_provider(world["config"].llm).usage

        def converse(self, task, system, messages, context=None):
            import json

            return json.dumps({"action": "final", "result": {
                "schema_version": "btm-0.1", "kind": "explorer", "game_id": "g",
                "proposals": [{"anchor_ply": 5, "uci_moves": ["a7a1"],
                               "purpose": "teaching", "split_screen": True,
                               "comparison_note": "", "rationale": ""}]}})

        def generate(self, *a, **k):
            raise AssertionError

    v2, doc, _ = run_explorer(world["game"], world["analysis"], world["moments"],
                              world["variations"], world["config"], BadExplorer(), registry)
    # Illegal proposal rejected -> automatic selection kept
    assert v2 is world["variations"]


# ---------------------------------------------------------------- split screen

def test_split_board_independence(world):
    """Moves on the Parallel Universes copies never touch the real game board."""
    from pathlib import Path
    from btm.media.render import Renderer
    from btm.models.media_docs import StoryboardDoc, TimelineDoc

    tl = TimelineDoc(game_id="g", fps=30, total_frames=10, total_samples=16000,
                     clips=[], events=[], captions=[], chapters=[], scenes=[])
    sb = StoryboardDoc(game_id="g", scenes=[])
    r = Renderer(tl, sb, world["game"], world["config"], Path("cache/assets"))
    start_fen = r.board.fen()
    r.split = {"left": chess.Board(start_fen), "right": chess.Board(start_fen),
               "left_label": "GAME", "right_label": "ALT", "left_anims": [],
               "right_anims": [], "left_trail": None, "right_trail": None, "focus": "both"}
    r._split_move("left", "e2e4", 0)
    r._split_move("right", "d2d4", 0)
    assert r.board.fen() == start_fen                      # real game untouched
    assert r.split["left"].piece_at(chess.E4) is not None  # independent states
    assert r.split["right"].piece_at(chess.D4) is not None
    assert r.split["left"].fen() != r.split["right"].fen()
    left = r._split_view("left", 20)
    right = r._split_view("right", 20)
    assert left["piece_map"] != right["piece_map"]


def test_parallel_validator_rejects_wrong_left_move(world):
    from btm.models.media_docs import Scene, SceneEvent
    from btm.storyboard.plan import StoryboardError, _validate_parallel

    fen = world["game"].plies[4].fen_before
    scene = Scene(scene_id="s", type="parallel", entry_fen=fen, exit_fen=fen,
                  beat_ids=[], events=[
                      SceneEvent(event_id="e1", type="split_start"),
                      SceneEvent(event_id="e2", type="play_move", lane="game",
                                 params={"uci": "h2h3", "san": "h3", "ply": 4}),
                      SceneEvent(event_id="e3", type="split_end"),
                  ])
    with pytest.raises(StoryboardError, match="not the actual game move"):
        _validate_parallel(scene, world["game"])


# ---------------------------------------------------------------- config & voice

def test_phase3_defaults_off():
    cfg = ProductionConfig()
    assert not cfg.phase3.parallel_universes and not cfg.phase3.any_agents


def test_voice_mapping():
    tts = TTSConfig()
    assert tts.voice_for("narrator") == tts.voice
    assert tts.voice_for("alex") != tts.voice_for("sam")
    assert tts.voice_for("unknown") == tts.voice
