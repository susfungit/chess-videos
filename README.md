# Beyond the Move

*Every move has a story.*

Turns a chess game (PGN) into a narrated, educational MP4 video: Stockfish
analysis of every move, verified AI commentary, viewer challenges, alternative
variations, an animated board, synchronized narration, subtitles and chapters.

Phase 3 adds the signature experience (all off by default; enable via
`presets/phase3-demo.json` or `phase3.*` config): **Parallel Universes**
split-screen (actual game vs. alternative on two independent boards, real game
state untouchable), **Alex & Sam dual commentators** (independent bounded
tool-using investigations, evidence-based collaboration, distinct voices,
speaker-tagged subtitles), **Chess Detective** retrospective investigations
with rewind scenes, a **Variation Explorer** that curates teachable lines, 20
shared structured chess tools with budgets and execution traces, king-danger
heatmaps and maneuver routes, narrative categories, scene fades and signature
sound cues. Run the demo preset:

```bash
btm produce --pgn fixtures/opera.pgn --preset phase3-demo --through video --max-usd 2
```

Phase 2 adds: tactical pattern detection (forks, skewers, discovered attacks,
pins, defensive resources) with automatic on-board visualization, a progressive
evaluation timeline with a spoiler-free full reveal in the closing summary,
selective engine-evaluation reveals (`always` / `selective` / `hidden`),
graded challenges with verified acceptable answers, purpose-labelled
variations (BETTER WAS / TEMPTING, BUT… / WHAT IF?), importance-driven
narration pacing and animation speed, lesson positions in the summary, scene
fades and configurable importance scoring. See `AGENTS.md` for the logical
agent roles.

## Requirements

- Python 3.10+
- [Stockfish](https://stockfishchess.org) (`brew install stockfish`)
- FFmpeg (`brew install ffmpeg`)
- librsvg for piece rasterization (`brew install librsvg`)
- `ANTHROPIC_API_KEY` in the environment (for commentary generation)

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest              # run the test suite
git config core.hooksPath scripts/githooks  # secret guard: blocks committing API keys/.env
```

Secrets policy: keys live only in environment variables (`.env` is gitignored;
copy `.env.example`). No key is ever written to artifacts, manifests, or logs,
and the pre-commit hook refuses commits containing key-shaped strings.

## Usage

```bash
# Chess analysis only (free, local): engine, evidence, key moments, variations
btm analyze --pgn fixtures/opera.pgn --preset opera

# Through the verified narration script (LLM calls; default review checkpoint)
btm produce --pgn fixtures/opera.pgn --preset opera --through script

# Full film: TTS, timeline, render, master MP4 + subtitles + report
btm produce --pgn fixtures/opera.pgn --preset opera --through video

# Any other game, default preset, explicit spend ceiling
btm produce --pgn mygame.pgn --through video --max-usd 1
```

PGN can also be piped: `cat game.pgn | btm produce --pgn - ...`.

Outputs land in `productions/<name>/`:

```
input/        game.pgn, configuration.json, game.json
analysis/     move_analysis.json, positional_features.json,
              critical_moments.json, candidate_variations.json
content/      narrative.json, commentary.json, check_report.json, storyboard.json
audio/        narration/*.wav, narration_manifest.json, mixed_audio.wav
visuals/      timeline.json
output/       final_video.mp4, subtitles.srt, chapters.txt, transcript.txt,
              annotated_game.pgn, youtube_description.txt, youtube_titles.txt,
              production_report.json
manifest.json stage receipts, input hashes, recorded costs
```

Engine searches and TTS clips are content-addressed in `cache/`, so interrupted
runs resume cheaply and edits only regenerate what they touch.

## How accuracy is enforced

- python-chess replays every move, variation and storyboard scene; anything
  illegal is a hard error.
- The LLM may only state chess facts that carry a typed claim referencing
  machine-extracted board evidence; a deterministic verifier replays every
  claim and triggers targeted rewrites.
- Historical statements must cite a curated facts file (see
  `fixtures/opera_history.json`); years without citations fail verification.
- The video timeline is compiled from measured PCM sample counts of the real
  narration (1 frame = 1,600 samples at 48 kHz / 30 fps), so board events land
  on the words that describe them.
- The quality report decodes the finished MP4 and compares every scene's final
  board against an independent replay.

## Providers

- **LLM**: `anthropic` (default, model `claude-opus-5-5`) or `fake`
  (deterministic, for tests). Configurable per preset or `--llm-provider`.
- **TTS**: `edge` (free Microsoft neural voices, default voice
  `en-US-AndrewNeural`) or `fake`. Narration is synthetic; disclose
  accordingly when publishing.

## Licenses and attribution

- Chess piece images: Cburnett piece set, rasterized from
  [python-chess](https://python-chess.readthedocs.io) (CC BY-SA / GPL; keep the
  attribution line in generated video descriptions).
- Fonts: Inter and Source Serif 4 (SIL Open Font License, see
  `assets/fonts/OFL-*.txt`).
- Move sounds: synthesized programmatically, no third-party assets.

## Architecture

See `docs/DESIGN.md` for the approved design: pipeline stages, artifact
contracts, verification strategy, visual identity, extension points for the
full product vision (Parallel Universes, dual commentators, Chess Detective,
heatmaps, Shorts, companion website), risks and acceptance criteria.
