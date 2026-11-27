"""Production configuration: defaults, presets, and validation."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Optional

from pydantic import Field

from btm.models.base import StrictModel


class EngineConfig(StrictModel):
    path: str = "stockfish"
    depth: int = 18
    recheck_depth: int = 22
    multipv: int = 3
    threads: int = 1
    hash_mb: int = 128


class ClassificationThresholds(StrictModel):
    """Win-probability loss bands, in percentage points (mover perspective)."""

    excellent: float = 2.0
    good: float = 8.0
    inaccuracy: float = 15.0
    mistake: float = 25.0
    # >= mistake upper bound -> blunder


class ImportanceConfig(StrictModel):
    """Configurable weights and thresholds for critical-moment scoring."""

    weight_swing: float = 0.30
    weight_forcing: float = 0.20
    weight_separation: float = 0.15
    weight_theme: float = 0.15
    weight_transform: float = 0.10
    weight_difficulty: float = 0.10
    key_moment_floor: float = 0.0       # 0 = take the top-N regardless of score
    key_moment_count: int = 8
    overlay_floor: float = 0.45         # auto-visualize plies at/above this score
    slow_pace_floor: float = 0.60       # slower piece animation at/above this score
    challenge_easy_gap: float = 20.0    # win-prob gap thresholds for difficulty
    challenge_hard_gap: float = 8.0
    acceptable_answer_tolerance: float = 1.0  # win-prob points from best


class LLMConfig(StrictModel):
    provider: Literal["anthropic", "fake"] = "anthropic"
    model: str = "claude-opus-5-5"
    max_output_tokens: int = 16000


class TTSConfig(StrictModel):
    provider: Literal["edge", "fake"] = "edge"
    voice: str = "en-US-AndrewNeural"
    rate: str = "+0%"
    # Per-speaker voices (Phase 3 dual commentary). "narrator" falls back to
    # `voice`; unknown speakers fall back to the narrator voice.
    speaker_voices: dict[str, str] = Field(default_factory=lambda: {
        "alex": "en-US-GuyNeural",
        "sam": "en-US-AriaNeural",
    })

    def voice_for(self, speaker: str) -> str:
        if speaker in ("", "narrator"):
            return self.voice
        return self.speaker_voices.get(speaker, self.voice)


class AgentBudget(StrictModel):
    """Bounds for one agentic investigation (Phase 3)."""

    max_rounds: int = 6            # LLM round-trips (tool call or final answer each)
    max_tool_calls: int = 12
    max_engine_searches: int = 8
    engine_depth: int = 16
    timeout_seconds: float = 300.0


class Phase3Config(StrictModel):
    """Signature features. Everything defaults OFF so Phase 1/2 productions
    are byte-for-byte unaffected unless explicitly enabled."""

    parallel_universes: bool = False
    max_parallel_universe_scenes: int = 2
    parallel_actual_plies: int = 2     # actual-game moves previewed on the left board
    dual_commentators: bool = False
    max_discussions: int = 2
    max_discussion_rounds: int = 2     # investigate -> review cycles per position
    chess_detective: bool = False
    max_investigations: int = 1
    variation_explorer: bool = False
    advanced_visualizations: bool = False
    cinematic_transitions: bool = False
    agent_budget: AgentBudget = Field(default_factory=AgentBudget)
    max_agent_usd: float = 0.5         # cap for ALL Phase 3 agent LLM calls combined

    @property
    def any_agents(self) -> bool:
        return self.dual_commentators or self.chess_detective or self.variation_explorer


class VideoConfig(StrictModel):
    width: int = 1920
    height: int = 1080
    fps: int = 30
    crf: int = 18


class ProductionConfig(StrictModel):
    audience: Literal["beginner", "intermediate", "advanced", "expert", "entertainment"] = "intermediate"
    style: Literal["educational", "storytelling", "cinematic", "sports", "documentary"] = "educational"
    detail: Literal["concise", "standard", "comprehensive"] = "standard"
    target_minutes: Optional[float] = None  # None = automatic (7-10 min guideline)
    word_budget: int = 1100
    challenge_count: int = 3
    variation_count: int = 2
    theme: str = ""  # editorial theme hint; empty = let the narrative pass choose
    evaluation_visibility: Literal["always", "selective", "hidden"] = "selective"
    music: bool = False
    language: str = "en"
    challenge_hold_seconds: float = 6.0
    phase3: Phase3Config = Field(default_factory=Phase3Config)
    engine: EngineConfig = Field(default_factory=EngineConfig)
    thresholds: ClassificationThresholds = Field(default_factory=ClassificationThresholds)
    importance: ImportanceConfig = Field(default_factory=ImportanceConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)
    video: VideoConfig = Field(default_factory=VideoConfig)
    max_usd: float = 2.0
    historical_facts_path: Optional[str] = None  # curated, citable facts for this game


def load_config(preset_path: Optional[Path] = None, overrides: Optional[dict] = None) -> ProductionConfig:
    data: dict = {}
    if preset_path is not None:
        data = json.loads(Path(preset_path).read_text())
    if overrides:
        data.update({k: v for k, v in overrides.items() if v is not None})
    return ProductionConfig.model_validate(data)
