from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from typing import Literal

from gare_agent.agent.grounding import NO_TOOLS_FEEDBACK, check_answer
from gare_agent.agent.pricing import estimate_cost_usd
from gare_agent.agent.prompt import PROMPT_VERSION, system_prompt
from gare_agent.agent.tables import (
    MAX_TABLE_ROWS,
    PAGED_TOOL,
    TABLE_TOOLS,
    ResultTable,
    has_table_note,
    last_tables,
    parse_rows,
    strip_table_note,
    with_table_note,
    without_table_notes,
)
from gare_agent.agent.toolbox import Toolbox
from gare_agent.agent.trace import NullSink, Trace, Tracer, TraceSink, digest
from gare_agent.agent.types import (
    Entry,
    Feedback,
    ModelAdapter,
    ModelError,
    ModelTurn,
    ToolCall,
    ToolResult,
    ToolResults,
    Usage,
    UserMessage,
)
from gare_agent.logging_setup import current_trace
from gare_agent.text import ROME
from gare_agent.tools import BACKEND_NOTICE_TOOLS, USER_NOTICES, USER_NOTICES_KEY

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
    "ungrounded",
]

MAX_QUESTION_CHARS = 4000
MAX_TRACED_NAME = 100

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
MSG_UNGROUNDED = (
    "Non riesco a darti una risposta affidabile: la bozza citava dati che non risultano "
    "dalle fonti di Radar Gare IT. Prova a riformulare la domanda o a indicare la gara "
    "che ti interessa."
)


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
    trace_id: str = ""
    conversation_id: str = ""
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    guards: list[str] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    rounds: int = 0
    elapsed_ms: int = 0
    history: list[Entry] = field(default_factory=list)
    tables: list[ResultTable] = field(default_factory=list)

    @property
    def cost_usd(self) -> float | None:
        return estimate_cost_usd(self.model, self.usage)

    @property
    def tool_names(self) -> list[str]:
        return [c.name for c in self.tool_calls]


def rome_today() -> date:
    return datetime.now(ROME).date()


def _elapsed_ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


