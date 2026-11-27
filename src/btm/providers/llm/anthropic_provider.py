"""Anthropic adapter: structured outputs via messages.parse()."""
from __future__ import annotations

from typing import Type, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from btm.config import LLMConfig
from btm.providers.llm.base import LLMError, LLMUsage

T = TypeVar("T", bound=BaseModel)

# USD per million tokens (input, output). Used for cost accounting against the
# run's spend cap; update when the rate card changes.
_PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


class AnthropicProvider:
    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg
        self.client = anthropic.Anthropic()  # credentials from the environment
        self.usage = LLMUsage()

    def converse(self, task: str, system: str, messages: list[dict],
                 context: dict | None = None) -> str:
        try:
            response = self.client.messages.create(
                model=self.cfg.model,
                max_tokens=self.cfg.max_output_tokens,
                system=system,
                messages=messages,
            )
        except anthropic.APIStatusError as exc:
            raise LLMError(f"{task}: API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"{task}: connection error: {exc}") from exc
        in_tok, out_tok = response.usage.input_tokens, response.usage.output_tokens
        price_in, price_out = _PRICES.get(self.cfg.model, (10.0, 50.0))
        self.usage.add(task, in_tok, out_tok, in_tok * price_in / 1e6 + out_tok * price_out / 1e6)
        if response.stop_reason == "refusal":
            raise LLMError(f"{task}: model refused ({getattr(response, 'stop_details', None)})")
        return "".join(b.text for b in response.content if b.type == "text")

    def generate(
        self,
        task: str,
        system: str,
        user: str,
        response_model: Type[T],
        context: dict | None = None,
    ) -> T:
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                response = self.client.messages.parse(
                    model=self.cfg.model,
                    max_tokens=self.cfg.max_output_tokens,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                    output_format=response_model,
                )
            except anthropic.APIStatusError as exc:
                raise LLMError(f"{task}: API error {exc.status_code}: {exc.message}") from exc
            except anthropic.APIConnectionError as exc:
                raise LLMError(f"{task}: connection error: {exc}") from exc

            in_tok = response.usage.input_tokens
            out_tok = response.usage.output_tokens
            price_in, price_out = _PRICES.get(self.cfg.model, (10.0, 50.0))
            cost = in_tok * price_in / 1e6 + out_tok * price_out / 1e6
            self.usage.add(task, in_tok, out_tok, cost)

            if response.stop_reason == "refusal":
                detail = getattr(response, "stop_details", None)
                raise LLMError(f"{task}: model refused ({detail})")
            if response.stop_reason == "max_tokens":
                raise LLMError(f"{task}: output truncated at {self.cfg.max_output_tokens} tokens")

            try:
                parsed = response.parsed_output
                if parsed is None:
                    raise ValueError("no parsed output")
                return parsed
            except (ValidationError, ValueError) as exc:
                last_error = exc
                user = (
                    user
                    + f"\n\nYour previous response failed validation: {exc}. "
                    "Return JSON matching the schema exactly."
                )
        raise LLMError(f"{task}: invalid structured output after retry: {last_error}")
