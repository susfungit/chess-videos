# Beyond the Move — Logical Agents

The production pipeline is organized as six logical agents. They are **roles,
not autonomous processes**: deterministic code where chess truth or timing is
involved, structured LLM calls where judgment and language are involved
(per the master spec §25, "structured LLM calls rather than independent
autonomous agents"). Each role has versioned, schema-validated inputs and
outputs (`src/btm/models/`, exported to `schemas/`).

| Agent | Kind | Code | Responsibilities |
|---|---|---|---|
| **Chess Coach** | deterministic + prompt context | `features/extract.py`, `moments/score.py`, `variations/select.py` | Extracts typed board evidence (incl. forks, skewers, discovered attacks, pins, defensive resources), scores every half-move's importance with configurable weights (`ImportanceConfig`), selects teachable challenges with verified acceptable answers and difficulty, and picks instructive variations. |
| **Storytelling** | LLM call (`narrative` task) | `editorial/narrative.py`, prompt in `editorial/prompts.py` | Reads the complete analysis and turns key moments into a theme, chapters, turning points, hook position, and 3–5 lessons (each tied to a concept and an illustrating position). Output: `NarrativeDoc`. |
| **Commentary** | LLM calls (`framing`, `chapter:*`, `rewrite_beat` tasks) | `editorial/commentary.py` | Writes narration beats with per-move pacing guidance from importance scores, clause-level visual cues, challenge questions (answer concealed), and typed claims for every factual statement. Output: `CommentaryDoc`. |
| **Video Director** | deterministic | `storyboard/plan.py` (`_DirectorContext`) | Turns verified beats into scenes: auto-selects one evidence-backed visualization for critical moves, sets animation pacing, controls evaluation visibility (always/selective/hidden), schedules the progressive evaluation graph and its spoiler-free summary reveal, labels variations by purpose (BETTER WAS / TEMPTING, BUT… / WHAT IF?), and plans challenge countdowns and reveals. Output: `StoryboardDoc`. |
| **Quality Review** | deterministic | `editorial/verify.py`, `quality/report.py` | Replays every claim, variation and scene against the board; enforces coverage, chronology, spoiler-free challenges, uniqueness language ("only move" requires engine-verified uniqueness), tactical keyword↔claim consistency, history citations, and word budget. Post-render: decode, drift, loudness, scene-endpoint and stream checks. |
| **Production Orchestrator** | deterministic | `pipeline.py`, `cli.py` | Stage ordering, artifact caching and receipts, writer lock, spend estimation and `--max-usd` enforcement, and routing verification failures back to the Commentary agent for bounded targeted rewrites (max 3 rounds + budget-trim rounds) before failing the run with a precise report. |

## Correction loop

`Quality Review → Orchestrator → Commentary` is the only feedback cycle:
failing checks name the offending beat; only that beat is regenerated, at most
`_MAX_REWRITE_ROUNDS` times; systemic failures (>⅓ of beats) abort instead of
burning budget. Doc-level budget failures trigger trim rewrites of the longest
beats only.

## Prompts

All prompt text lives in `editorial/prompts.py` (builder functions over
verified data only), versioned via `PROMPT_VERSION` and recorded in every
`CommentaryDoc`. Prompts never receive unverified material: evidence ids,
engine lines, curated historical facts, and importance classes only.
