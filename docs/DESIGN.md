# Beyond the Move — Proof-of-Concept Design

*Every move has a story.*

Status: **proposed — awaiting approval before implementation.**
Scope: Phase 1 proof of concept per spec §37/§38, architected so Phases 2–5 add capability without rework.

---

## 1. Executive summary

Beyond the Move turns a PGN into a professionally narrated, educational chess video. The proof of concept is a local Python CLI that produces one complete film: the Opera Game (Morphy vs. Duke of Brunswick & Count Isouard, Paris 1858) as a 7–10 minute, 1080p/30fps, H.264/AAC MP4 with synchronized narration, subtitles, three viewer challenges, and at least two verified alternative variations — plus an annotated PGN, analysis JSON, transcript, chapters, and a production quality report.

The pipeline is a sequence of deterministic stages connected by versioned JSON artifacts on disk. Chess truth comes only from python-chess and Stockfish. The LLM writes the story and the words, but every factual claim it makes is typed, tied to machine-checked evidence, and verified by replay before it can be spoken. Time is owned by the audio: the video timeline is compiled from measured PCM sample counts of the actual synthesized narration, so board events land on the words that describe them.

A second, unrelated PGN must pass through the same command unchanged for the PoC to be accepted.

## 2. Proof-of-concept scope

**In scope (spec §37 Phase 1 + §38 pilot brief):**

1. PGN ingestion and validation (file or pasted text, headers, FEN setups, annotations, variations, clocks).
2. Stockfish analysis of every half-move (evals, candidates, PVs, loss, classification).
3. Importance scoring and critical-moment identification.
4. Verified, grounded, audience-tuned commentary for every actual move.
5. Two+ legal, engine-checked alternative variations with clean return to the game.
6. Three viewer challenges with hidden answers, countdown, and reveal.
7. Structured scene-based storyboard (editable JSON checkpoint before paid/slow stages).
8. Animated 1080p board rendering (smooth moves, captures, castling, en passant, promotion, arrows, highlights, material rail, move list, captions).
9. Single-narrator TTS with chess-notation pronunciation.
10. Sample-accurate audio/visual sync; SRT subtitles; chapter timestamps.
11. Playable MP4 master + quality report; documented reproducible commands.

**Deliberately deferred (architecture keeps the door open — see §14):** split-screen Parallel Universes, dual commentators, Chess Detective, evaluation-graph animation, heatmaps, Time Machine, Shorts, thumbnails, companion website, UI, database, FastAPI, MCP, multi-language, 4K/9:16, background music. Deferred features must cost zero code changes to the PoC contracts when added — only new modules and new scene types.

**PoC fixed defaults:** 1920×1080, 16:9, 30 fps, English, single narrator, beginner–intermediate audience, educational style, evaluation selectively revealed, music off.

## 3. Architecture

A single local Python process runs stages in dependency order. Each stage reads validated artifacts, does one job, and atomically writes a validated artifact. Any stage can be re-run alone; expensive results (engine analysis, TTS clips) are content-addressed and cached.

```mermaid
flowchart LR
  subgraph Chess["Chess truth (deterministic)"]
    IN[PGN + config] --> ING[Ingest & validate]
    ING --> ENG[Stockfish analysis]
    ENG --> FEAT[Position features & evidence]
    FEAT --> CRIT[Importance & critical moments]
    CRIT --> VAR[Variation selection & replay check]
  end
  subgraph Editorial["Editorial (LLM, grounded)"]
    VAR --> NARR[Narrative outline]
    NARR --> COMM[Commentary beats + typed claims]
    COMM --> VER{Claim verifier}
    VER -- fail --> COMM
    VER -- pass --> SB[Storyboard]
  end
  subgraph Media["Media (deterministic)"]
    SB --> TTS[TTS clips 48kHz PCM]
    TTS --> TL[Timeline compiler - audio is master clock]
    TL --> REND[Board renderer - Pillow frames]
    TL --> SUB[SRT + chapters]
    TL --> MIX[Audio mix]
    REND --> ENC[FFmpeg encode & mux]
    MIX --> ENC
    ENC --> QA[Decode check + quality report]
  end
```

