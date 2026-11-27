# Beyond the Move — Phase 3 Implementation Report

Branch: `phase-3` (baseline `main` = `0c0e485`, Phases 1–2). Date: 2026-11-27.

## Executive summary

Phase 3 turns the educational pipeline into the signature experience: a
split-screen **Parallel Universes** presentation with provably independent
boards; **Alex and Sam**, two tool-using commentator agents whose bounded,
evidence-based collaboration becomes natural dual-voice dialogue; a **Chess
Detective** that investigates *why* a game went wrong and stages the answer as
a rewind scene; a **Variation Explorer** that curates which lines a film
shows; 20 shared structured chess tools with budgets and full execution
traces; and cinematic polish (fades, signature chime, speaker tags,
king-danger heatmaps, maneuver routes). Every feature is independently
configurable and OFF by default — a Phase 1/2 production is unchanged.
All implementation and testing so far used the fake provider and cached
artifacts: **$0.00 of Phase 3 paid usage at the time of writing**.

## Existing components reused

Engine session + cache, evidence extraction, importance scoring, variation
selection and replay validation, the beat/claim/verifier machinery, the
storyboard planner and deterministic renderer, clause-level TTS with
content-addressed caching, the timeline compiler (sample-accurate), the
quality gate, run manifests/locks/spend caps, and the fake-provider test
harness. No second rendering system, no new agent framework: the existing
single-shot LLM provider grew one `converse` method and a 150-line
deterministic loop harness.

## New components

| Component | Files |
|---|---|
| Shared agent tools (20, budgeted, traced) | `src/btm/agents/tools.py` |
| Bounded agent runtime (JSON-action loop) | `src/btm/agents/runtime.py` |
| Personas (independent prompts) | `src/btm/agents/personas.py` |
| Orchestration: collaboration, detective, explorer, traces, spend guard | `src/btm/agents/orchestrate.py` |
| Phase 3 contracts (findings, discussions, investigations, proposals, traces) | `src/btm/models/agent_docs.py` (+ exported schemas) |
| Parallel Universes composer + renderer split mode | `media/board.py` (`compose_split`), `media/render.py` |
| Discussion / detective / parallel scenes + validation | `storyboard/plan.py` |
| Dialogue + detective narration prompts | `editorial/prompts.py` |
| Dual-voice synthesis, speaker pauses, speaker-tagged subtitles | `media/speech.py`, `media/timeline.py`, `media/board.py` |
| Heatmap / route overlays, purple Detective identity, chime | `media/board.py`, `media/mix.py` |
| Config: `Phase3Config`, `AgentBudget`, per-speaker voices, demo preset | `config.py`, `presets/phase3-demo.json` |

## Architecture (Phase 3 additions)

```mermaid
flowchart LR
  CH[Chess stages] --> EXP[Variation Explorer]
  EXP --> COLL[Alex and Sam collaboration]
  COLL --> DET[Chess Detective]
  subgraph Agents["Bounded agent runtime + shared tools"]
    EXP; COLL; DET
  end
  TOOLS[(ToolRegistry: 20 tools, budgets, traces)] --- Agents
  SF[(Stockfish, cached)] --- TOOLS
  DET --> SCRIPT[Script: chapters + dialogue + detective narration]
  COLL --> SCRIPT
  EXP --> SCRIPT
  SCRIPT --> VER{Claim verifier}
  VER --> SB[Director: scenes incl. parallel/discussion/detective]
  SB --> MEDIA[Dual-voice TTS, timeline, split renderer, master]
```

### Sequence: dual-commentator collaboration

```mermaid
sequenceDiagram
  participant O as Orchestrator
  participant A as Alex (agent loop)
  participant S as Sam (agent loop)
  participant T as ToolRegistry
  O->>A: position brief + objective
  loop bounded rounds
    A->>T: tool call (candidates, validate_variation, ...)
    T-->>A: structured result (budgeted, traced)
  end
  A-->>O: CommentatorFinding (validated lines only)
  O->>S: same brief
  S-->>O: CommentatorFinding
  O->>A: Sam's finding - review
  A-->>O: CommentatorReview
  O->>S: Alex's finding - review
  S-->>O: CommentatorReview
  O->>O: deterministic resolution (engine findings, unresolved kept visible)
  O->>Commentary: Discussion -> natural dialogue beats (alex/sam voices)
```

### Sequence: Chess Detective investigation

```mermaid
sequenceDiagram
  participant O as Orchestrator
  participant D as Detective (agent loop)
  participant T as ToolRegistry
  O->>D: objective ("why did Black collapse around move N?")
  loop bounded
    D->>T: get_position_history / compare_positions / analyze_candidate_move
    T-->>D: verified results
  end
  D-->>O: InvestigationDoc (causes vs contributing vs speculative + limitations)
  O->>O: sanitize (plies in range, validated alternatives only)
  O->>Commentary: narration beats
  O->>Director: rewind scene (verified positions only) -> back to the present
```

### Sequence: Parallel Universes scene

```mermaid
sequenceDiagram
  participant Dir as Director
  participant V as Validator
  participant R as Renderer
  Dir->>Dir: variation marked split_screen + feature enabled + under max
  Dir->>V: parallel scene (left=actual plies, right=line, restore)
  V->>V: left board MUST equal the actual game; both lanes legal; exit==entry
  V-->>R: validated storyboard
  R->>R: split_start - two COPY boards; real game state frozen
  R->>R: synchronized moves left/right, labels, material, focus
  R->>R: split_end - copies discarded, game continues exactly where it was
```

### Sequence: agent tool execution

