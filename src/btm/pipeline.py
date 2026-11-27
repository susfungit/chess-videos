"""Stage orchestration: run stages in order, write artifacts, record receipts."""
from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from btm import SCHEMA_VERSION
from btm.artifacts import read_artifact, write_artifact
from btm.chessio import ingest
from btm.config import ProductionConfig
from btm.engine import analyze_game
from btm.features import extract_evidence
from btm.models import AnalysisDoc, EvidenceDoc, GameDoc, MomentsDoc, VariationsDoc
from btm.models.content_docs import CheckReport, CommentaryDoc, HistoricalFactsDoc, NarrativeDoc
from btm.moments import score_moments
from btm.variations import select_variations

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = PROJECT_ROOT / "cache"


def log(msg: str) -> None:
    print(f"[btm] {msg}", file=sys.stderr, flush=True)


class Run:
    """A production run directory with a manifest of stage receipts and a
    writer lock (two concurrent producers corrupt each other's outputs)."""

    def __init__(self, run_dir: Path, config: ProductionConfig):
        self.dir = Path(run_dir)
        self.config = config
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock_path = self.dir / ".writer.lock"
        self._acquire_lock()
        self.manifest_path = self.dir / "manifest.json"
        self.manifest: dict = {"schema_version": SCHEMA_VERSION, "stages": {}, "costs_usd": {}}
        if self.manifest_path.exists():
            self.manifest = json.loads(self.manifest_path.read_text())

    def _acquire_lock(self) -> None:
        import os

        if self._lock_path.exists():
            stale = False
            try:
                other = int(self._lock_path.read_text().strip())
            except ValueError:
                stale = True
            else:
                try:
                    os.kill(other, 0)
                except ProcessLookupError:
                    stale = True
                except PermissionError:
                    pass  # pid exists under another user: still in use
            if not stale:
                raise RuntimeError(
                    f"production {self.dir} is in use by pid {other}; "
                    "wait for it or use a different --run-dir"
                )
        self._lock_path.write_text(str(os.getpid()))

    def release(self) -> None:
        self._lock_path.unlink(missing_ok=True)

    def path(self, *parts: str) -> Path:
        p = self.dir.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def receipt(self, stage: str, inputs_digest: str, **extra) -> None:
        self.manifest["stages"][stage] = {
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "inputs_digest": inputs_digest,
            **extra,
        }
        self.manifest_path.write_text(json.dumps(self.manifest, indent=2))

    def is_fresh(self, stage: str, inputs_digest: str) -> bool:
        rec = self.manifest["stages"].get(stage)
        return bool(rec and rec.get("inputs_digest") == inputs_digest)

    def add_cost(self, stage: str, usd: float) -> None:
        self.manifest["costs_usd"][stage] = round(self.manifest["costs_usd"].get(stage, 0.0) + usd, 6)
        total = sum(self.manifest["costs_usd"].values())
        if total > self.config.max_usd:
            raise RuntimeError(
                f"spend cap exceeded: ${total:.2f} > ${self.config.max_usd:.2f} (--max-usd)"
            )
        self.manifest_path.write_text(json.dumps(self.manifest, indent=2))


def _digest(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode())
        h.update(b"\x00")
    return h.hexdigest()[:16]