Three ownership rules keep the system honest:

- **The chess layer owns the board.** No position, move, or evaluation exists unless python-chess replayed it and Stockfish scored it.
- **The editorial layer owns the words** but can only reference evidence IDs the chess layer produced; the verifier replays every claim.
- **The media layer owns time.** Scene durations are outputs of measured audio, never inputs.

### Component responsibilities and interfaces

| Component (module) | Interface | Responsibility / failure behavior |
|---|---|---|
| Ingest (`chessio`) | `ingest(pgn_text, config) -> GameDoc` | Parse headers, moves, NAGs, comments, nested variations, FEN setups, clocks. Replay every node; store per-ply SAN/UCI/FEN-before/FEN-after. Reject illegal moves, malformed PGN, contradictory results with line/ply location. Multi-game files require explicit index. |
| Engine (`engine`) | `analyze(game, engine_cfg) -> AnalysisDoc` | UCI via python-chess. Per ply: eval before/after (White perspective + mover perspective), MultiPV candidates with PVs, played-move score, loss in cp and win-probability points, depth/engine provenance. Deeper re-search of flagged positions. Content-addressed cache (FEN+history+options+engine id). Resumable per-ply checkpoints. |
| Features (`features`) | `extract(board, move) -> Evidence[]` | Deterministic facts with witness squares: material by piece, development counts, castling rights/status, checks, captures, pins, attackers/defenders per square, hanging pieces, open files, passed/isolated/doubled pawns, forced-move detection, game phase. Each fact gets a stable `evidence_id`. |
| Moments (`moments`) | `score(analysis, theme) -> CriticalMoments` | 0–1 importance per ply from weighted signals (§6). Stores per-signal reasons. Selects challenge positions and variation anchors within the duration budget. |
| Variations (`variations`) | `select(analysis, moments, budget) -> Variations` | Candidate lines from engine PVs + PGN annotations + teaching questions. Replay each from exact parent FEN; store entry/exit positions and the restore target. Illegal or unverifiable lines are dropped, never repaired silently. |
| LLM provider (`providers.llm`) | `LLMProvider.generate(task, schema, context) -> dict` | Protocol; Anthropic adapter first. Structured JSON output validated against schema; records model id, prompt version, token usage, cost. Handles refusal/invalid-JSON/timeout with bounded retries. |
| Narrative (`narrative`) | `outline(analysis, moments, profile) -> NarrativeDoc` | One LLM call over the *complete* analysis: theme, chapters, hook, turning points, 3–5 lessons. Only curated historical facts supplied in the fixture may be referenced. |
| Commentary (`commentary`) | `write(narrative, analysis, profile) -> CommentaryDoc` | Chapter-batched LLM calls produce beats: spoken text + display text + typed claims referencing evidence IDs. Complete mainline coverage enforced. |
| Verifier (`verify`) | `check(commentary, game, analysis) -> CheckReport` | Replays every claim: evidence resolution, capture/check/mate wording vs. board truth, eval direction vs. perspective, variation legality, chronology, coverage, no un-cited history, post-variation cursor restore. Failures name the beat and reason for a targeted rewrite (max N rounds), then hard-fail. |
| Storyboard (`storyboard`) | `plan(commentary, variations, style) -> StoryboardDoc` | Ordered scenes with type, entry/exit position, moves per lane (game vs. variation), narration beat refs, visual events anchored to beats, reveal/hold rules, chapter labels. |
| TTS provider (`providers.tts`) | `TTSProvider.synthesize(text, voice) -> Clip` | Protocol; clips normalized to 48 kHz mono PCM WAV with recorded sample counts. Pronunciation layer converts SAN to speech ("knight to f3", "bishop takes f7, check", "queenside castling") and applies the name dictionary before synthesis. Cache keyed by (provider, voice, settings, text). |
| Timeline (`timeline`) | `compile(storyboard, clips, fps) -> TimelineDoc` | The master clock. Assigns each clip a start sample; quantizes visual events to frames (1 frame = 1,600 samples at 48 kHz/30 fps); inserts challenge holds as explicit silence; derives SRT intervals and chapter marks. Rejects overlaps and dangling anchors. |
| Renderer (`render`) | `render(timeline, game, assets) -> frame stream` | Pillow composition: cached static board layer + interpolated pieces + overlays + caption strip + side rail. Eased move animation; both castling pieces together; en passant victim removed from its true square; promotion piece swap on arrival. Pipes raw frames to FFmpeg. Snapshots each scene's entry/exit board for QA. |
| Master (`master`) | `encode(frames, mix, timeline) -> outputs` | One continuous audio mix (no per-scene AAC seams), libx264 yuv420p CRF 18 + AAC 192k, faststart. Writes MP4, SRT, chapters, transcript, annotated PGN. Probes and fully decodes the result. |
| Orchestrator (`pipeline`, `cli`) | `btm produce/preview/render` | Preflight (stockfish, ffmpeg, keys), cost estimate vs. spend cap, stage ordering, checkpoint/resume, manifest with input hashes and stage receipts, final report. Default run stops at the storyboard for cheap human review; `--auto` continues under an explicit cost ceiling. |

