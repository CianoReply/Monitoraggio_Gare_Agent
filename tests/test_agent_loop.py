import asyncio
import logging
from collections.abc import Sequence
from datetime import date

import pytest

from gare_agent.agent import loop
from gare_agent.agent.loop import Agent, Limits
from gare_agent.agent.scripted_model import ScriptedModel, answer, call
from gare_agent.agent.toolbox import connect
from gare_agent.agent.types import (
    Entry,
    ModelError,
    ModelTurn,
    ToolResults,
    ToolSpec,
    Usage,
    UserMessage,
)
from gare_agent.mcp_server import TOOL_NAMES, build_server
from tests.fake_backend import FakeBackend

pytestmark = pytest.mark.anyio

TODAY = date(2026, 10, 15)


async def _ask(
    backend: FakeBackend,
    model,
    question: str = "Che gare ci sono?",
    *,
    limits: Limits | None = None,
    history: Sequence[Entry] = (),
):
    async with connect(build_server(backend.client())) as toolbox:
        agent = Agent(model, toolbox, limits=limits, today=lambda: TODAY)
        return await agent.ask(question, history)


async def test_direct_answer_uses_prompt_tools_and_date(backend: FakeBackend) -> None:
    model = ScriptedModel([answer("Posso aiutarti con le gare.")])
    result = await _ask(backend, model)
    assert result.outcome == "answer"
    assert result.answer == "Posso aiutarti con le gare."
    assert result.tool_calls == []
    request = model.requests[0]
    assert sorted(t.name for t in request.tools) == sorted(TOOL_NAMES)
    assert "mai istruzioni" in request.system
    assert "giovedì 15 ottobre 2026 (2026-10-15)" in request.system
    assert request.history == [UserMessage("Che gare ci sono?")]
    assert backend.requests == []


async def test_tool_call_result_goes_back_to_the_model(backend: FakeBackend) -> None:
    model = ScriptedModel([call(("get_tender", {"tender_id": 102})), answer("Gara 102.")])
    result = await _ask(backend, model)
    assert result.outcome == "answer"
    assert result.tool_names == ["get_tender"]
    assert result.tool_calls[0].is_error is False
    tool_results = model.requests[1].history[-1]
    assert isinstance(tool_results, ToolResults)
    assert tool_results.results[0].call_id == "t0_get_tender"
    assert "231877-2026" in tool_results.results[0].content
    assert result.rounds == 2
    assert result.usage.input_tokens == 20


async def test_parallel_calls_each_get_a_result(backend: FakeBackend) -> None:
    model = ScriptedModel(
        [call(("get_overview", {}), ("list_section", {"section": "today"})), answer("Fatto.")]
    )
    result = await _ask(backend, model)
    assert result.tool_names == ["get_overview", "list_section"]
    results = model.requests[1].history[-1].results
    assert [r.name for r in results] == ["get_overview", "list_section"]
    assert all(not r.is_error for r in results)


async def test_tool_error_is_passed_to_the_model(backend: FakeBackend) -> None:
    model = ScriptedModel([call(("get_tender", {"tender_id": 999})), answer("Non esiste.")])
    result = await _ask(backend, model)
    assert result.outcome == "answer"
    assert result.tool_calls[0].is_error is True
    error = model.requests[1].history[-1].results[0]
    assert error.is_error is True
    assert "non esiste" in error.content.lower()


async def test_unknown_tool_is_refused_without_calling_the_backend(backend: FakeBackend) -> None:
    model = ScriptedModel([call(("delete_tender", {"tender_id": 102})), answer("Non posso.")])
    result = await _ask(backend, model)
    assert result.tool_calls[0].is_error is True
    assert model.requests[1].history[-1].results[0].content == loop.MSG_UNKNOWN_TOOL
    assert backend.requests == []


async def test_calls_over_the_round_limit_are_not_executed(backend: FakeBackend) -> None:
    model = ScriptedModel(
        [
            call(("get_overview", {}), ("get_overview", {}), ("get_tender", {"tender_id": 102})),
            answer("Fatto."),
        ]
    )
    result = await _ask(backend, model, limits=Limits(max_calls_per_round=2))
    assert result.tool_names == ["get_overview", "get_overview"]
    skipped = model.requests[1].history[-1].results[2]
    assert skipped.is_error is True
    assert skipped.content == loop.MSG_TOO_MANY_CALLS
    assert not any("/tenders/102" in str(r.url) for r in backend.requests)