class Agent:
    def __init__(
        self,
        model: ModelAdapter,
        toolbox: Toolbox,
        *,
        limits: Limits | None = None,
        today: Callable[[], date] = rome_today,
        prompt_version: str = PROMPT_VERSION,
        tracer: Tracer | None = None,
        grounding: bool = True,
    ) -> None:
        self._model = model
        self._toolbox = toolbox
        self._limits = limits or Limits()
        self._today = today
        self._prompt_version = prompt_version
        self._tracer = tracer or Tracer(NullSink())
        self._grounding = grounding
        self._allowed = {spec.name for spec in toolbox.specs}

    @property
    def model_label(self) -> str:
        return self._model.label

    @property
    def prompt_version(self) -> str:
        return self._prompt_version

    async def warm_up(self) -> dict[str, int] | None:
        warm = getattr(self._model, "warm_up", None)
        if warm is None:
            return None
        started = time.perf_counter()
        system = system_prompt(self._today(), self._prompt_version)
        metrics = await warm(system, self._toolbox.specs)
        logger.info(
            "agent_warm_up",
            extra={"model": self._model.label, "elapsed_ms": _elapsed_ms(started)},
        )
        return metrics

    async def ask(
        self,
        question: str,
        history: Sequence[Entry] = (),
        *,
        conversation_id: str | None = None,
        listener: TraceSink | None = None,
    ) -> AgentResult:
        started = time.perf_counter()
        trace = self._tracer.start(conversation_id, listener)
        token = current_trace.set(trace.trace_id)
        try:
            return await self._ask(question, history, trace, started)
        except asyncio.CancelledError:
            trace.emit("run_cancelled", elapsed_ms=_elapsed_ms(started))
            logger.info("agent_run_cancelled", extra={"elapsed_ms": _elapsed_ms(started)})
            raise
        finally:
            current_trace.reset(token)

    async def _ask(
        self, question: str, history: Sequence[Entry], trace: Trace, started: float
    ) -> AgentResult:
        result = AgentResult(
            answer="",
            outcome="answer",
            model=self._model.label,
            prompt_version=self._prompt_version,
            trace_id=trace.trace_id,
            conversation_id=trace.conversation_id,
            history=list(history),
        )
        question = (question or "").strip()
        trace.emit(
            "run_started",
            model=result.model,
            prompt_version=result.prompt_version,
            grounding=self._grounding,
            question=question,
            history_entries=len(history),
            tools=sorted(self._allowed),
            limits=asdict(self._limits),
        )
        if not question or len(question) > MAX_QUESTION_CHARS:
            self._guard(result, trace, "invalid_question", 0, chars=len(question))
            result.outcome = "invalid_question"
            result.answer = MSG_EMPTY_QUESTION if not question else MSG_LONG_QUESTION
            return self._finish(result, trace, started)
        entries: list[Entry] = [*without_table_notes(history), UserMessage(question)]
        try:
            async with asyncio.timeout(self._limits.timeout_seconds):
                await self._run(entries, result, trace)
            if result.history is entries:
                result.history = [*history, *entries[len(history) :]]
        except TimeoutError:
            self._guard(result, trace, "timeout", result.rounds)
            result.outcome = "timeout"
            result.answer = MSG_TIMEOUT
        except ModelError as exc:
            result.outcome = "model_error"
            result.answer = exc.message
        return self._finish(result, trace, started)

    async def _run(self, entries: list[Entry], result: AgentResult, trace: Trace) -> None:
        system = system_prompt(self._today(), self._prompt_version)
        specs = self._toolbox.specs
        nudged_text: str | None = None
        start = len(entries)
        for round_index in range(1, self._limits.max_rounds + 1):
            turn = await self._complete(system, entries, specs, result, trace, round_index)
            if turn.stop == "refusal":
                self._guard(result, trace, "refusal", round_index)
                result.outcome = "refusal"
                result.answer = MSG_REFUSAL
                return
            if turn.stop == "max_tokens":
                self._guard(result, trace, "max_tokens", round_index)
                result.outcome = "max_tokens"
                result.answer = MSG_MAX_TOKENS
                return
            entries.append(turn)
            if turn.tool_calls:
                if self._over_budget(result, trace, round_index):
                    return
                entries.append(ToolResults(await self._execute(turn, result, trace, round_index)))
                continue
            feedback = self._review(turn, entries, result, trace, round_index)
            if feedback is None:
                text = turn.text
                if nudged_text is not None and not result.tool_calls:
                    text = nudged_text
                    trace.emit("nudge_confirmed", round=round_index, answer=text)
                if text and has_table_note(text):
                    text = strip_table_note(text)
                    trace.emit("table_note_removed", round=round_index)
                result.answer = _with_notices(text or MSG_EMPTY_ANSWER, entries[start:], trace)
                if result.tool_calls:
                    result.tables = await self._tables(entries[start:], trace, round_index)
                result.history = entries
                return
            if result.outcome == "ungrounded" or self._over_budget(result, trace, round_index):
                return
            if feedback == NO_TOOLS_FEEDBACK:
                nudged_text = turn.text
            entries.append(Feedback(feedback))
            trace.emit("feedback", round=round_index, feedback=feedback)
        self._guard(result, trace, "limit_rounds", self._limits.max_rounds)
        result.outcome = "limit_rounds"
        result.answer = MSG_LIMIT_ROUNDS

    async def _complete(
        self,
        system: str,
        entries: list[Entry],
        specs: list,
        result: AgentResult,
        trace: Trace,
        round_index: int,
    ) -> ModelTurn:
        trace.emit("model_request", round=round_index, entries=len(entries))
        started = time.perf_counter()
        try:
            turn = await self._model.complete(system, entries, specs)
        except ModelError as exc:
            trace.emit(
                "model_error",
                round=round_index,
                message=exc.message,
                elapsed_ms=_elapsed_ms(started),
            )
            raise
        result.rounds += 1
        result.usage.add(turn.usage)
        if turn.thinking:
            trace.emit("model_thinking", round=round_index, thinking=turn.thinking)
        trace.emit(
            "model_response",
            round=round_index,
            stop=turn.stop,
            text=turn.text,
            tool_calls=[
                {"call_id": c.id, "name": c.name[:MAX_TRACED_NAME], "arguments": c.arguments}
                for c in turn.tool_calls
            ],
            usage=asdict(turn.usage),
            elapsed_ms=_elapsed_ms(started),
            **({"metrics": turn.metrics} if turn.metrics else {}),
        )
        return turn

    def _review(
        self,
        turn: ModelTurn,
        entries: list[Entry],
        result: AgentResult,
        trace: Trace,
        round_index: int,
    ) -> str | None:
        if not self._grounding:
            return None
        report = check_answer(turn.text, entries)
        trace.emit(
            "grounding_check",
            round=round_index,
            passed=report.ok,
            used_tools=report.used_tools,
            cited=report.cited.as_dict(),
            unknown=report.unknown.as_dict(),
        )
        if not report.ok:
            if "grounding_retry" in result.guards:
                self._guard(
                    result, trace, "ungrounded", round_index, unknown=report.unknown.as_dict()
                )
                result.outcome = "ungrounded"
                result.answer = MSG_UNGROUNDED
                return ""
            self._guard(
                result, trace, "grounding_retry", round_index, unknown=report.unknown.as_dict()
            )
            return report.feedback()
        if not report.used_tools and "no_tools_nudge" not in result.guards:
            self._guard(result, trace, "no_tools_nudge", round_index)
            return NO_TOOLS_FEEDBACK
        return None

    async def _tables(
        self, entries: Sequence[Entry], trace: Trace, round_index: int
    ) -> list[ResultTable]:
        tables = last_tables(entries)
        for table in tables:
            if table.tool == PAGED_TOOL:
                await self._more_pages(table, trace, round_index)
            del table.rows[MAX_TABLE_ROWS:]
        if tables:
            trace.emit(
                "result_tables",
                round=round_index,
                tables=[
                    {"call_id": t.call_id, "tool": t.tool, "total": t.total, "rows": len(t.rows)}
                    for t in tables
                ],
            )
        return tables

    async def _more_pages(self, table: ResultTable, trace: Trace, round_index: int) -> None:
        wanted = min(table.total, MAX_TABLE_ROWS)
        page = table.page + 1
        while len(table.rows) < wanted and page <= table.pages:
            started = time.perf_counter()
            tool_result = await self._toolbox.call(
                f"{table.call_id}-p{page}", PAGED_TOOL, table.arguments | {"page": page}
            )
            parsed = None if tool_result.is_error else parse_rows(tool_result.content)
            trace.emit(
                "table_page",
                round=round_index,
                call_id=table.call_id,
                page=page,
                rows=len(parsed[0]) if parsed else 0,
                is_error=parsed is None,
                elapsed_ms=_elapsed_ms(started),
            )
            if not parsed or not parsed[0]:
                return
            known = {row.id for row in table.rows}
            table.rows.extend(row for row in parsed[0] if row.id not in known)
            page += 1

    def _over_budget(self, result: AgentResult, trace: Trace, round_index: int) -> bool:
        if result.usage.total <= self._limits.max_total_tokens:
            return False
        self._guard(result, trace, "limit_tokens", round_index, total_tokens=result.usage.total)
        result.outcome = "limit_tokens"
        result.answer = MSG_LIMIT_TOKENS
        return True

    async def _execute(
        self, turn: ModelTurn, result: AgentResult, trace: Trace, round_index: int
    ) -> tuple[ToolResult, ...]:
        allowed_calls = turn.tool_calls[: self._limits.max_calls_per_round]
        extra_calls = turn.tool_calls[self._limits.max_calls_per_round :]
        outcomes = await asyncio.gather(
            *(self._call(c, result, trace, round_index) for c in allowed_calls)
        )
        for call, (tool_result, elapsed_ms) in zip(allowed_calls, outcomes, strict=True):
            result.tool_calls.append(
                ToolCallRecord(call.name, dict(call.arguments), tool_result.is_error, elapsed_ms)
            )
        skipped = []
        if extra_calls:
            self._guard(
                result,
                trace,
                "too_many_calls",
                round_index,
                skipped=[c.name[:MAX_TRACED_NAME] for c in extra_calls],
            )
        for call in extra_calls:
            self._trace_call(trace, round_index, call)
            tool_result = ToolResult(call.id, call.name, MSG_TOO_MANY_CALLS, is_error=True)
            self._trace_result(trace, round_index, tool_result, 0, executed=False)
            skipped.append(tool_result)
        return tuple(r for r, _ in outcomes) + tuple(skipped)

    async def _call(
        self, call: ToolCall, result: AgentResult, trace: Trace, round_index: int
    ) -> tuple[ToolResult, int]:
        started = time.perf_counter()
        self._trace_call(trace, round_index, call)
        if call.name not in self._allowed:
            name = call.name[:MAX_TRACED_NAME]
            self._guard(result, trace, "unknown_tool", round_index, tool=name)
            logger.warning("unknown_tool_requested", extra={"tool": name})
            tool_result = ToolResult(call.id, call.name, MSG_UNKNOWN_TOOL, is_error=True)
            executed = False
        else:
            tool_result = await self._toolbox.call(call.id, call.name, call.arguments)
            if call.name in TABLE_TOOLS and not tool_result.is_error:
                tool_result = replace(tool_result, content=with_table_note(tool_result.content))
            executed = True
        elapsed_ms = _elapsed_ms(started)
        self._trace_result(trace, round_index, tool_result, elapsed_ms, executed=executed)
        return tool_result, elapsed_ms

    @staticmethod
    def _trace_call(trace: Trace, round_index: int, call: ToolCall) -> None:
        trace.emit(
            "tool_call",
            round=round_index,
            call_id=call.id,
            name=call.name[:MAX_TRACED_NAME],
            arguments=call.arguments,
        )

    @staticmethod
    def _trace_result(
        trace: Trace, round_index: int, tool_result: ToolResult, elapsed_ms: int, *, executed: bool
    ) -> None:
        trace.emit(
            "tool_result",
            round=round_index,
            call_id=tool_result.call_id,
            name=tool_result.name[:MAX_TRACED_NAME],
            executed=executed,
            is_error=tool_result.is_error,
            chars=len(tool_result.content),
            sha256=digest(tool_result.content),
            content=tool_result.content,
            elapsed_ms=elapsed_ms,
        )

    @staticmethod
    def _guard(
        result: AgentResult, trace: Trace, kind: str, round_index: int, **detail: object
    ) -> None:
        result.guards.append(kind)
        trace.emit("guard", kind=kind, round=round_index, **detail)

    def _finish(self, result: AgentResult, trace: Trace, started: float) -> AgentResult:
        result.elapsed_ms = _elapsed_ms(started)
        summary = {
            "model": result.model,
            "prompt_version": result.prompt_version,
            "outcome": result.outcome,
            "rounds": result.rounds,
            "tools": result.tool_names,
            "guards": result.guards,
            "input_tokens": result.usage.input_tokens,
            "output_tokens": result.usage.output_tokens,
            "cache_read_tokens": result.usage.cache_read_tokens,
            "cost_usd": result.cost_usd,
            "elapsed_ms": result.elapsed_ms,
        }
        trace.emit("run_finished", answer=result.answer, **summary)
        logger.info("agent_run", extra=summary | {"trace_ok": not trace.write_failed})
        return result


def _user_notices(entries: Sequence[Entry]) -> list[str]:
    notices: list[str] = []
    for entry in entries:
        if not isinstance(entry, ToolResults):
            continue
        for tool_result in entry.results:
            if tool_result.is_error:
                continue
            try:
                body = json.loads(tool_result.content)
            except ValueError:
                continue
            values = body.get(USER_NOTICES_KEY) if isinstance(body, dict) else None
            from_backend = tool_result.name in BACKEND_NOTICE_TOOLS
            for value in values if isinstance(values, list) else ():
                if not isinstance(value, str) or value in notices:
                    continue
                if value in USER_NOTICES or (from_backend and value.strip()):
                    notices.append(value)
    return notices


def _with_notices(text: str, entries: Sequence[Entry], trace: Trace) -> str:
    missing = [n for n in _user_notices(entries) if n not in text]
    if not missing:
        return text
    trace.emit("user_notice", notices=missing)
    return "\n\n".join([text, *missing])