### Workflow sequence

```mermaid
sequenceDiagram
  actor U as User
  participant CLI
  participant CH as Chess layer
  participant L as LLM
  participant T as TTS
  participant M as Media
  U->>CLI: btm produce --pgn opera.pgn --preset opera
  CLI->>CH: ingest, analyze all plies, score, select variations
  CH-->>CLI: analysis artifacts (cached, resumable)
  CLI->>L: narrative outline (full-game context)
  CLI->>L: commentary beats per chapter (evidence-restricted)
  CLI->>CH: verify every claim and line by replay
  alt claim fails
    CLI->>L: rewrite the named beat (bounded)
  end
  CLI-->>U: script + storyboard + cost report (review checkpoint)
  U->>CLI: btm render --approve   (or --auto earlier)
  CLI->>T: synthesize beats, measure samples
  CLI->>M: compile timeline, render frames, mix, encode, decode-check
  M-->>U: final.mp4 + srt + chapters + report
```

## 4. Technology selections and rationale

| Concern | Choice | Rationale / alternatives considered |
|---|---|---|
| Language & runtime | Python 3.12, `pyproject.toml`, venv | Spec preference; whole pipeline in one runtime. |
| CLI | `argparse` (stdlib) | No dependency; three subcommands don't justify typer/click. |
| Chess rules & PGN | python-chess | De-facto standard: parsing, replay, SAN/UCI, UCI engine protocol, SVG boards. |
| Engine | Stockfish 16+ (separately installed binary, path configurable) | Strongest open engine; identity (version/NNUE) recorded in artifacts. PoC settings: depth 18, MultiPV 3, 1 thread, 128 MB hash; depth-22 recheck on featured moments. |
| Validation | Pydantic v2 models, exported to JSON Schema 2020-12 in `schemas/` | One source of truth: runtime validation and versioned on-disk contracts from the same definitions. |
| LLM | Provider protocol; **Anthropic adapter first, default `claude-opus-5-5`** | User runs Claude tooling; strongest grounded writing. Structured outputs keep JSON valid. Config swaps model or provider (OpenAI-compatible/local endpoints later) without touching pipeline code. Keys via env vars only. |
| TTS | Provider protocol; **edge-tts adapter first (free Microsoft neural voices)**; premium adapter (ElevenLabs / OpenAI / Google) behind the same protocol after a voice audition | $0 cost for iteration while the pipeline stabilizes; genuinely natural voices. No word-level marks → sync design uses clause-level clips (§8), which works with *any* provider, so upgrading voices never changes the sync model. |
| Board rendering | Licensed SVG pieces (Cburnett set, CC BY-SA, attribution shipped) rasterized once per resolution via cairosvg → Pillow frame composition → raw frames piped to FFmpeg | Frame-exact control of animation, overlays, and reveal timing in pure Python. **Remotion rejected for PoC**: adds Node+browser runtime and nondeterministic layout for no PoC benefit; worth revisiting for elaborate Phase 3+ compositions. MoviePy rejected: thin wrapper, poor control, slow. |
| Encoding/mux/loudness | FFmpeg (libx264 CRF 18 yuv420p, AAC 48 kHz 192k, +faststart), loudnorm measurement to −16 LUFS / −1 dBTP | Universal compatibility target per spec §32. |
| Fonts | OFL-licensed (serif for titles, clean sans for UI/captions), vendored in `assets/` | Pinned rendering across machines; licenses inventoried. |
| Persistence | JSON artifacts on disk + content-addressed `cache/` | Spec: no DB until a real need exists. |
| Deferred | FastAPI, Streamlit/React, SQL, Docker, MCP, Remotion | No users of those interfaces yet (spec §29: simple architecture that can evolve). |

