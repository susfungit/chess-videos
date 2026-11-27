"""Beyond the Move command-line interface."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from btm.chessio import IngestError
from btm.config import load_config
from btm.pipeline import PROJECT_ROOT, log, run_chess_stages


def _read_pgn(args) -> tuple[str, str]:
    if args.pgn == "-":
        return sys.stdin.read(), "<stdin>"
    path = Path(args.pgn)
    if not path.exists():
        raise SystemExit(f"error: PGN file not found: {path}")
    return path.read_text(), path.name


def _common_config(args):
    preset = Path(args.preset) if args.preset else None
    if preset and not preset.exists():
        candidate = PROJECT_ROOT / "presets" / f"{args.preset}.json"
        if candidate.exists():
            preset = candidate
        else:
            raise SystemExit(f"error: preset not found: {args.preset}")
    overrides = {}
    if getattr(args, "max_usd", None) is not None:
        overrides["max_usd"] = args.max_usd
    import json as _json

    data = _json.loads(preset.read_text()) if preset else {}
    data.update(overrides)
    if getattr(args, "llm_provider", None):
        data.setdefault("llm", {})["provider"] = args.llm_provider
    if getattr(args, "llm_model", None):
        data.setdefault("llm", {})["model"] = args.llm_model
    if getattr(args, "tts_provider", None):
        data.setdefault("tts", {})["provider"] = args.tts_provider
    from btm.config import ProductionConfig

    return ProductionConfig.model_validate(data)


def _run_dir(args, config) -> Path:
    if args.run_dir:
        return Path(args.run_dir)
    stem = Path(args.pgn).stem if args.pgn != "-" else "stdin"
    return PROJECT_ROOT / "productions" / stem


def cmd_analyze(args) -> int:
    config = _common_config(args)
    pgn_text, source_name = _read_pgn(args)
    try:
        run, game, analysis, evidence, moments, variations = run_chess_stages(
            pgn_text, source_name, config, _run_dir(args, config), game_index=args.game_index
        )
    except IngestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 6
    run.release()
    log(f"analysis artifacts written to {run.dir}")

    print(f"\n{game.headers.get('White', '?')} vs {game.headers.get('Black', '?')} - "
          f"{game.result} ({game.termination}), {len(game.plies)} half-moves")
    print(f"engine: {analysis.engine_name} depth {analysis.depth} (multipv {analysis.multipv})\n")
    counts: dict[str, int] = {}
    for pa in analysis.plies:
        counts[pa.classification] = counts.get(pa.classification, 0) + 1
    print("classifications:", ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    print("key moments (ply):", ", ".join(str(p) for p in sorted(moments.key_moments)))
    for ch in moments.challenges:
        ply = game.plies[ch.ply_index]
        print(f"challenge {ch.challenge_id}: before move {ply.fullmove_number}"
              f"{'.' if ply.side == 'white' else '...'}{ply.san} ({ch.question_type})")
    for line in variations.lines:
        print(f"variation @ply {line.anchor_ply}: {line.label} "
              f"[{' '.join(m.san for m in line.moves)}] -> {line.eval_end.display()}")
    return 0


def cmd_produce(args) -> int:
    from btm.editorial.commentary import ScriptError
    from btm.pipeline import run_script_stages
    from btm.providers.llm import LLMError

    config = _common_config(args)
    pgn_text, source_name = _read_pgn(args)
    try:
        run, game, analysis, evidence, moments, variations = run_chess_stages(
            pgn_text, source_name, config, _run_dir(args, config), game_index=args.game_index
        )
    except IngestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 6
    try:
        return _produce_rest(args, config, run, game, analysis, evidence, moments, variations)
    finally:
        run.release()


def _produce_rest(args, config, run, game, analysis, evidence, moments, variations) -> int:
    from btm.editorial.commentary import ScriptError
    from btm.pipeline import run_script_stages
    from btm.providers.llm import LLMError

    from btm.pipeline import run_phase3_stages

    try:
        variations, collaboration, investigations = run_phase3_stages(
            run, game, analysis, evidence, moments, variations, config
        )
    except Exception as exc:
        print(f"error (phase3 agents): {exc}", file=sys.stderr)
        return 7

    try:
        narrative, commentary, report = run_script_stages(
            run, game, analysis, evidence, moments, variations, config,
            collaboration=collaboration, investigations=investigations,
        )
    except (ScriptError, LLMError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3

    print(f"\ntheme: {narrative.theme}")
    print(f"chapters: {' | '.join(c.title for c in narrative.chapters)}")
    print(f"script: {len(commentary.beats)} beats, {commentary.total_words} words")
    warns = [c for c in report.checks if c.status == "warn"]
    print(f"verification: {'PASS' if report.ok else 'FAIL'} ({len(report.checks)} checks, {len(warns)} warnings)")
    for w in warns:
        print(f"  warn [{w.check_id}] {w.message}")
    if args.through == "script":
        print(f"\nscript ready for review in {run.dir}/content/ "
              "(rerun with --through video to produce the film)")
        return 0

    from btm.pipeline import run_media_stages

    try:
        storyboard, audio, timeline, media_report = run_media_stages(
            run, game, analysis, moments, variations, narrative, commentary, config,
            through=args.through, evidence=evidence,
            collaboration=collaboration, investigations=investigations,
        )
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4
    if args.through == "audio":
        print(f"\naudio + timeline ready in {run.dir} (stopped before rendering)")
        return 0
    print(f"\nfinal video: {run.dir}/output/final_video.mp4")
    print(f"duration: {media_report.duration_seconds / 60:.1f} min | "
          f"scenes {media_report.scene_count} | challenges {media_report.challenge_count} | "
          f"variations {media_report.variation_count}")
    print(f"quality: {'READY' if media_report.ready else 'NOT READY'}")
    for c in media_report.checks:
        print(f"  {c.status:4s} [{c.check_id}] {c.message}")
    return 0 if media_report.ready else 5


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="btm", description="Beyond the Move - PGN to narrated chess video")
    sub = parser.add_subparsers(dest="command", required=True)

    p_analyze = sub.add_parser("analyze", help="run the chess analysis stages (no paid calls)")
    p_analyze.add_argument("--pgn", required=True, help="PGN file path, or - for stdin")
    p_analyze.add_argument("--preset", help="preset name (presets/<name>.json) or path")
    p_analyze.add_argument("--game-index", type=int, default=None, help="0-based game index for multi-game files")
    p_analyze.add_argument("--run-dir", help="production directory (default: productions/<pgn-stem>)")
    p_analyze.add_argument("--max-usd", type=float, default=None, help="spend ceiling override")
    p_analyze.set_defaults(func=cmd_analyze)

    p_produce = sub.add_parser("produce", help="run the production pipeline")
    p_produce.add_argument("--pgn", required=True, help="PGN file path, or - for stdin")
    p_produce.add_argument("--preset", help="preset name (presets/<name>.json) or path")
    p_produce.add_argument("--game-index", type=int, default=None)
    p_produce.add_argument("--run-dir", help="production directory (default: productions/<pgn-stem>)")
    p_produce.add_argument("--max-usd", type=float, default=None, help="spend ceiling override")
    p_produce.add_argument("--through", choices=["script", "audio", "video"], default="script",
                           help="stop after this stage (default: script, the review checkpoint)")
    p_produce.add_argument("--llm-provider", choices=["anthropic", "fake"], default=None)
    p_produce.add_argument("--llm-model", default=None)
    p_produce.add_argument("--tts-provider", choices=["edge", "fake"], default=None)
    p_produce.set_defaults(func=cmd_produce)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
