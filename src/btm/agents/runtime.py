"""Bounded agent runtime (Phase 3).

A deterministic harness drives an LLM through a JSON-action protocol:
each turn the model answers with either

    {"action": "tool", "tool": "<name>", "args": {...}}
or  {"action": "final", "result": {... matching the requested schema ...}}

The harness executes tools through the shared ToolRegistry (which enforces the
tool and engine budgets), feeds results back, and validates the final result
against a Pydantic schema. Hard limits: rounds, wall-clock time, and the
caller-tracked spend cap. Every round is traced.
"""
from __future__ import annotations

import json
import re
import time
from typing import Type, TypeVar

from pydantic import BaseModel, ValidationError

from btm.agents.tools import ToolRegistry
from btm.config import AgentBudget
from btm.providers.llm import LLMError, LLMProvider

T = TypeVar("T", bound=BaseModel)

_PROTOCOL = """
RESPONSE PROTOCOL - respond with ONE JSON object and nothing else:
- To use a tool:   {"action": "tool", "tool": "<tool name>", "args": {...}}
- To finish:       {"action": "final", "result": { ... }}
The "result" object must match this JSON schema exactly:
{schema}

Investigate only as much as you need: finish as soon as your evidence is
sufficient. You have at most {rounds} responses in total.
"""


class AgentRunError(RuntimeError):
    pass


class AgentTrace(BaseModel):
    agent: str
    rounds: int = 0
    tool_calls: int = 0
    engine_searches: int = 0
    seconds: float = 0.0
    terminated: str = "final"   # final | rounds_exhausted | timeout | invalid
    events: list[dict] = []


def _extract_json(text: str) -> dict:
    """Parse the model's JSON action, tolerating code fences and prose."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in response")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("unbalanced JSON object in response")


def run_agent(
    agent_name: str,
    llm: LLMProvider,
    tools: ToolRegistry,
    budget: AgentBudget,
    system_persona: str,
    objective: str,
    response_model: Type[T],
    context: dict | None = None,
) -> tuple[T, AgentTrace]:
    """Drive one bounded investigation; returns the validated result + trace."""
    schema = json.dumps(response_model.model_json_schema(), indent=None)
    protocol = (_PROTOCOL.replace("{schema}", schema)
                .replace("{rounds}", str(budget.max_rounds)))
    system = system_persona.rstrip() + "\n\n" + tools.specs() + "\n" + protocol
    messages: list[dict] = [{"role": "user", "content": objective}]
    trace = AgentTrace(agent=agent_name)
    t0 = time.time()
    calls_before = tools.tool_calls
    searches_before = tools.engine_searches
    last_error = "no final answer produced"

    for round_no in range(1, budget.max_rounds + 1):
        if time.time() - t0 > budget.timeout_seconds:
            trace.terminated = "timeout"
            break
        trace.rounds = round_no
        ctx = dict(context or {}, _round=round_no, _agent=agent_name, _tools=tools,
                   _response_model=response_model, _messages=messages)
        text = llm.converse(f"agent:{agent_name}", system, messages, context=ctx)
        messages.append({"role": "assistant", "content": text})
        try:
            action = _extract_json(text)
        except (ValueError, json.JSONDecodeError) as exc:
            last_error = f"unparseable response: {exc}"
            trace.events.append({"round": round_no, "error": last_error})
            messages.append({"role": "user", "content":
                             f"Your response was not valid protocol JSON ({exc}). "
                             "Respond with exactly one JSON action object."})
            continue

        if action.get("action") == "final":
            try:
                result = response_model.model_validate(action.get("result"))
            except ValidationError as exc:
                last_error = f"final result failed schema validation: {exc}"
                trace.events.append({"round": round_no, "error": "schema validation failed"})
                messages.append({"role": "user", "content":
                                 f"Your final result failed validation:\n{exc}\n"
                                 "Send a corrected final action."})
                continue
            trace.tool_calls = tools.tool_calls - calls_before
            trace.engine_searches = tools.engine_searches - searches_before
            trace.seconds = round(time.time() - t0, 2)
            trace.events.append({"round": round_no, "final": True})
            return result, trace

        if action.get("action") == "tool":
            name = str(action.get("tool", ""))
            args = action.get("args") or {}
            result = tools.call(name, args if isinstance(args, dict) else {})
            trace.events.append({"round": round_no, "tool": name,
                                 "args": args, "ok": "error" not in result})
            payload = json.dumps(result, default=str)
            if len(payload) > 6000:
                payload = payload[:6000] + "... (truncated)"
            messages.append({"role": "user", "content": f"TOOL RESULT ({name}): {payload}"})
            continue

        last_error = f"unknown action {action.get('action')!r}"
        messages.append({"role": "user", "content":
                         'Unknown action. Use {"action":"tool",...} or {"action":"final",...}.'})

    if trace.terminated == "final":
        trace.terminated = "rounds_exhausted"
    trace.tool_calls = tools.tool_calls - calls_before
    trace.engine_searches = tools.engine_searches - searches_before
    trace.seconds = round(time.time() - t0, 2)
    raise AgentRunError(f"{agent_name}: {trace.terminated} after {trace.rounds} rounds ({last_error})")