## 5. Repository structure

```text
chess-videos/                      # project root (user-mandated parent)
  pyproject.toml                   # package `btm`, console script `btm`
  README.md                        # setup, licenses, reproduction commands
  .env.example                     # ANTHROPIC_API_KEY=... (names only, no values)
  docs/DESIGN.md                   # this document
  src/btm/
    cli.py  pipeline.py  config.py
    models/                        # Pydantic contracts (one module per artifact kind)
    chessio/                       # ingest, validation, normalized game doc
    engine/                        # UCI session, caching, eval normalization
    features/                      # evidence extraction (facts + witnesses)
    moments/                       # importance scoring, challenge/variation selection
    variations/                    # line selection + replay verification
    editorial/                     # narrative, commentary, prompts/, verifier
    storyboard/                    # scene planning
    providers/
      llm/                         # protocol + anthropic.py (+ future adapters)
      tts/                         # protocol + edge_tts.py, pronunciation.py
    media/                         # timeline, board renderer, overlays, mix, subtitles, master
    quality/                       # chess/content/media/report checks
  schemas/                         # exported JSON Schemas, versioned (btm-0.1)
  presets/                         # opera.json, default.json
  assets/                          # pieces/ (SVG + license), fonts/ (OFL), sounds/
  fixtures/                        # opera.pgn (+ source citation & checksum),
                                   # opera_history.json (curated citable facts),
                                   # second_game.pgn, adversarial/*.pgn
  tests/                           # unit, contract, integration, e2e
  productions/<run-id>/            # gitignored; layout per spec §27
    input/ analysis/ content/ audio/ visuals/ output/
    manifest.json                  # hashes, stage receipts, approvals, costs
  cache/                           # gitignored; engine/ and tts/ content-addressed
```

## 6. Chess analysis design

**Positions and perspective.** Mainline positions are `p0…pN` from the (possibly custom-FEN) start; a variation position is identified by parent id + UCI path. Every eval is stored twice: White-perspective (for the timeline/graph) and mover-perspective (for loss). Mate scores stay structured (`{mate: +3}`), never folded into centipawns.

**Win-probability model.** Centipawns map to expected winning chances via the standard logistic fit (`win% = 50 + 50·(2/(1+e^(−0.00368·cp))−1)`). Classification and importance use **win-probability deltas**, not raw centipawns (spec §5: "changes in estimated winning chances"), so a 150 cp slip in an equal position weighs more than in a +8 rout.

