import asyncio
import json
import logging
from collections.abc import Sequence
from datetime import date

import httpx
import pytest

from gare_agent import tools
from gare_agent.agent import loop, tables
from gare_agent.agent.loop import Agent, Limits
from gare_agent.agent.scripted_model import ScriptedModel, answer, call
from gare_agent.agent.toolbox import connect
from gare_agent.agent.trace import MemorySink, Tracer
from gare_agent.agent.types import (
    Entry,
    Feedback,
    ModelError,
    ModelTurn,
    ToolResults,
    ToolSpec,
    Usage,
    UserMessage,
)
from gare_agent.mcp_server import TOOL_NAMES, build_server
from tests.fake_backend import FakeBackend, contract_example, download_example, error

pytestmark = pytest.mark.anyio

TODAY = date(2026, 10, 15)


async def _ask(
    backend: FakeBackend,
    model,
    question: str = "Che gare ci sono?",
    *,
    limits: Limits | None = None,
    history: Sequence[Entry] = (),
    grounding: bool = True,
    tracer: Tracer | None = None,
):
    async with connect(build_server(backend.client())) as toolbox:
        agent = Agent(
            model, toolbox, limits=limits, today=lambda: TODAY, grounding=grounding, tracer=tracer
        )
        return await agent.ask(question, history)


async def test_direct_answer_uses_prompt_tools_and_date(backend: FakeBackend) -> None:
    model = ScriptedModel([answer("Posso aiutarti con le gare.")])
    result = await _ask(backend, model, grounding=False)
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
    result = await _ask(backend, ScriptedModel([answer(""), answer("")]))
    assert result.answer == loop.MSG_EMPTY_ANSWER


async def test_history_continues_the_conversation(backend: FakeBackend) -> None:
    first_model = ScriptedModel([call(("get_overview", {})), answer("Ciao.")])
    first = await _ask(backend, first_model, "Ciao")
    model = ScriptedModel([answer("Ancora qui.")])
    second = await _ask(backend, model, "E adesso?", history=first.history)
    history = model.requests[0].history
    assert [type(e).__name__ for e in history] == [
        "UserMessage",
        "ModelTurn",
        "ToolResults",
        "ModelTurn",
        "UserMessage",
    ]
    assert history[-1] == UserMessage("E adesso?")
    assert second.answer == "Ancora qui."
    assert second.guards == []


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


async def test_every_step_is_traced_in_order(backend: FakeBackend) -> None:
    sink = MemorySink()
    model = ScriptedModel(
        [
            call(("get_tender", {"tender_id": 102}), ("get_overview", {})),
            answer("La gara 231877-2026 (id 102) è aperta."),
        ]
    )
    result = await _ask(backend, model, "Com'è la gara 102?", tracer=Tracer(sink))
    events = sink.events
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert {e["trace_id"] for e in events} == {result.trace_id}
    names = [e["event"] for e in events]
    assert names[:3] == ["run_started", "model_request", "model_response"]
    assert names[-4:] == ["model_request", "model_response", "grounding_check", "run_finished"]
    assert events[0]["question"] == "Com'è la gara 102?"
    calls = [e for e in events if e["event"] == "tool_call"]
    results = [e for e in events if e["event"] == "tool_result"]
    requested = [c["call_id"] for c in events[2]["tool_calls"]]
    assert sorted(c["call_id"] for c in calls) == sorted(requested)
    assert sorted(r["call_id"] for r in results) == sorted(requested)
    tender = next(r for r in results if r["name"] == "get_tender")
    assert "231877-2026" in tender["content"]
    assert tender["chars"] == len(tender["content"])
    assert tender["is_error"] is False
    assert events[-2]["passed"] is True
    finished = events[-1]
    assert finished["outcome"] == "answer"
    assert finished["answer"] == result.answer
    assert finished["tools"] == ["get_tender", "get_overview"]


async def test_model_thinking_is_traced_before_the_response(backend: FakeBackend) -> None:
    sink = MemorySink()
    turn = ModelTurn(
        text="Posso aiutarti con le gare.",
        tool_calls=(),
        stop="answer",
        usage=Usage(1, 1),
        thinking="La domanda è generica.",
    )
    await _ask(backend, ScriptedModel([turn]), grounding=False, tracer=Tracer(sink))
    names = [e["event"] for e in sink.events]
    assert names[:4] == ["run_started", "model_request", "model_thinking", "model_response"]
    assert sink.events[2]["thinking"] == "La domanda è generica."