```mermaid
sequenceDiagram
  participant Agent
  participant RT as Runtime
  participant T as ToolRegistry
  Agent->>RT: {"action":"tool","tool":"validate_variation","args":{...}}
  RT->>T: call(name, args)
  T->>T: budget check, input validation
  T-->>RT: JSON result (or structured error)
  RT-->>Agent: TOOL RESULT (truncated if huge)
  Note over RT: every round traced; rounds/timeout enforced
  Agent->>RT: {"action":"final","result":{...}}
  RT->>RT: Pydantic validation (retry round on failure)
```

### Sequence: quality validation and correction (unchanged loop, new checks)

```mermaid
sequenceDiagram
  participant V as Verifier
  participant O as Orchestrator
  participant C as Commentary
  V->>V: + discussion/detective shape, speakers, anchors, SAN allowances
  V->>V: + parallel scene left-board-equals-game check
  V-->>O: failures name the beat
  O->>C: targeted rewrite (bounded)
  O->>V: re-verify; doc-level failures stop the run
```

### Sequence: complete Phase 3 production

```mermaid
sequenceDiagram
  actor U as User
  participant P as Pipeline
  U->>P: btm produce --preset phase3-demo --through video
  P->>P: ingest, engine, evidence, moments, variations (cached)
  P->>P: agents (explorer -> collaboration -> detective) under max_agent_usd
  P->>P: narrative + chapters + dialogue + detective narration -> verify
  P->>P: Director scenes (parallel/discussion/detective/graph/reveals)
  P->>P: dual-voice TTS -> timeline -> split-capable render -> master
  P-->>U: MP4 + subtitles + chapters + traces + quality report
```

## Agent context management (Step 17)

Agents receive a selective brief (position, six recent moves, candidates,
importance reasons, objective) — never the whole analysis — and pull more via
tools on demand. Tool results over 6 KB are truncated. Engine results are
content-cached across agents and runs; traces record rounds, tool calls,
engine searches, tokens and cost per agent. Budgets stop growth with game
length (`AgentBudget`: rounds, tool calls, engine searches, timeout; plus the
combined `max_agent_usd`).

## Testing

Phase 1/2 suites unchanged (60 tests). New `tests/test_phase3.py` (15 tests):
tool validation/trace/budgets (tool + engine), geometric labelling, runtime
recovery from protocol garbage, round exhaustion, collaboration structure
(validated lines, sourced observations, transparent disagreement), detective
sanitization, explorer legality enforcement (illegal proposal -> automatic
selection kept), split-board state independence (real game provably
untouched), parallel validator rejection of a non-actual left-board move,
feature-flag defaults, voice mapping. End-to-end fake-provider production
(`productions/smoke-p3`): 15 scenes including 2 parallel, 2 discussions,
1 detective; quality gate READY; 0.00 s drift; frame inspection confirmed the
split layout, commentator arrows, speaker tags and prefixed subtitles.

Final: **75 passed, 1 skipped** across the complete suite (Phases 1-3), plus two READY demonstration films produced end-to-end on the real providers.

## Demonstration videos (Step 22, user-approved)

| Film | Result | Signature content |
|---|---|---|
| Opera Game (`productions/opera-phase3/`) | READY, 10.4 min, 0.00 s drift, 25/25 scene boards verified, 100 % coverage | 2 Alex/Sam discussions (plies 24, 30), Chess Detective at ply 11, 3 categorized challenges, eval timeline, dual voices; Parallel Universes scenes added in the final re-render via the Director promotion rule |
| Byrne-Fischer 1956 (`productions/byrne-fischer-phase3/`) | READY, 12.2 min, 0.00 s drift, 22/22 verified, 100 % of 82 moves, loudness -16.3 LUFS / -1.0 dBTP | Discussion at ply 33 (17...Be6!!) where Alex challenged Sam's evaluation WITH TOOL EVIDENCE (extended the line, exposed a mid-exchange snapshot, reported the unexplained gap honestly); Detective independently identified 11.Bg5 (ply 20) as immediate cause, confidence low; coverage repair regenerated one chapter for the 20-ply forced sequence at $0.10 |

Real-run hardening that came out of the demos: lean generation schemas (the
API rejects over-complex response schemas), chapter-level coverage repair,
provider-error tolerance in collaboration loops, agent-stage receipts (no
re-billing), Director split-screen promotion when the explorer marks nothing,
loudnorm TP headroom for AAC overshoot.

## Costs

Implementation + local testing: **$0.00** (fake providers, cached artifacts).
Demonstrations: Opera $0.96 (agents $0.51 + script $0.45) + Byrne-Fischer
$1.33 (agents $0.62 + script $0.71 incl. one failed coverage attempt) =
**$2.29**, inside the approved ~$2-2.5 estimate and the per-run $2 caps.
Project lifetime API total: **≈ $6.52**.

## Known limitations

- Parallel Universes previews up to `parallel_actual_plies` (default 2) real
  moves on the left board; those moves are then re-narrated on the main board
  (brief recap duplication by design, to avoid spoiler-heavy long previews).
- Discussion scenes show both commentators' first-move arrows only; deeper
  line playback inside discussion scenes is not yet staged.
- The Detective's rewind uses position jumps with labels rather than a bespoke
  reverse-animation effect.
- Advanced visualizations currently shipped: king-danger heatmap + maneuver
  routes + the Phase 2 overlay set; mobility maps and defensive-network
  diagrams exist as tools (agents can cite them) but have no dedicated visual.
- Narrative "signature moment selection" is heuristic (key moments) rather
  than LLM-chosen placements.

## Phase 4 readiness

Multi-speaker beats, per-speaker clips and caching, scene regeneration,
feature flags, agent traces and the tool registry are all in place for a
production UI, batch runs, localization (voices per language per speaker) and
Shorts composition. MCP exposure of `ToolRegistry` is a thin wrapper away, as
designed.