**Move classification (configurable thresholds, defaults):** best (matches stable top candidate) · excellent/good (≤2 win-pts lost, by candidate rank) · interesting (eval-neutral but high tactical content) · inaccuracy ≥8 win-pts lost · mistake ≥15 · blunder ≥25 · forced (exactly one legal move, or all alternatives lose ≥25) · tactical/positional sacrifice (≥2 pawns of material committed while eval holds within 1 win-pt — classification separate from quality labels) · missed opportunity (opponent's previous error not punished). "Brilliant" requires a sacrifice **plus** uniqueness evidence (only non-losing move at recorded depth), never a label the LLM may invent.

**Importance score** = weighted sum, 0–1, reasons stored per signal: 30% win-prob swing or mate-state change · 20% forcing content (checks, captures, material commitment, only-moves) · 15% candidate separation (gap between best and second-best) · 15% theme relevance (e.g. development/king-safety facts for the Opera theme) · 10% structural transformation (castling, queen trade, pawn-structure change, phase transition) · 10% educational difficulty (would the audience find it?). Adjacent moments teaching the same idea are de-duplicated. The score drives narration length, variation screen time, and challenge selection.

**Variations.** Each selected line: 2–6 plies, chosen for instructional contrast (e.g. "what if Black grabs the queen?"), replayed from its exact parent FEN, engine-checked at its root, labeled on screen, and closed with an explicit restore of the mainline cursor — verified by test.

## 7. Grounded commentary and verification

Generation is two-pass, with the whole game known before any sentence is written (spec §16):

1. **Narrative pass** — one LLM call with the complete analysis summary → theme, chapters, hook (the Opera hook previews the pre-16.Qb8 position without spoiling it), turning points, lessons. Historical statements may only use `fixtures/opera_history.json` (player names, event, year, consultation format — each with a source citation); anything else is rejected by the verifier.
2. **Commentary pass** — per chapter, the LLM receives only that chapter's plies, their evidence facts, candidate moves, and the narrative thread, and returns beats:

```json
{
  "beat_id": "b041", "ply": 23, "scene_hint": "move",
  "spoken": "Morphy castles long, and look what it does: his rook lands on d one, straight down the open file at the pinned knight.",
  "display": "12.O-O-O!",
  "claims": [
    {"type": "castle", "side": "white", "wing": "queenside", "evidence": "ev_p23_castle"},
    {"type": "piece_on", "piece": "R", "square": "d1", "evidence": "ev_p23_rook_d1"},
    {"type": "pin", "pinned": "d7-knight", "to": "king", "evidence": "ev_p23_pin_d7"}
  ]
}
```

3. **Verification pass (deterministic)** — resolves every evidence id; re-derives each typed claim from the board (including negations, move order, and side); replays every spoken variation; checks mainline coverage (every ply in exactly one chronological beat group), perspective words vs. eval sign, challenge answers vs. engine, and absence of un-cited history/intentions. Failures trigger a targeted rewrite of the named beat only (≤2 rounds), then the run stops with a precise report. Interpretive phrases ("Morphy prefers activity") must be hedged ("seems to", "a plan like") and are flagged for the human review checkpoint rather than machine-failed.

Routine replies share a sentence but keep separate visual cues; critical moments get full paragraphs — allocation follows importance (spec §4.3, §7).

## 8. Audio, sync, and timing

- Spoken text is split into **clause-level clips** at authoring time, each with an optional visual anchor ("on clip 3, play the move"; "after clip 5, draw the arrow"). This gives provider-independent sync without word-level timestamps: every anchor is a clip boundary whose exact sample position is known after synthesis.
- Clips are normalized to 48 kHz mono PCM; the **sample count is the master clock**. Frame quantization happens exactly once (1,600 samples/frame); cumulative drift is impossible by construction.
- Notation is spoken from the *legal board transition* (disambiguation, captures, check/mate, castling, promotion) — e.g. show `Qb8+`, say "queen to b eight, check". SAN stays on screen in the move rail.
- Challenges: question clips → explicit modeled silence with countdown ring (6 s) and "pause for more time" caption → reveal clips. Move list, captions, arrows, and eval are suppressed until the reveal event.
- Deliberate pauses (≈600 ms) before reveals; ≈300 ms between beats.
- One continuous mixed WAV (narration + quiet move/capture ticks on a separate bus) encoded once — no per-scene AAC priming gaps. Targets: −16 LUFS integrated, −1 dBTP ceiling, measured by FFmpeg loudnorm.
- SRT and chapter files derive from the same timeline object the renderer uses, so subtitles and reveals cannot disagree with the picture.

## 9. Visual identity

Charcoal backdrop; board in ivory / muted slate-blue; the board is always the primary focus. Reserved lower caption band (readable at phone size); right side rail with players, move rail, material count, and the (usually hidden) eval bar. Restrained serif for title cards, clear sans for everything else; "Every move has a story" on the closing card.

Color + label conventions (never color alone): **Game** = neutral/blue solid arrows & trail · **"What if?" variation** = amber dashed border and arrows · threats = red · recommended = green. Max two overlay marks at once. Eased piece motion (~400 ms typical, longer hold after a tactical reveal), fixed camera, both castling pieces animated together, promotion swap on arrival. Branding corner mark; attribution card for piece set and fonts in the credits.

## 10. Sample storyboard (Opera Game, ~8:30 target)

Durations are editorial targets; the compiler sets real times from measured audio. Game coverage is complete — every half-move appears with a cue and explanation.

| Target | Coverage | Viewer sees / hears |
|---|---|---|
| 0:00–0:30 | Hook | Position before 16.Qb8!! shown, answer hidden: "White to play — the rook wants d8, but a knight guards it. What would you give to remove it?" Cut to title. |
| 0:30–1:05 | Intro | Players, Paris 1858, consultation game, theme card (verified facts only). |
| 1:05–2:10 | 1.e4–5…dxe5 | Center fight; **Variation 1** after 3…Bg4: why Black's pin-and-trade plan costs time; development count rail introduced. |
| 2:10–3:20 | 6.Bc4–8…c6 | **Challenge 1** after 6…Nf6: "Find White's move that attacks b7 *and* eyes f7." Reveal 7.Qb3. Why 8.Nc3 (development) beats grabbing b7 — **Variation 2**: 8.Qxb7 Qb4+ trades queens and kills the attack. |
| 3:20–4:30 | 9.Bg5–11…Nbd7 | **Challenge 2** after 9…b5: "Can White ignore the attacked bishop?" Reveal 10.Nxb5!; material rail shows the investment; pin on d7 established. |
| 4:30–5:50 | 12.O-O-O–14…Qe6 | Castling animation; d-file pressure visualized; both rook captures on d7 explained separately; second rook arrives. |
| 5:50–7:15 | 15.Bxd7+–17.Rd8# | **Challenge 3** before 16.Qb8: six-second hold. Reveal queen sacrifice, forced capture, 17.Rd8# — hold the mating net; trace Bg5's protection of d8. |
| 7:15–8:30 | Lessons + outro | Three lessons over labeled stills: develop with threats · put rooks on files that matter · before sacrificing, calculate the acceptance. "How many of the three challenges did you solve?" Closing card. |

## 11. Sample narration

**Hook.** "Look at this position. White's rook would love to land on d8 — checkmate on the spot. One defender stands in the way: that knight on d7. In 1858, at the Paris opera, Paul Morphy found the most beautiful way imaginable to make it move. By the end of this video, you'll be able to find it too."

**On 12.O-O-O.** "Morphy castles — but queenside, and watch the rook, not the king. It lands on d1, straight down the open d-file, and at the end of that file sits Black's knight, pinned against his king by the bishop. Development, king safety, and an attack — one move does all three."

**Challenge 3 and finish.** "White wants d8 for the rook, but the knight on d7 guards it. Here's your last challenge: what's the strongest way to pull that knight off the d-file? Pause if you need more time." *(hold)* "Queen to b eight — check! The most expensive invitation in chess history. The knight must take, d7 empties, and the rook slides home. Rook to d8 — checkmate. And if the king takes the rook? Follow the diagonal: the bishop Morphy developed on move nine has been guarding d8 all along."

## 12. Implementation roadmap and testing

| Milestone | Deliverable | Exit test (run for real, results reported) |
|---|---|---|
| M1 Chess core | `btm analyze`: ingest → engine → features → moments → variations artifacts | Opera: 33 plies, 34 positions, mate recorded structurally; adversarial fixtures (illegal move, broken PGN, custom Black-to-move FEN, nested variations, multi-game file) each fail/pass correctly; engine cache hit on re-run. |
| M2 Grounded script | narrative + commentary + verifier; run stops at reviewable script | 100% ply coverage; injected lies (flipped side, invented quote, bogus evidence id, illegal PV, wrong restore square) are each caught by the verifier. |
| M3 Sound & time | TTS clips + timeline + SRT; audio-only preview | Measured clip samples = decoded WAV samples; every anchor resolves; challenge holds present; notation pronunciation spot-checked by ear. |
| M4 Picture | renderer + master: full Opera MP4 + subtitles + chapters + report | Full decode succeeds; every scene's exit board equals independent replay; castling/en-passant/promotion/mate frames inspected; cues within 1 frame of anchors; loudness within target; runtime 7–10 min. |
| M5 Generality | Second unrelated PGN (resignation/draw ending) through the identical command; resume + cache + docs | No code changes needed; interrupt-and-resume reuses engine+TTS caches; README reproduction commands verified from scratch. |

Test layers: unit (SAN/UCI round trips, castling both wings, en passant, underpromotion, forced-move detection, win-prob math, mate transitions, mirrored-perspective loss) · contract (every artifact validates against its schema; schema version pinned) · provider (fake LLM/TTS fixtures: refusal, bad JSON, timeout, budget exhausted; deterministic cached responses for reproducible e2e) · media (timeline overlap rejection, frame quantization, subtitle intervals, endpoint-image comparison) · e2e (Opera with pinned engine + cached providers, semantic assertions not pixel hashes).

## 13. Operating costs (estimate — requires approval before paid calls)

| Item | Volume (Opera, one clean pass) | Rate | Cost |
|---|---|---|---|
| LLM input (`claude-opus-5-5`) | ~70k tokens (analysis context + chapter calls + rewrites) | $4 / MTok | $0.28 |
| LLM output | ~12k tokens | $20 / MTok | $0.24 |
| TTS (edge-tts) | ~1,100 words | free | $0.00 |
| Stockfish + rendering | local CPU (~minutes) | — | $0.00 |
| **Total per clean pass** | | | **≈ $0.52** |

Three full attempts ≈ $1.60. Switching to `claude-sonnet-5-5` cuts LLM cost in half (≈$0.26/pass) if quality holds. A premium TTS voice would add roughly $0.10–$0.80 per pass depending on provider. The orchestrator estimates cost preflight, enforces a configurable `--max-usd` ceiling, records actual usage per stage in the manifest, and never makes a paid call in `--through storyboard` dry stages beyond the script itself. **Proposed ceiling for the pilot: $2.**

## 14. Extension points (vision preserved, nothing prebuilt)

| Future feature | Contract preserved in PoC |
|---|---|
| Parallel Universes (split screen) | Scenes already carry named board *lanes* with independent entry/exit positions and restore targets; a second simultaneous lane is a renderer feature, not a schema change. |
| Alex & Sam dual commentators | Every beat has a `speaker` field (PoC: one narrator); clips are per-beat; timeline is speaker-agnostic. |
| Beat the Grandmaster library | Challenges are first-class artifacts (question, hidden answer, hold, reveal) reusable outside the film. |
| Chess Detective | Evidence facts are position-scoped with stable ids, so "where did this weakness start" is a query over existing artifacts; rewind = scene whose entry position is an earlier `p_i`. |
| Visualize the Invisible | Visual events are typed overlays (arrow/highlight/label now; heatmap/mobility later) on the same event bus. |
| Evaluation reveal & graph | White-perspective eval series already in the analysis artifact; visibility is already a per-scene policy. |
| Time Machine | History lives in curated, cited fact files — a future index swaps in without changing the verifier's rule: no citation, no claim. |
| Shorts / thumbnails / website / publishing | All derive from existing artifacts (storyboard semantics, challenges, timeline, annotated PGN) — new composers, no pipeline changes. |
| Languages | Spoken text isolated in beats; analysis/storyboard language-free; per-language TTS + timeline recompile. |
| UI / API / DB / MCP | Pipeline is a pure library with JSON contracts; any interface wraps `pipeline.py`. |

## 15. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Fluent but false commentary | Typed claims + evidence ids + deterministic replay verification; curated-citation rule for history; bounded rewrites; human review checkpoint before render. |
| Engine verdicts shift with depth | Depth-22 recheck on featured moments; conservative wording for near-ties; mates handled structurally; depth recorded in artifacts. |
| Narration/board drift | Clip-boundary anchors, PCM sample master clock, single frame-quantization step, endpoint board comparisons, listening review of hook/castling/finale. |
| Wrong board after variation/special moves | Separate variation cursor with explicit restore target; replay tests; per-scene entry/exit snapshots compared to independent replay. |
| Script overruns 10 min | ~950–1,100-word budget enforced before synthesis; trims hit repetition and variation length first, never move coverage. |
| edge-tts voice quality/availability disappoints | Provider protocol makes a premium adapter a drop-in; audition the finale's three moves before full synthesis; clips cached so a voice swap re-synthesizes only. |
| Interrupted expensive runs | Per-ply engine checkpoints, per-clip TTS cache, atomic artifact writes, manifest-driven resume. |
| Machine-dependent output | Pinned fonts/pieces/encoder settings/engine identity; decode-and-inspect the actual master; licenses inventoried. |
| LLM cost creep | Preflight estimate, per-run ceiling, usage reconciliation in the report. |

## 16. Acceptance criteria (PoC)

1. **Input**: `fixtures/opera.pgn` and the same text piped to stdin yield identical game artifacts; a second unrelated PGN completes with zero code changes; malformed/illegal inputs fail with located errors.
2. **Chess**: all 33 Opera plies analyzed, animated, and substantively explained; 34 positions accounted for including the terminal mate; ≥2 verified variations, labeled, each returning to the exact parent position; every animated endpoint matches independent replay.
3. **Teaching**: three challenges with unspoiled prompts, 5–10 s holds, and explained reveals; 3–5 closing lessons; a beginner can answer why the d7 knight's removal enables Rd8#; no invented history, quotes, or clock data.
4. **Picture & sound**: standalone 1920×1080 30 fps H.264/yuv420p + 48 kHz AAC MP4, 7–10 min, full decode clean; visual cues within 1 frame of their audio anchors (spot-check ≤150 ms perceived); SRT ≤2 lines, synchronized, no spoilers before reveals; mix at −16 LUFS ±1, ≤−1 dBTP.
5. **Operation**: documented commands reproduce the run; interrupt → resume reuses engine and TTS caches; quality report lists every check with pass/warn/fail and a failed mandatory check blocks "ready" status; costs within the approved ceiling.

## 17. Decisions requiring approval

1. **Scope**: CLI-first PoC as bounded in §2 (deferrals included).
2. **LLM default**: Anthropic `claude-opus-5-5` (≈$0.52/pass) — or `claude-sonnet-5-5` (≈$0.26/pass) if you prefer cheaper iteration.
3. **TTS default**: free edge-tts for the pilot, voice audition before full synthesis; premium adapter later if the audition disappoints.
4. **Spend ceiling**: $2 for the Opera pilot (approving this design alone authorizes no paid calls).
5. **Assets**: Cburnett piece set (CC BY-SA, attributed) + OFL fonts.
6. **Python package/CLI name**: `btm` (folder stays `chess-videos`).