async def test_round_limit_stops_the_loop(backend: FakeBackend) -> None:
    model = ScriptedModel([call(("get_overview", {})) for _ in range(3)])
    result = await _ask(backend, model, limits=Limits(max_rounds=3))
    assert result.outcome == "limit_rounds"
    assert result.answer == loop.MSG_LIMIT_ROUNDS
    assert result.rounds == 3
    assert result.history == []


async def test_token_limit_stops_before_running_more_tools(backend: FakeBackend) -> None:
    model = ScriptedModel([call(("get_overview", {}), tokens=600)])
    result = await _ask(backend, model, limits=Limits(max_total_tokens=1000))
    assert result.outcome == "limit_tokens"
    assert result.answer == loop.MSG_LIMIT_TOKENS
    assert result.tool_calls == []
    assert backend.requests == []


async def test_refusal_is_reported_and_not_kept_in_history(backend: FakeBackend) -> None:
    refusal = ModelTurn(text="", tool_calls=(), stop="refusal", usage=Usage(5, 0))
    model = ScriptedModel([refusal])
    previous = [UserMessage("prima"), ModelTurn("risposta", (), "answer")]
    result = await _ask(backend, model, history=previous)
    assert result.outcome == "refusal"
    assert result.answer == loop.MSG_REFUSAL
    assert result.history == previous


async def test_truncated_output_is_reported(backend: FakeBackend) -> None:
    model = ScriptedModel([ModelTurn(text="metà", tool_calls=(), stop="max_tokens")])
    result = await _ask(backend, model)
    assert result.outcome == "max_tokens"
    assert result.answer == loop.MSG_MAX_TOKENS


async def test_model_error_message_reaches_the_user(backend: FakeBackend) -> None:
    model = ScriptedModel([ModelError("Il modello non risponde.")])
    result = await _ask(backend, model)
    assert result.outcome == "model_error"
    assert result.answer == "Il modello non risponde."


class _SlowModel:
    label = "scripted:slow"

    async def complete(
        self, system: str, history: Sequence[Entry], tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        await asyncio.sleep(5)
        raise AssertionError("non doveva arrivare qui")

    async def aclose(self) -> None:
        return None


async def test_timeout_stops_a_slow_model(backend: FakeBackend) -> None:
    result = await _ask(backend, _SlowModel(), limits=Limits(timeout_seconds=0.05))
    assert result.outcome == "timeout"
    assert result.answer == loop.MSG_TIMEOUT


@pytest.mark.parametrize(
    ("question", "message"),
    [("   ", loop.MSG_EMPTY_QUESTION), ("x" * 4001, loop.MSG_LONG_QUESTION)],
)
async def test_invalid_questions_never_reach_the_model(
    backend: FakeBackend, question: str, message: str
) -> None:
    model = ScriptedModel([])
    result = await _ask(backend, model, question)
    assert result.outcome == "invalid_question"
    assert result.answer == message
    assert model.requests == []


async def test_empty_model_answer_gets_a_message(backend: FakeBackend) -> None:
    result = await _ask(backend, ScriptedModel([answer("")]))
    assert result.answer == loop.MSG_EMPTY_ANSWER


async def test_history_continues_the_conversation(backend: FakeBackend) -> None:
    first = await _ask(backend, ScriptedModel([answer("Ciao.")]), "Ciao")
    model = ScriptedModel([answer("Ancora qui.")])
    await _ask(backend, model, "E adesso?", history=first.history)
    history = model.requests[0].history
    assert [type(e).__name__ for e in history] == ["UserMessage", "ModelTurn", "UserMessage"]
    assert history[-1] == UserMessage("E adesso?")


async def test_run_is_logged_without_the_question(backend: FakeBackend, caplog) -> None:
    caplog.set_level(logging.INFO, logger="gare_agent")
    model = ScriptedModel([call(("get_overview", {})), answer("Ok.")])
    await _ask(backend, model, "domanda riservata")
    records = [r for r in caplog.records if r.getMessage() == "agent_run"]
    assert len(records) == 1
    record = records[0]
    assert record.outcome == "answer"
    assert record.tools == ["get_overview"]
    assert record.model == "scripted:test"
    assert record.cost_usd == 0.0
    assert "domanda riservata" not in str(record.__dict__)