def run_chess_stages(
    pgn_text: str,
    source_name: str,
    config: ProductionConfig,
    run_dir: Path,
    game_index: Optional[int] = None,
) -> tuple[Run, GameDoc, AnalysisDoc, EvidenceDoc, MomentsDoc, VariationsDoc]:
    """Milestone 1: ingest -> engine -> evidence -> moments -> variations."""
    run = Run(run_dir, config)
    cfg_json = config.model_dump_json()

    # ---- ingest
    d = _digest(pgn_text, str(game_index), cfg_json)
    game_path = run.path("input", "game.json")
    if run.is_fresh("ingest", d) and game_path.exists():
        game = read_artifact(GameDoc, game_path)
        log(f"ingest: cached ({len(game.plies)} plies)")
    else:
        t0 = time.time()
        game = ingest(pgn_text, source_name=source_name, game_index=game_index)
        (run.path("input", "game.pgn")).write_text(pgn_text)
        (run.path("input", "configuration.json")).write_text(cfg_json)
        write_artifact(game, game_path)
        run.receipt("ingest", d, plies=len(game.plies), seconds=round(time.time() - t0, 2))
        log(f"ingest: {game.game_id} - {len(game.plies)} plies, result {game.result} ({game.termination})")

    # ---- engine analysis
    d = _digest(game.source_sha256, config.engine.model_dump_json(), config.thresholds.model_dump_json())
    analysis_path = run.path("analysis", "move_analysis.json")
    if run.is_fresh("analyze", d) and analysis_path.exists():
        analysis = read_artifact(AnalysisDoc, analysis_path)
        log("analyze: cached")
    else:
        t0 = time.time()
        last = {"msg": ""}

        def progress(msg: str) -> None:
            if msg != last["msg"]:
                last["msg"] = msg
                print(f"\r[btm] {msg}        ", end="", file=sys.stderr, flush=True)

        analysis = analyze_game(game, config.engine, config.thresholds,
                                cache_dir=CACHE_DIR / "engine", progress=progress)
        print("", file=sys.stderr)
        write_artifact(analysis, analysis_path)
        run.receipt("analyze", d, engine=analysis.engine_name, seconds=round(time.time() - t0, 2))
        log(f"analyze: {analysis.engine_name}, depth {analysis.depth}, {len(analysis.plies)} plies "
            f"in {time.time() - t0:.0f}s")

    # ---- evidence
    d = _digest(game.source_sha256, "evidence-v1")
    evidence_path = run.path("analysis", "positional_features.json")
    if run.is_fresh("evidence", d) and evidence_path.exists():
        evidence = read_artifact(EvidenceDoc, evidence_path)
        log("evidence: cached")
    else:
        evidence = extract_evidence(game)
        write_artifact(evidence, evidence_path)
        run.receipt("evidence", d, entries=len(evidence.entries))
        log(f"evidence: {len(evidence.entries)} facts")

    # ---- moments
    d = _digest(game.source_sha256, config.model_dump_json(), "moments-v1")
    moments_path = run.path("analysis", "critical_moments.json")
    if run.is_fresh("moments", d) and moments_path.exists():
        moments = read_artifact(MomentsDoc, moments_path)
        log("moments: cached")
    else:
        moments = score_moments(game, analysis, evidence, config)
        write_artifact(moments, moments_path)
        run.receipt("moments", d, challenges=len(moments.challenges), anchors=len(moments.variation_anchors))
        log(f"moments: {len(moments.key_moments)} key moments, {len(moments.challenges)} challenges, "
            f"{len(moments.variation_anchors)} variation anchors")

    # ---- variations
    d = _digest(game.source_sha256, config.engine.model_dump_json(),
                json.dumps([a.model_dump() for a in moments.variation_anchors]))
    variations_path = run.path("analysis", "candidate_variations.json")
    if run.is_fresh("variations", d) and variations_path.exists():
        variations = read_artifact(VariationsDoc, variations_path)
        log("variations: cached")
    else:
        variations = select_variations(game, analysis, moments, config.engine, cache_dir=CACHE_DIR / "engine")
        write_artifact(variations, variations_path)
        run.receipt("variations", d, lines=len(variations.lines))
        for line in variations.lines:
            log(f"variation: {line.label}  ({' '.join(m.san for m in line.moves)})  -> {line.eval_end.display()}")

    return run, game, analysis, evidence, moments, variations


def load_historical_facts(config: ProductionConfig) -> Optional[HistoricalFactsDoc]:
    if not config.historical_facts_path:
        return None
    path = Path(config.historical_facts_path)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    if not path.exists():
        raise FileNotFoundError(f"historical facts file not found: {path}")
    return read_artifact(HistoricalFactsDoc, path)


