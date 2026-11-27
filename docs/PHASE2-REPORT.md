# Beyond the Move — Phase 2 Implementation Report

Branch: `phase-2` (baseline: `main`, the working Phase 1 pipeline).
Date: 2026-11-27.

## Step 1 — Phase 1 review

Verified before any Phase 2 work: 44 tests passing; two READY productions on
disk (Opera Game 7.7 min, Sindarov–Gukesh WCC 2026 g3 9.8 min — two different
PGNs through the identical command); playable MP4s with clean decode, 0.00 s
A/V drift, verified scene endpoints, 100 % move coverage.

Defects found and resolved in this phase:
- `reveal_eval` events carried no data and `evaluation_visibility` was never
  enforced → both are now real features (Steps 6–7).
- Variation move cues could in principle replay out of order → planner already
  fixed on main; verifier now also warns on out-of-order cue indices.
- Concurrent producers could corrupt a run directory → per-run writer lock
  (added on this branch's baseline work).

## Features implemented

| Step | Delivered |
|---|---|
| 2. Critical moments | Configurable `ImportanceConfig` (six signal weights, key-moment count/floor, overlay/pacing thresholds). New signals: initiative changes hands, tactical-pattern forcing content, pawn-structure transformation, missed-opportunity difficulty. Reasons stored per signal per ply. Importance now drives narration word budgets (per-ply pacing classes in the chapter prompt), animation pace, and auto-visualization. |
| 3. Visualization framework | Deterministic tactical pattern detection with witness squares: forks, skewers, discovered attacks, defensive resources (plus Phase 1's pins, hanging pieces, attacks, king exposure, pawn/file facts). All geometric relationships are marked `geometric: true` to distinguish from legal captures. The Video Director auto-selects at most ONE evidence-backed overlay per critical move (priority fork > mate threat > pin > skewer > discovery > hanging > open-file > attack), anchored to the narration clause and cleared at beat end — board stays clean. Storyboard schema extended with typed events (`eval_bar`, `graph`, `show_position`, arrow `role`, move `pace`, scene `transition`). |
| 4. Beat the Grandmaster | Challenges now carry engine-verified `acceptable_uci/san` (all moves within a configurable tolerance of best), difficulty grading (easy/medium/hard from candidate separation + motif), configurable countdown (`challenge_hold_seconds`), and type selection including only-defense. Scene shows difficulty in the label chip, hides the eval graph during the question, reveals answer + evaluation afterwards. The verifier rejects "only move" language unless the engine verified uniqueness (forced, only_move tag, or a single acceptable answer). |
| 5. Variations | Purpose-labelled presentation: BETTER WAS (green path), TEMPTING, BUT… (refuted bait), WHAT IF? (teaching) — explicit text labels, never color alone. End-of-line evaluation contrast ("line: X · game: Y") revealed per visibility policy; seamless restore unchanged and still replay-verified. Split-screen Parallel Universes remains schema-ready (lanes) but unimplemented, per spec. |
| 6. Evaluation timeline | Reusable rail component: white-perspective win-probability series from the actual Stockfish analysis (mate scores saturate correctly), revealed progressively only up to the move just played (no future spoilers), current point marked; full timeline with swing emphasis (≥15 wp segments in amber) and key-moment dots in the closing summary and outro. |
| 7. Selective reveal | `evaluation_visibility`: `always` (persistent eval bar + per-move updates), `selective` (reveals only after challenge answers and variations), `hidden` (nothing except the spoiler-free summary timeline). Decided by the Video Director per scene. |
| 8. Educational summary | Lessons are structured (`text`, `concept`, `ply_index`) with backward-compatible coercion from Phase 1 strings. The summary scene jumps the board to each lesson's illustrating position (`show_position`, replay-verified), overlays the lesson card, and shows the complete evaluation timeline. |
| 9. Agents | Documented in `AGENTS.md` (roles ↔ modules ↔ prompts ↔ schemas, correction loop). Coach gained tactics + challenge grading; Storyteller produces structured lessons and turning points; Commentary gets per-ply pacing guidance; Director owns visualization/pacing/visibility/graph policy; Quality Review gained tactical keyword↔claim checks and the uniqueness guard; Orchestrator unchanged (bounded rewrite routing, systemic-failure bail, spend caps) plus cached-script fast path and writer lock. Prompt version bumped to `p2`; recorded in every CommentaryDoc. |
| 10. Production quality | Brand mark, scene fade-ins, slower eased animation for critical moves (importance ≥ threshold), eval bar/graph integrated into the rail without crowding (move list 11 rows + graph strip), labels with difficulty, caption band unchanged (phone-readable). |
| 11. Testing | 16 new tests (60 total, all passing): tactical pattern detection on constructed positions (incl. negative case), configurable weights, challenge metadata (acceptable answers, difficulty, hold), the three visibility modes, variation labels, progressive-graph scene policy, spoiler-free hidden mode, lesson coercion, uniqueness-language rejection, fork-keyword claim enforcement, graph/eval-bar/fade composition smoke. Fake LLM/TTS providers and cached artifacts throughout — no paid calls in tests. |

## Files created / modified

Created: `AGENTS.md`, `docs/PHASE2-REPORT.md`, `src/btm/export_schemas.py`,
`schemas/btm-0.1/*.schema.json` (14 contracts), `tests/test_phase2.py`,
`presets/long-game.json`.
Modified: `config.py` (ImportanceConfig, challenge hold), `models/chess_docs.py`
(tactic evidence types, Challenge metadata), `models/content_docs.py` (Lesson,
new claim types), `models/media_docs.py` (new event types),
`features/extract.py` (tactics), `moments/score.py` (weights/signals/challenge
grading), `editorial/prompts.py` (p2: pacing classes, lesson structure),
`editorial/commentary.py`, `editorial/verify.py` (new claims, tactical
keywords, uniqueness guard), `storyboard/plan.py` (Director context, policies,
labels, summary positions), `media/board.py` (graph, eval bar, brand, fade),
`media/render.py` (new event handling, pacing, graph state), `pipeline.py`,
`cli.py`, `quality/outputs.py`, `providers/llm/fake.py`, `README.md`.

## Architectural decisions

- The Video Director stays deterministic: visualization and reveal decisions
  derive from verified evidence + importance scores, so no new paid calls and
  no new hallucination surface. LLM cues remain welcome and take precedence
  (auto-overlay only fills gaps on critical moves).
- Evidence-derived overlays reference only machine-verified relationships;
  geometric vs. legal is explicit in the evidence params.
- Lessons schema is backward compatible, so Phase 1 scripts replay unchanged.
- Split-screen remains deferred; the lane model already supports it.

## Test results

`pytest`: **60 passed, 1 skipped** (skip = challenge-leak e2e on a game with no
challenges; the leak detector has its own unit test). Fake-provider end-to-end
film renders READY with all Phase 2 visuals (decode clean, 0.00 s drift,
10/10 scene endpoints, 100 % coverage) — frame inspection confirmed brand
mark, progressive graph, eval reveal chip, eval bar, clean board.

## Costs

Implementation and testing: **$0.00** (fake providers and cached artifacts).

Demonstration videos (Step 12, user-approved): the planned "$0 reuse" of the
Phase 1 Opera script did not survive Phase 2's own configuration change - the
script cache key included the whole config, so adding `ImportanceConfig`
invalidated it and the first demo run regenerated the script with the p2
prompts and failed verification on beat-shape defects: **$0.72 spent** on that
attempt. Three fixes followed: the cache key now covers only script-relevant
inputs, failed documents are repaired from disk instead of regenerated, and
repair mode permits many small targeted rewrites. The repaired p2 Opera script
then passed for **$0.11** more, and the film rendered READY.

The second demo (Sindarov-Gukesh, user-approved) generated a fresh p2 script
that passed verification first time: **$0.62**, film READY (10.2 min, 73
beats, 120/120 moves, 18/18 scene boards verified).

Phase 2 incremental total: **$1.46**. Project total: **≈ $4.23**.

## Step 12 outcome

Both demonstration videos rendered READY with every Phase 2 feature active
and no game-specific code:
- `productions/opera-phase2/output/final_video.mp4` - 7.6 min, Opera Game.
- `productions/sindarov-phase2/output/final_video.mp4` - 10.2 min,
  Sindarov-Gukesh WCC 2026 game 3 (120 half-moves, unfinished result,
  user-supplied PGN).

## Known limitations / remaining defects

- Phase 1 scripts rendered with Phase 2 visuals don't exploit the new p2
  prompt features (lesson positions default to none → summary shows cards over
  the final position; LLM-authored overlay cues remain sparse — the Director's
  auto-overlays compensate on critical moves).
- Evaluation-bar motion is stepped, not animated between values.
- Challenge "predict the next move" type not selected by the heuristic yet
  (schema supports it).
- Verifier cannot catch a *mis-ordered-but-legal* narration/board pairing
  inside a variation beyond its order warning.

## Phase 3 readiness

Lanes (split screen), speaker fields (dual commentators), stable evidence ids
(Chess Detective), typed overlay events (heatmaps/strategic maps), challenge
library artifacts, and chapter/timeline semantics (Shorts) are all in place;
Phase 3 adds composers and prompts, not schema rewrites.