async def test_no_thinking_event_without_thinking(backend: FakeBackend) -> None:
    sink = MemorySink()
    await _ask(backend, ScriptedModel([answer("Ciao.")]), grounding=False, tracer=Tracer(sink))
    assert "model_thinking" not in [e["event"] for e in sink.events]


async def test_cancelled_run_is_traced(backend: FakeBackend) -> None:
    sink = MemorySink()
    started = asyncio.Event()

    class SlowModel(ScriptedModel):
        async def complete(self, system, history, tools):
            started.set()
            await asyncio.sleep(60)
            raise AssertionError("non doveva arrivare qui")

    async with connect(build_server(backend.client())) as toolbox:
        agent = Agent(SlowModel([]), toolbox, today=lambda: TODAY, tracer=Tracer(sink))
        task = asyncio.create_task(agent.ask("Che gare ci sono?"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert sink.events[-1]["event"] == "run_cancelled"


async def test_listener_receives_the_live_events(backend: FakeBackend) -> None:
    sink = MemorySink()
    listener = MemorySink()
    async with connect(build_server(backend.client())) as toolbox:
        agent = Agent(
            ScriptedModel([answer("Ciao.")]),
            toolbox,
            today=lambda: TODAY,
            tracer=Tracer(sink, content="redacted"),
            grounding=False,
        )
        await agent.ask("Ciao", listener=listener)
    assert [e["event"] for e in listener.events] == [e["event"] for e in sink.events]
    assert listener.events[0]["question"] == "Ciao"
    assert sink.events[0]["question"] != "Ciao"


async def test_chat_turns_share_the_conversation_id(backend: FakeBackend) -> None:
    sink = MemorySink()
    async with connect(build_server(backend.client())) as toolbox:
        agent = Agent(
            ScriptedModel([answer("Ciao."), answer("Ciao."), answer("Sì."), answer("Sì.")]),
            toolbox,
            today=lambda: TODAY,
            tracer=Tracer(sink),
        )
        first = await agent.ask("Ciao", conversation_id="conv-1")
        second = await agent.ask("Ci sei?", first.history, conversation_id="conv-1")
    assert first.trace_id != second.trace_id
    assert {e["conversation_id"] for e in sink.events} == {"conv-1"}
    assert first.conversation_id == "conv-1"


async def test_rejected_calls_are_traced_as_guards(backend: FakeBackend) -> None:
    sink = MemorySink()
    model = ScriptedModel(
        [
            call(("delete_tender", {}), ("get_overview", {}), ("get_overview", {})),
            answer("Fatto."),
        ]
    )
    result = await _ask(backend, model, limits=Limits(max_calls_per_round=2), tracer=Tracer(sink))
    guards = [e for e in sink.events if e["event"] == "guard"]
    assert [g["kind"] for g in guards] == ["unknown_tool", "too_many_calls"]
    assert result.guards == ["unknown_tool", "too_many_calls"]
    results = [e for e in sink.events if e["event"] == "tool_result"]
    assert len(results) == 3
    assert [r["executed"] for r in results if r["is_error"]] == [False, False]


async def test_invented_tender_gets_one_correction(backend: FakeBackend) -> None:
    sink = MemorySink()
    model = ScriptedModel(
        [
            call(("get_tender", {"tender_id": 102})),
            answer("C'è anche la gara 999999-2026."),
            answer("La gara 231877-2026 è l'unica che ho trovato."),
        ]
    )
    result = await _ask(backend, model, tracer=Tracer(sink))
    assert result.outcome == "answer"
    assert result.answer == "La gara 231877-2026 è l'unica che ho trovato."
    assert result.guards == ["grounding_retry"]
    feedback = model.requests[2].history[-1]
    assert isinstance(feedback, Feedback)
    assert "999999-2026" in feedback.text
    checks = [e for e in sink.events if e["event"] == "grounding_check"]
    assert [c["passed"] for c in checks] == [False, True]
    assert checks[0]["unknown"]["publication_numbers"] == ["999999-2026"]
    assert any(e["event"] == "feedback" for e in sink.events)


async def test_repeated_invention_is_never_shown(backend: FakeBackend) -> None:
    model = ScriptedModel(
        [
            call(("get_tender", {"tender_id": 102})),
            answer("Gara 999999-2026."),
            answer("Confermo: gara 999999-2026."),
        ]
    )
    history = [UserMessage("prima"), ModelTurn("ok", (), "answer")]
    result = await _ask(backend, model, history=history)
    assert result.outcome == "ungrounded"
    assert result.answer == loop.MSG_UNGROUNDED
    assert "999999" not in result.answer
    assert result.guards == ["grounding_retry", "ungrounded"]
    assert result.history == history


async def test_answer_without_tools_is_sent_back_once(backend: FakeBackend) -> None:
    model = ScriptedModel(
        [
            answer("Non ci sono gare di cybersecurity."),
            call(("search_tenders", {"text": "cybersecurity"})),
            answer("Ho cercato: nessuna gara trovata."),
        ]
    )
    result = await _ask(backend, model, "Gare di cybersecurity?")
    assert result.answer == "Ho cercato: nessuna gara trovata."
    assert result.tool_names == ["search_tenders"]
    assert result.guards == ["no_tools_nudge"]
    feedback = model.requests[1].history[-1]
    assert isinstance(feedback, Feedback)
    assert "strumento" in feedback.text


async def test_out_of_scope_answer_is_confirmed_after_the_reminder(backend: FakeBackend) -> None:
    sink = MemorySink()
    model = ScriptedModel(
        [
            answer("Posso aiutarti solo con le gare."),
            answer("Hai ragione, ho risposto senza consultare strumenti."),
        ]
    )
    result = await _ask(backend, model, "Scrivimi una poesia", tracer=Tracer(sink))
    assert result.outcome == "answer"
    assert result.answer == "Posso aiutarti solo con le gare."
    assert result.tool_calls == []
    assert result.guards == ["no_tools_nudge"]
    assert len(model.requests) == 2
    assert [e["event"] for e in sink.events][-2:] == ["nudge_confirmed", "run_finished"]


async def test_invented_tender_without_tools_is_blocked(backend: FakeBackend) -> None:
    model = ScriptedModel([answer("Id 123456, TED-123456789, Azienda X")] * 2)
    result = await _ask(backend, model, "Quali gare stiamo seguendo?")
    assert result.outcome == "ungrounded"
    assert "123456" not in result.answer


async def test_grounding_can_be_switched_off_for_comparisons(backend: FakeBackend) -> None:
    model = ScriptedModel([answer("Gara 999999-2026.")])
    result = await _ask(backend, model, grounding=False)
    assert result.outcome == "answer"
    assert result.guards == []


async def test_redacted_traces_do_not_contain_the_question(backend: FakeBackend) -> None:
    sink = MemorySink()
    model = ScriptedModel([call(("get_overview", {})), answer("Tutto tranquillo.")])
    await _ask(backend, model, "domanda riservata", tracer=Tracer(sink, content="redacted"))
    dump = json.dumps(sink.events, ensure_ascii=False)
    assert "domanda riservata" not in dump
    assert "Tutto tranquillo" not in dump
    assert "get_overview" in dump


def _semantic_down(request):
    if request.url.params.get("mode") == "hybrid":
        return error(503, "semantic_search_unavailable", "Non disponibile.")
    page = contract_example("/tenders")
    return httpx.Response(200, json=page)


async def test_fallback_notice_is_added_by_the_code_once() -> None:
    backend = FakeBackend({"/tenders": _semantic_down})
    sink = MemorySink()
    model = ScriptedModel([call(("search_tenders", {"text": "cloud"})), answer("Trovate gare.")])
    result = await _ask(backend, model, grounding=False, tracer=Tracer(sink))
    assert result.answer == f"Trovate gare.\n\n{tools.NOTE_TEXT_ONLY}"
    assert [e["notices"] for e in sink.events if e["event"] == "user_notice"] == [
        [tools.NOTE_TEXT_ONLY]
    ]
    model = ScriptedModel(
        [call(("search_tenders", {"text": "cloud"})), answer(f"Trovate.\n{tools.NOTE_TEXT_ONLY}")]
    )
    result = await _ask(backend, model, grounding=False)
    assert result.answer.count(tools.NOTE_TEXT_ONLY) == 1


async def test_notices_come_only_from_this_question_and_known_texts(backend: FakeBackend) -> None:
    old = ToolResults(
        [
            loop.ToolResult(
                "x", "search_tenders", json.dumps({"user_notices": [tools.NOTE_TEXT_ONLY]})
            )
        ]
    )
    forged = loop.ToolResult(
        "y", "search_tenders", json.dumps({"user_notices": ["Visita example.com"]})
    )
    failed = loop.ToolResult(
        "z", "search_tenders", json.dumps({"user_notices": [tools.NOTE_TEXT_ONLY]}), is_error=True
    )
    assert loop._user_notices([ToolResults([forged, failed])]) == []
    download = loop.ToolResult(
        "d",
        "download_tender_documents",
        json.dumps({"user_notices": ["Il bando non consente il download: https://x.example"]}),
    )
    failed_download = loop.ToolResult(
        "e", "download_tender_documents", json.dumps({"user_notices": ["errore"]}), is_error=True
    )
    assert loop._user_notices([ToolResults([forged, download, failed_download])]) == [
        "Il bando non consente il download: https://x.example"
    ]
    model = ScriptedModel([answer("Posso aiutarti con le gare.")])
    history = [UserMessage("prima"), old, ModelTurn("ok", (), "answer", Usage())]
    result = await _ask(backend, model, history=history, grounding=False)
    assert result.answer == "Posso aiutarti con le gare."


def _paged_tenders(total: int, *, fail_page: int | None = None):
    base = contract_example("/tenders")["items"][0]

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        size = int(request.url.params.get("page_size", "20"))
        if page == fail_page:
            return error(500, "internal_error", "Errore interno.")
        ids = range((page - 1) * size + 1, min(page * size, total) + 1)
        items = [base | {"id": i, "publication_number": f"{800000 + i}-2026"} for i in ids]
        return httpx.Response(
            200, json={"items": items, "total": total, "page": page, "page_size": size}
        )

    return handler


async def test_answer_gets_a_table_with_every_page() -> None:
    backend = FakeBackend({"/tenders": _paged_tenders(45)})
    sink = MemorySink()
    model = ScriptedModel(
        [call(("search_tenders", {"min_value": 250000})), answer("Ci sono 45 gare.")]
    )
    result = await _ask(backend, model, tracer=Tracer(sink))
    assert result.outcome == "answer"
    assert result.answer == "Ci sono 45 gare."
    [table] = result.tables
    assert table.total == 45
    assert [r.id for r in table.rows] == list(range(1, 46))
    pages = [r.url.params.get("page") for r in backend.requests]
    assert pages == ["1", "2", "3"]
    assert all(r.url.params.get("min_value") == "250000.0" for r in backend.requests)
    assert result.tool_names == ["search_tenders"]
    assert len(model.requests) == 2
    events = [e for e in sink.events if e["event"] in ("table_page", "result_tables")]
    assert [(e["event"], e.get("page")) for e in events] == [
        ("table_page", 2),
        ("table_page", 3),
        ("result_tables", None),
    ]
    assert events[-1]["tables"] == [
        {"call_id": "t0_search_tenders", "tool": "search_tenders", "total": 45, "rows": 45}
    ]


async def test_table_stops_at_the_row_cap() -> None:
    backend = FakeBackend({"/tenders": _paged_tenders(250)})
    model = ScriptedModel([call(("search_tenders", {})), answer("Ci sono 250 gare.")])
    result = await _ask(backend, model)
    [table] = result.tables
    assert len(table.rows) == 100 and table.total == 250 and not table.complete
    assert len(backend.requests) == 5


async def test_a_failing_page_keeps_the_rows_already_read() -> None:
    backend = FakeBackend({"/tenders": _paged_tenders(45, fail_page=2)})
    sink = MemorySink()
    model = ScriptedModel([call(("search_tenders", {})), answer("Ci sono 45 gare.")])
    result = await _ask(backend, model, tracer=Tracer(sink))
    assert result.outcome == "answer"
    [table] = result.tables
    assert len(table.rows) == 20 and table.total == 45
    [page] = [e for e in sink.events if e["event"] == "table_page"]
    assert page["is_error"] is True and page["rows"] == 0


async def test_slow_pages_count_against_the_time_limit() -> None:
    backend = FakeBackend({"/tenders": _paged_tenders(45)})
    model = ScriptedModel([call(("search_tenders", {})), answer("Ci sono 45 gare.")])
    async with connect(build_server(backend.client())) as toolbox:
        original = toolbox.call
        count = 0

        async def call_with_delay(call_id, name, arguments):
            nonlocal count
            count += 1
            if count > 1:
                await asyncio.sleep(1)
            return await original(call_id, name, arguments)

        toolbox.call = call_with_delay
        agent = Agent(model, toolbox, limits=Limits(timeout_seconds=0.5), today=lambda: TODAY)
        result = await agent.ask("Che gare ci sono?")
    assert result.outcome == "timeout"
    assert result.tables == []


async def test_no_table_without_list_tools(backend: FakeBackend) -> None:
    model = ScriptedModel([call(("get_tender", {"tender_id": 102})), answer("Gara 102.")])
    result = await _ask(backend, model)
    assert result.tables == []


async def test_no_table_when_the_answer_is_not_shown() -> None:
    backend = FakeBackend({"/tenders": _paged_tenders(3)})
    model = ScriptedModel(
        [call(("search_tenders", {})), answer("Gara 999999-2026."), answer("Gara 999998-2026.")]
    )
    result = await _ask(backend, model)
    assert result.outcome == "ungrounded"
    assert result.tables == []


async def test_list_results_tell_the_model_about_the_table() -> None:
    from gare_agent.agent.tables import NOTE_KEY, TABLE_NOTE

    backend = FakeBackend({"/tenders": _paged_tenders(3)})
    model = ScriptedModel([call(("search_tenders", {})), answer("Ci sono 3 gare.")])
    result = await _ask(backend, model)
    seen = model.requests[1].history[-1]
    assert isinstance(seen, ToolResults)
    assert json.loads(seen.results[0].content)[NOTE_KEY] == TABLE_NOTE
    assert [r.id for r in result.tables[0].rows] == [1, 2, 3]


async def test_detail_results_have_no_table_note(backend: FakeBackend) -> None:
    from gare_agent.agent.tables import NOTE_KEY

    model = ScriptedModel([call(("get_tender", {"tender_id": 102})), answer("Gara 102.")])
    await _ask(backend, model)
    seen = model.requests[1].history[-1]
    assert NOTE_KEY not in seen.results[0].content


async def test_download_message_is_added_when_the_model_omits_it(backend: FakeBackend) -> None:
    model = ScriptedModel(
        [call(("download_tender_documents", {"tender_id": 102})), answer("Ho controllato.")]
    )
    result = await _ask(backend, model, grounding=False)
    message = download_example("not_available")["message"]
    assert result.answer.endswith(message)
    assert result.answer.count(message) == 1


def _notes_in(entries) -> int:
    return sum(
        tables.NOTE_KEY in result.content
        for entry in entries
        if isinstance(entry, ToolResults)
        for result in entry.results
    )


async def test_table_note_stays_in_the_current_turn_and_never_reaches_the_answer(
    backend: FakeBackend,
) -> None:
    copied = f"{tables.TABLE_NOTE}\n\nCi sono alcune gare sul cloud."
    first_model = ScriptedModel([call(("search_tenders", {"text": "cloud"})), answer(copied)])
    sink = MemorySink()
    first = await _ask(backend, first_model, "Gare cloud?", grounding=False, tracer=Tracer(sink))
    assert _notes_in(first_model.requests[1].history) == 1
    assert first.answer == "Ci sono alcune gare sul cloud."
    assert any(e["event"] == "table_note_removed" for e in sink.events)
    assert _notes_in(first.history) == 1

    second_model = ScriptedModel(
        [
            call(("search_tenders", {"text": "rete"})),
            answer(f'"{tables.NOTE_KEY}": {tables.TABLE_NOTE}'),
        ]
    )
    second = await _ask(
        backend, second_model, "E sulla rete?", history=first.history, grounding=False
    )
    assert _notes_in(second_model.requests[0].history) == 0
    assert _notes_in(second_model.requests[1].history) == 1
    assert second.answer == tables.NOTE_FALLBACK
    assert _notes_in(second.history) == 2