def run_phase3_stages(
    run: Run,
    game: GameDoc,
    analysis: AnalysisDoc,
    evidence: EvidenceDoc,
    moments: MomentsDoc,
    variations: VariationsDoc,
    config: ProductionConfig,
):
    """Phase 3 agent investigations: explorer -> collaboration -> detective.

    Returns (variations, collaboration|None, investigations|None). Artifacts
    and execution traces are persisted; spend is capped by phase3.max_agent_usd
    and recorded in the manifest.
    """
    from btm.agents.orchestrate import (
        build_traces_doc, run_collaboration, run_detective, run_explorer)
    from btm.agents.tools import ToolRegistry
    from btm.providers.llm import get_llm_provider

    from btm.models.agent_docs import CollaborationDoc, InvestigationsDoc

    p3 = config.phase3
    if not p3.any_agents:
        return variations, None, None

    # Completed agent investigations are expensive - reuse them on reruns.
    d = _digest(game.source_sha256, p3.model_dump_json(), config.llm.model_dump_json(),
                json.dumps(moments.key_moments),
                json.dumps([c.model_dump() for c in moments.challenges]), "agents-v1")
    collab_path = run.path("analysis", "commentator_analyses.json")
    inv_path = run.path("analysis", "detective_investigations.json")
    var_path = run.path("analysis", "candidate_variations.json")
    if run.is_fresh("agents", d):
        collaboration = read_artifact(CollaborationDoc, collab_path) if collab_path.exists() else None
        investigations = read_artifact(InvestigationsDoc, inv_path) if inv_path.exists() else None
        if var_path.exists():
            variations = read_artifact(VariationsDoc, var_path)
        log("agents: cached")
        return variations, collaboration, investigations

    llm = get_llm_provider(config.llm)
    usage0 = (llm.usage.input_tokens, llm.usage.output_tokens, llm.usage.cost_usd)
    tools = ToolRegistry(game, analysis, evidence, variations, config.engine,
                         p3.agent_budget, cache_dir=CACHE_DIR / "engine")
    collaboration = None
    investigations = None
    traces = []
    limits: list[str] = []
    t0 = time.time()
    try:
        if p3.variation_explorer:
            variations, explorer_doc, tr = run_explorer(
                game, analysis, moments, variations, config, llm, tools, log=log)
            traces += tr
            write_artifact(explorer_doc, run.path("analysis", "explorer_proposals.json"))
            write_artifact(variations, run.path("analysis", "candidate_variations.json"))
        if p3.dual_commentators:
            collaboration, tr = run_collaboration(game, analysis, moments, config, llm, tools, log=log)
            traces += tr
            limits += collaboration.limits_hit
            write_artifact(collaboration, run.path("analysis", "commentator_analyses.json"))
        if p3.chess_detective:
            investigations, tr = run_detective(game, analysis, moments, config, llm, tools, log=log)
            traces += tr
            write_artifact(investigations, run.path("analysis", "detective_investigations.json"))
    finally:
        tools.close()
        if llm.usage.cost_usd - usage0[2] > 0:
            try:
                run.add_cost("agents", llm.usage.cost_usd - usage0[2])
            except RuntimeError as exc:
                log(str(exc))
        traces_doc = build_traces_doc(game.game_id, traces, tools, llm, usage0, limits)
        write_artifact(traces_doc, run.path("traces", "agent_execution.json"))
    run.receipt("agents", d, runs=len(traces), tool_calls=tools.tool_calls,
                engine_searches=tools.engine_searches,
                cost_usd=round(llm.usage.cost_usd - usage0[2], 4),
                seconds=round(time.time() - t0, 1))
    log(f"agents: {len(traces)} runs, {tools.tool_calls} tool calls, "
        f"{tools.engine_searches} engine searches, ${llm.usage.cost_usd - usage0[2]:.3f}, "
        f"{time.time() - t0:.0f}s")
    return variations, collaboration, investigations


