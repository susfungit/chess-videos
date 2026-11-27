"""LLM provider protocol. Adapters produce schema-validated Pydantic objects."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, Type, TypeVar

from pydantic import BaseModel

from btm.config import LLMConfig

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """Provider failure after retries: refusal, invalid output, or transport."""


@dataclass
class LLMUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    by_task: dict = field(default_factory=dict)

    def add(self, task: str, input_tokens: int, output_tokens: int, cost: float) -> None:
        self.calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cost_usd += cost
        t = self.by_task.setdefault(task, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
        t["calls"] += 1
        t["input_tokens"] += input_tokens
        t["output_tokens"] += output_tokens
        t["cost_usd"] = round(t["cost_usd"] + cost, 6)


class LLMProvider(Protocol):
    usage: LLMUsage

    def generate(
        self,
        task: str,
        system: str,
        user: str,
        response_model: Type[T],
        context: dict | None = None,
    ) -> T:
        """Return a validated instance of response_model.

        `context` carries the structured data the prompt was rendered from;
        real providers ignore it, the fake provider uses it to synthesize
        deterministic responses for tests.
        """
        ...

    def converse(
        self,
        task: str,
        system: str,
        messages: list[dict],
        context: dict | None = None,
    ) -> str:
        """One conversational turn: full message history in, assistant text out.
        Used by the Phase 3 agent runtime's tool loop."""
        ...


def get_llm_provider(cfg: LLMConfig) -> LLMProvider:
    if cfg.provider == "anthropic":
        from btm.providers.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider(cfg)
    if cfg.provider == "fake":
        from btm.providers.llm.fake import FakeLLMProvider

        return FakeLLMProvider(cfg)
    raise ValueError(f"unknown LLM provider: {cfg.provider}")
