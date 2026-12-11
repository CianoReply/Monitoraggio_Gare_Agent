from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from gare_agent.agent.pricing import estimate_cost_usd
from gare_agent.agent.prompt import PROMPT_VERSION, system_prompt
from gare_agent.agent.toolbox import Toolbox
from gare_agent.agent.types import (
    Entry,
    ModelAdapter,
    ModelError,
    ModelTurn,
    ToolCall,
    ToolResult,
    ToolResults,
    Usage,
    UserMessage,
)
from gare_agent.text import ROME

logger = logging.getLogger(__name__)

Outcome = Literal[
    "answer",
    "refusal",
    "max_tokens",
    "limit_rounds",
    "limit_tokens",
    "timeout",
    "model_error",
    "invalid_question",
]

MAX_QUESTION_CHARS = 4000

MSG_EMPTY_QUESTION = "Scrivi una domanda sulle gare."
MSG_LONG_QUESTION = f"La domanda è troppo lunga: massimo {MAX_QUESTION_CHARS} caratteri."
MSG_EMPTY_ANSWER = "Il modello non ha prodotto una risposta. Riprova."
MSG_REFUSAL = (
    "Il modello non ha risposto a questa richiesta per motivi di sicurezza. "
    "Prova a riformulare la domanda."
)
MSG_MAX_TOKENS = (
    "La risposta è stata interrotta perché troppo lunga. Prova a chiedere meno gare alla volta."
)
MSG_LIMIT_ROUNDS = (
    "Non sono riuscito a completare la risposta entro il numero massimo di passaggi. "
    "Prova a rendere la domanda più specifica."
)
MSG_LIMIT_TOKENS = (
    "La domanda richiede troppi dati per essere elaborata in una volta. "
    "Prova a restringerla, per esempio per periodo, ente o importo."
)
MSG_TIMEOUT = "La risposta sta richiedendo troppo tempo. Riprova tra poco o restringi la domanda."
MSG_UNKNOWN_TOOL = "Strumento non disponibile. Usa solo gli strumenti elencati."
MSG_TOO_MANY_CALLS = "Troppe chiamate nello stesso passaggio: questa non è stata eseguita."


@dataclass(frozen=True)
class Limits:
    max_rounds: int = 8
    max_calls_per_round: int = 6
    max_total_tokens: int = 400_000
    timeout_seconds: float = 180.0


@dataclass(frozen=True)
class ToolCallRecord:
    name: str
    arguments: dict
    is_error: bool
    elapsed_ms: int


@dataclass
class AgentResult:
    answer: str
    outcome: Outcome
    model: str
    prompt_version: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    rounds: int = 0
    elapsed_ms: int = 0
    history: list[Entry] = field(default_factory=list)

    @property
    def cost_usd(self) -> float | None:
        return estimate_cost_usd(self.model, self.usage)

    @property
    def tool_names(self) -> list[str]:
        return [c.name for c in self.tool_calls]


def rome_today() -> date:
    return datetime.now(ROME).date()


class Agent:
    def __init__(
        self,
        model: ModelAdapter,
        toolbox: Toolbox,
        *,
        limits: Limits | None = None,
        today: Callable[[], date] = rome_today,
        prompt_version: str = PROMPT_VERSION,
    ) -> None:
        self._model = model
        self._toolbox = toolbox
        self._limits = limits or Limits()
        self._today = today
        self._prompt_version = prompt_version
        self._allowed = {spec.name for spec in toolbox.specs}

    async def ask(self, question: str, history: Sequence[Entry] = ()) -> AgentResult:
        started = time.perf_counter()
        result = AgentResult(
            answer="",
            outcome="answer",
            model=self._model.label,
            prompt_version=self._prompt_version,
            history=list(history),
        )
        question = (question or "").strip()
        if not question or len(question) > MAX_QUESTION_CHARS:
            result.outcome = "invalid_question"
            result.answer = MSG_EMPTY_QUESTION if not question else MSG_LONG_QUESTION
            return self._finish(result, started)
        entries: list[Entry] = [*history, UserMessage(question)]
        try:
            async with asyncio.timeout(self._limits.timeout_seconds):
                await self._run(entries, result)
        except TimeoutError:
            result.outcome = "timeout"
            result.answer = MSG_TIMEOUT
        except ModelError as exc:
            result.outcome = "model_error"
            result.answer = exc.message
        return self._finish(result, started)

    async def _run(self, entries: list[Entry], result: AgentResult) -> None:
        system = system_prompt(self._today(), self._prompt_version)
        specs = self._toolbox.specs
        for _ in range(self._limits.max_rounds):
            turn = await self._model.complete(system, entries, specs)
            result.rounds += 1
            result.usage.add(turn.usage)
            if turn.stop == "refusal":
                result.outcome = "refusal"
                result.answer = MSG_REFUSAL
                return
            if turn.stop == "max_tokens":
                result.outcome = "max_tokens"
                result.answer = MSG_MAX_TOKENS
                return
            entries.append(turn)
            if not turn.tool_calls:
                result.answer = turn.text or MSG_EMPTY_ANSWER
                result.history = entries
                return
            if result.usage.total > self._limits.max_total_tokens:
                result.outcome = "limit_tokens"
                result.answer = MSG_LIMIT_TOKENS
                return
            entries.append(ToolResults(await self._execute(turn, result)))
        result.outcome = "limit_rounds"
        result.answer = MSG_LIMIT_ROUNDS

    async def _execute(self, turn: ModelTurn, result: AgentResult) -> tuple[ToolResult, ...]:
        allowed_calls = turn.tool_calls[: self._limits.max_calls_per_round]
        extra_calls = turn.tool_calls[self._limits.max_calls_per_round :]
        outcomes = await asyncio.gather(*(self._call(c) for c in allowed_calls))
        for call, (tool_result, elapsed_ms) in zip(allowed_calls, outcomes, strict=True):
            result.tool_calls.append(
                ToolCallRecord(call.name, dict(call.arguments), tool_result.is_error, elapsed_ms)
            )
        skipped = [ToolResult(c.id, c.name, MSG_TOO_MANY_CALLS, is_error=True) for c in extra_calls]
        return tuple(r for r, _ in outcomes) + tuple(skipped)

    async def _call(self, call: ToolCall) -> tuple[ToolResult, int]:
        started = time.perf_counter()
        if call.name not in self._allowed:
            logger.warning("unknown_tool_requested", extra={"tool": call.name[:100]})
            tool_result = ToolResult(call.id, call.name, MSG_UNKNOWN_TOOL, is_error=True)
        else:
            tool_result = await self._toolbox.call(call.id, call.name, call.arguments)
        return tool_result, round((time.perf_counter() - started) * 1000)

    def _finish(self, result: AgentResult, started: float) -> AgentResult:
        result.elapsed_ms = round((time.perf_counter() - started) * 1000)
        logger.info(
            "agent_run",
            extra={
                "model": result.model,
                "prompt_version": result.prompt_version,
                "outcome": result.outcome,
                "rounds": result.rounds,
                "tools": result.tool_names,
                "input_tokens": result.usage.input_tokens,
                "output_tokens": result.usage.output_tokens,
                "cache_read_tokens": result.usage.cache_read_tokens,
                "cost_usd": result.cost_usd,
                "elapsed_ms": result.elapsed_ms,
            },
        )
        return result