def run_script_stages(
    run: Run,
    game: GameDoc,
    analysis: AnalysisDoc,
    evidence: EvidenceDoc,
    moments: MomentsDoc,
    variations: VariationsDoc,
    config: ProductionConfig,
    collaboration=None,
    investigations=None,
) -> tuple[NarrativeDoc, CommentaryDoc, CheckReport]:
    """Milestone 2: narrative -> commentary -> verification (LLM calls)."""
    from btm.editorial import generate_commentary, generate_narrative
    from btm.providers.llm import get_llm_provider

    facts = load_historical_facts(config)

    # The script cache key covers only what the script actually depends on, so
    # unrelated config additions never invalidate paid artifacts.
    script_inputs = json.dumps({
        "llm": config.llm.model_dump(),
        "audience": config.audience, "style": config.style, "detail": config.detail,
        "language": config.language, "word_budget": config.word_budget, "theme": config.theme,
        "facts": config.historical_facts_path,
        "challenges": [c.model_dump() for c in moments.challenges],
        "anchors": [a.model_dump() for a in moments.variation_anchors],
        "discussions": ([d.discussion_id for d in collaboration.discussions]
                        if collaboration else []),
        "investigations": ([i.investigation_id for i in investigations.investigations]
                           if investigations else []),
        "variation_ids": [l.variation_id for l in variations.lines],
    }, sort_keys=True, default=str)
    d = _digest(game.source_sha256, script_inputs, "script-v2")
    narrative_path = run.path("content", "narrative.json")
    commentary_path = run.path("content", "commentary.json")
    report_path = run.path("content", "check_report.json")
    if run.is_fresh("script", d) and narrative_path.exists() and commentary_path.exists():
        narrative = read_artifact(NarrativeDoc, narrative_path)
        commentary = read_artifact(CommentaryDoc, commentary_path)
        report = read_artifact(CheckReport, report_path)
        log("script: cached")
        return narrative, commentary, report

    # A failed prior attempt can usually be repaired without regeneration.
    failed_path = run.path("content", "commentary_failed.json")
    initial_doc = None
    if failed_path.exists():
        try:
            initial_doc = read_artifact(CommentaryDoc, failed_path)
        except Exception as exc:  # unreadable failed doc: regenerate
            log(f"script: ignoring unreadable failed attempt ({exc})")

    llm = get_llm_provider(config.llm)

    # Rough preflight: chapters+framing+narrative calls at observed volumes.
    # Repairs only pay for targeted rewrites, which is far cheaper.
    est_calls = 2 if initial_doc is not None else 2 + 5
    est_cost = est_calls * (9000 * 4 + 2000 * 20) / 1e6 if config.llm.provider == "anthropic" else 0.0
    spent = sum(run.manifest["costs_usd"].values())
    if spent + est_cost > config.max_usd:
        raise RuntimeError(
            f"estimated script cost ${est_cost:.2f} would exceed the ${config.max_usd:.2f} cap "
            f"(already spent ${spent:.2f}); raise --max-usd to proceed"
        )

    t0 = time.time()
    try:
        if initial_doc is not None and narrative_path.exists():
            narrative = read_artifact(NarrativeDoc, narrative_path)
            log("narrative: reusing previous attempt's plan")
        else:
            narrative = generate_narrative(game, analysis, moments, facts, config, llm)
            write_artifact(narrative, narrative_path)
            log(f"narrative: theme '{narrative.theme[:70]}...', {len(narrative.chapters)} chapters, "
                f"hook at ply {narrative.hook_ply}")

        commentary, report = generate_commentary(
            game, analysis, evidence, moments, variations, narrative, facts, config, llm, log=log,
            initial_doc=initial_doc, collaboration=collaboration, investigations=investigations,
        )
        failed_path.unlink(missing_ok=True)
    except Exception as exc:
        # Keep the failing document on disk so failures are inspectable and a
        # fix does not require regenerating everything.
        from btm.editorial.commentary import ScriptError

        if isinstance(exc, ScriptError) and exc.doc is not None:
            write_artifact(exc.doc, run.path("content", "commentary_failed.json"))
            write_artifact(exc.report, run.path("content", "check_report.json"))
        raise
    finally:
        # Record spend even when generation or verification fails.
        if llm.usage.cost_usd > 0:
            try:
                run.add_cost("script", llm.usage.cost_usd)
            except RuntimeError as cap_exc:
                log(str(cap_exc))
    write_artifact(commentary, commentary_path)
    write_artifact(report, report_path)
    usage = llm.usage
    run.receipt("script", d, model=config.llm.model, calls=usage.calls,
                input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                cost_usd=round(usage.cost_usd, 4), words=commentary.total_words,
                seconds=round(time.time() - t0, 1))
    log(f"script: {len(commentary.beats)} beats, {commentary.total_words} words, "
        f"${usage.cost_usd:.3f} ({usage.input_tokens}in/{usage.output_tokens}out tokens), "
        f"{time.time() - t0:.0f}s")
    return narrative, commentary, report


def run_media_stages(
    run: Run,
    game: GameDoc,
    analysis: AnalysisDoc,
    moments: MomentsDoc,
    variations: VariationsDoc,
    narrative: NarrativeDoc,
    commentary: CommentaryDoc,
    config: ProductionConfig,
    through: str = "video",
    evidence: Optional[EvidenceDoc] = None,
    collaboration=None,
    investigations=None,
):
    """Milestones 3-4: storyboard -> TTS -> timeline -> mix -> render -> report."""
    from btm.media.master import encode_master
    from btm.media.mix import build_mix
    from btm.media.render import Renderer
    from btm.media.speech import synthesize_commentary
    from btm.media.subtitles import write_chapters, write_srt
    from btm.media.timeline import compile_timeline
    from btm.models.media_docs import AudioDoc, StoryboardDoc, TimelineDoc
    from btm.quality.outputs import write_annotated_pgn, write_transcript, write_youtube_pack
    from btm.quality.report import build_report
    from btm.storyboard import plan_storyboard

    timings: dict[str, float] = {}

    # ---- storyboard (deterministic, cheap - always recompute)
    t0 = time.time()
    storyboard = plan_storyboard(game, commentary, narrative, moments, variations, config,
                                 analysis=analysis, evidence=evidence,
                                 collaboration=collaboration, investigations=investigations)
    write_artifact(storyboard, run.path("content", "storyboard.json"))
    timings["storyboard"] = round(time.time() - t0, 2)
    log(f"storyboard: {len(storyboard.scenes)} scenes")

    # ---- speech synthesis (content-addressed cache makes reruns free)
    t0 = time.time()
    last = {"msg": ""}

    def progress(msg: str) -> None:
        if msg != last["msg"]:
            last["msg"] = msg
            print(f"\r[btm] {msg}        ", end="", file=sys.stderr, flush=True)

    audio = synthesize_commentary(commentary, game, config, run.dir, CACHE_DIR / "tts",
                                  progress=progress)
    print("", file=sys.stderr)
    write_artifact(audio, run.path("audio", "narration_manifest.json"))
    timings["tts"] = round(time.time() - t0, 2)
    total_speech = sum(c.n_samples for c in audio.clips) / 48000
    log(f"tts: {len(audio.clips)} clips, {total_speech:.0f}s of speech ({config.tts.provider})")

    # ---- timeline
    t0 = time.time()
    timeline = compile_timeline(storyboard, audio, commentary, game, config)
    write_artifact(timeline, run.path("visuals", "timeline.json"))
    timings["timeline"] = round(time.time() - t0, 2)
    log(f"timeline: {timeline.total_frames} frames "
        f"({timeline.total_frames / timeline.fps / 60:.1f} min), {len(timeline.events)} events")

    # ---- subtitles + chapters + transcript + pgn + youtube pack
    out_dir = run.path("output", "x").parent
    write_srt(timeline, out_dir / "subtitles.srt")
    write_chapters(timeline, out_dir / "chapters.txt")
    write_transcript(commentary, out_dir / "transcript.txt")
    write_annotated_pgn(game, analysis, out_dir / "annotated_game.pgn")
    write_youtube_pack(game, narrative, timeline, (out_dir / "chapters.txt").read_text(), out_dir)

    # ---- audio mix
    t0 = time.time()
    mixed = out_dir.parent / "audio" / "mixed_audio.wav"
    build_mix(timeline, run.dir, mixed)
    timings["mix"] = round(time.time() - t0, 2)
    log(f"mix: {mixed.name} mastered to -16 LUFS")

    if through == "audio":
        return storyboard, audio, timeline, None

    # ---- render + encode
    t0 = time.time()
    renderer = Renderer(timeline, storyboard, game, config, CACHE_DIR / "assets",
                        analysis=analysis, moments=moments)
    video_path = out_dir / "final_video.mp4"
    encode_master(renderer, mixed, config.video, video_path, progress=progress)
    print("", file=sys.stderr)
    timings["render"] = round(time.time() - t0, 2)
    log(f"render: {video_path.name} in {timings['render']:.0f}s")

    # ---- quality report
    outputs = {
        "video": "output/final_video.mp4", "subtitles": "output/subtitles.srt",
        "chapters": "output/chapters.txt", "transcript": "output/transcript.txt",
        "annotated_pgn": "output/annotated_game.pgn",
        "youtube_description": "output/youtube_description.txt",
        "narration_audio": "audio/mixed_audio.wav",
    }
    report = build_report(run.dir, game, commentary, storyboard, timeline,
                          renderer.scene_end_fens, config, run.manifest["costs_usd"],
                          timings, outputs)
    write_artifact(report, out_dir / "production_report.json")
    status = "READY" if report.ready else "NOT READY"
    log(f"report: {status} - " + ", ".join(f"{c.check_id}:{c.status}" for c in report.checks))
    return storyboard, audio, timeline, report
