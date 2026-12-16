import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

import pytest
from starlette.testclient import TestClient

from gare_agent.agent import server
from gare_agent.agent.loop import Agent
from gare_agent.agent.scripted_model import ScriptedModel, answer, call
from gare_agent.agent.toolbox import connect
from gare_agent.agent.trace import MemorySink, Tracer
from gare_agent.agent.types import ModelError, ModelTurn, Usage
from gare_agent.config import Settings, load_settings
from gare_agent.mcp_server import TOOL_NAMES, build_server
from tests.fake_backend import FakeBackend

TODAY = date(2026, 10, 15)
LOCAL = "http://127.0.0.1"
JSON = {"content-type": "application/json"}


def _opener(backend: FakeBackend, model: ScriptedModel, sink: MemorySink | None = None):
    @asynccontextmanager
    async def opener(settings: Settings) -> AsyncIterator[Agent]:
        async with connect(build_server(backend.client())) as toolbox:
            yield Agent(model, toolbox, today=lambda: TODAY, tracer=Tracer(sink or MemorySink()))

    return opener


def _client(backend: FakeBackend, model: ScriptedModel, **kwargs: Any) -> TestClient:
    app = server.create_app(Settings(), _opener(backend, model, kwargs.pop("sink", None)))
    return TestClient(app, base_url=LOCAL, **kwargs)


def _events(text: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        name, data = None, []
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if name:
            events.append((name, json.loads("\n".join(data))))
    return events


def _ask(client: TestClient, body: dict[str, Any], **headers: str):
    return client.post("/agent/ask", content=json.dumps(body), headers=JSON | headers)


def test_answer_is_streamed_with_steps(backend: FakeBackend) -> None:
    model = ScriptedModel(
        [
            call(("get_tender", {"tender_id": 102}), text="Leggo la gara."),
            answer("La gara 231877-2026 (id 102) è aperta."),
        ]
    )
    with _client(backend, model) as client:
        response = _ask(client, {"question": "Com'è la gara 102?"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _events(response.text)
    names = [name for name, _ in events]
    assert names[0] == "start"
    assert names[-2:] == ["answer", "done"]
    steps = [data for name, data in events if name == "step"]
    kinds = [s["event"] for s in steps]
    assert kinds[0] == "run_started"
    assert "tool_call" in kinds and "tool_result" in kinds and "grounding_check" in kinds
    assert kinds[-1] == "run_finished"
    response_step = next(s for s in steps if s["event"] == "model_response")
    assert response_step["text"] == "Leggo la gara."
    assert response_step["tool_calls"] == ["get_tender"]
    tool_result = next(s for s in steps if s["event"] == "tool_result")
    assert tool_result["publication_number"] == "231877-2026"
    assert "content" not in tool_result
    assert all("trace_id" not in s for s in steps)
    answer_data = events[-2][1]
    assert answer_data == {
        "text": "La gara 231877-2026 (id 102) è aperta.",
        "outcome": "answer",
        "tables": [],
    }
    done = events[-1][1]
    assert done["outcome"] == "answer"
    assert done["tools"] == ["get_tender"]
    assert done["conversation_id"] == events[0][1]["conversation_id"]
    assert len(done["trace_id"]) == 32


def test_thinking_is_streamed(backend: FakeBackend) -> None:
    turn = ModelTurn(
        text="Posso aiutarti con le gare.",
        tool_calls=(),
        stop="answer",
        usage=Usage(1, 1),
        thinking="Domanda generica, rispondo senza strumenti.",
    )
    model = ScriptedModel([turn, answer("Posso aiutarti con le gare.")])
    with _client(backend, model) as client:
        events = _events(_ask(client, {"question": "Ciao"}).text)
    thinking = [d for n, d in events if n == "step" and d["event"] == "model_thinking"]
    assert thinking[0]["thinking"] == "Domanda generica, rispondo senza strumenti."


def test_long_texts_are_clipped(backend: FakeBackend) -> None:
    step = server.stream_step(
        {"event": "model_thinking", "seq": 1, "ts": "t", "thinking": "a" * 30_000, "round": 1}
    )
    assert len(step["thinking"]) == server.MAX_THINKING_CHARS + 1


def test_tool_errors_carry_only_the_message() -> None:
    step = server.stream_step(
        {
            "event": "tool_result",
            "seq": 3,
            "ts": "t",
            "trace_id": "x",
            "name": "get_tender",
            "is_error": True,
            "content": "La gara non esiste.",
            "sha256": "abc",
        }
    )
    assert step["error"] == "La gara non esiste."
    assert "sha256" not in step and "trace_id" not in step


def test_search_result_count_and_mode() -> None:
    content = json.dumps({"total": 12, "search_mode": "hybrid", "items": []})
    step = server.stream_step(
        {"event": "tool_result", "seq": 1, "ts": "t", "is_error": False, "content": content}
    )
    assert (step["count"], step["search_mode"]) == (12, "hybrid")


def test_answer_carries_the_result_tables(backend: FakeBackend) -> None:
    model = ScriptedModel([call(("search_tenders", {"min_value": 250000})), answer("Una gara.")])
    with _client(backend, model) as client:
        events = _events(_ask(client, {"question": "Gare sopra 250 mila euro?"}).text)
    answer_data = next(data for name, data in events if name == "answer")
    [table] = answer_data["tables"]
    assert table["tool"] == "search_tenders"
    assert table["arguments"] == {"min_value": 250000}
    assert table["total"] == 1
    assert [row["id"] for row in table["rows"]] == [101]
    assert set(table["rows"][0]) == {
        "id",
        "publication_number",
        "title",
        "buyer",
        "estimated_value",
        "currency",
        "submission_deadline",
    }
    steps = [data for name, data in events if name == "step"]
    [tables_step] = [s for s in steps if s["event"] == "result_tables"]
    assert tables_step["tables"] == [
        {"call_id": "t0_search_tenders", "tool": "search_tenders", "total": 1, "rows": 1}
    ]


def test_table_page_steps_keep_only_counts() -> None:
    step = server.stream_step(
        {
            "event": "table_page",
            "seq": 4,
            "ts": "t",
            "trace_id": "x",
            "round": 2,
            "call_id": "c",
            "page": 2,
            "rows": 20,
            "is_error": False,
            "elapsed_ms": 12,
            "content": "segreto",
        }
    )
    assert step == {
        "seq": 4,
        "ts": "t",
        "event": "table_page",
        "round": 2,
        "call_id": "c",
        "page": 2,
        "rows": 20,
        "is_error": False,
        "elapsed_ms": 12,
    }


def test_conversation_is_kept_between_questions(backend: FakeBackend) -> None:
    model = ScriptedModel([answer("Ciao."), answer("Ciao."), answer("Sì."), answer("Sì.")])
    with _client(backend, model) as client:
        first = _events(_ask(client, {"question": "Ciao"}).text)
        conversation_id = first[0][1]["conversation_id"]
        second = _events(
            _ask(client, {"question": "Ci sei?", "conversation_id": conversation_id}).text
        )
    assert second[0][1] == {"conversation_id": conversation_id, "expired": False}
    assert [type(e).__name__ for e in model.requests[-1].history[:2]] == [
        "UserMessage",
        "ModelTurn",
    ]


def test_unknown_conversation_starts_a_new_one(backend: FakeBackend) -> None:
    model = ScriptedModel([answer("Ciao."), answer("Ciao.")])
    with _client(backend, model) as client:
        events = _events(_ask(client, {"question": "Ciao", "conversation_id": "a" * 32}).text)
    start = events[0][1]
    assert start["expired"] is True
    assert start["conversation_id"] != "a" * 32


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"question": ""},
        {"question": "   "},
        {"question": "x" * 4001},
        {"question": "Ciao", "conversation_id": "../etc"},
        {"question": "Ciao", "model": "anthropic:altro"},
        {"question": 5},
    ],
)
def test_invalid_requests_are_rejected(backend: FakeBackend, body: dict[str, Any]) -> None:
    model = ScriptedModel([])
    with _client(backend, model) as client:
        response = _ask(client, body)
    assert response.status_code == 422
    assert response.json()["error"] == "validation_error"
    assert model.requests == []


def test_malformed_json_is_rejected(backend: FakeBackend) -> None:
    with _client(backend, ScriptedModel([])) as client:
        response = client.post("/agent/ask", content=b"{non json", headers=JSON)
    assert response.status_code == 422


def test_only_json_is_accepted(backend: FakeBackend) -> None:
    with _client(backend, ScriptedModel([])) as client:
        response = client.post(
            "/agent/ask", content=b'{"question":"Ciao"}', headers={"content-type": "text/plain"}
        )
    assert response.status_code == 415


def test_large_bodies_are_rejected(backend: FakeBackend) -> None:
    with _client(backend, ScriptedModel([])) as client:
        response = client.post(
            "/agent/ask", content=b"{" + b" " * server.MAX_BODY_BYTES + b"}", headers=JSON
        )
    assert response.status_code == 413


@pytest.mark.parametrize("origin", ["https://example.com", "http://localhost.example.com", "null"])
def test_foreign_origins_are_rejected(backend: FakeBackend, origin: str) -> None:
    model = ScriptedModel([])
    with _client(backend, model) as client:
        response = _ask(client, {"question": "Ciao"}, origin=origin)
    assert response.status_code == 403
    assert model.requests == []


@pytest.mark.parametrize("origin", ["http://localhost:5173", "http://127.0.0.1:4173"])
def test_local_origins_are_accepted(backend: FakeBackend, origin: str) -> None:
    with _client(backend, ScriptedModel([answer("Ciao."), answer("Ciao.")])) as client:
        response = _ask(client, {"question": "Ciao"}, origin=origin)
    assert response.status_code == 200


def test_foreign_host_header_is_rejected(backend: FakeBackend) -> None:
    app = server.create_app(Settings(), _opener(backend, ScriptedModel([])))
    with TestClient(app, base_url="http://attacker.example") as client:
        response = client.get("/agent/health")
    assert response.status_code == 400


def test_get_is_not_allowed_on_ask(backend: FakeBackend) -> None:
    with _client(backend, ScriptedModel([])) as client:
        assert client.get("/agent/ask").status_code == 405


def test_health(backend: FakeBackend) -> None:
    with _client(backend, ScriptedModel([])) as client:
        body = client.get("/agent/health").json()
    assert body == {
        "status": "ok",
        "busy": False,
        "model": "scripted:test",
        "prompt_version": "v5",
        "warm_up": "off",
    }


def test_no_cors_headers(backend: FakeBackend) -> None:
    with _client(backend, ScriptedModel([])) as client:
        response = client.options(
            "/agent/ask",
            headers={"origin": "https://example.com", "access-control-request-method": "POST"},
        )
    assert "access-control-allow-origin" not in response.headers


def test_serve_port_from_environment() -> None:
    assert load_settings({"GARE_SERVE_PORT": "8200"}).serve_port == 8200
    assert Settings().serve_port == 8100
    with pytest.raises(ValueError):
        load_settings({"GARE_SERVE_PORT": "80"})


class _BlockingModel(ScriptedModel):
    def __init__(self) -> None:
        super().__init__([])
        self.started = asyncio.Event()

    async def complete(self, system, history, tools):
        self.started.set()
        await asyncio.sleep(60)
        raise AssertionError("non doveva arrivare qui")


@pytest.mark.anyio
async def test_one_question_at_a_time_and_cancel_on_disconnect(backend: FakeBackend) -> None:
    sink = MemorySink()
    model = _BlockingModel()
    async with _opener(backend, model, sink)(Settings()) as agent:
        service = server.AgentService(agent)
        first = service.stream("Che gare ci sono?", None)
        received = [await anext(first) for _ in range(3)]
        assert [i["event"] for i in received] == ["start", "step", "step"]
        await model.started.wait()
        assert service.busy is True
        second = [item async for item in service.stream("Altra domanda", None)]
        assert second[0]["event"] == "error"
        assert json.loads(second[0]["data"])["code"] == "busy"
        pending = asyncio.ensure_future(anext(first))
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await first.aclose()
    assert service.busy is False
    assert sink.events[-1]["event"] == "run_cancelled"


@pytest.mark.anyio
async def test_unexpected_errors_become_an_error_event(backend: FakeBackend) -> None:
    class BrokenModel(ScriptedModel):
        async def complete(self, system, history, tools):
            raise RuntimeError("guasto interno con dettagli")

    async with _opener(backend, BrokenModel([]))(Settings()) as agent:
        service = server.AgentService(agent)
        items = [item async for item in service.stream("Ciao", None)]
    last = items[-1]
    assert last["event"] == "error"
    assert json.loads(last["data"]) == {"code": "internal", "message": server.MSG_INTERNAL}
    assert "guasto" not in "".join(i["data"] for i in items)
    assert service.busy is False


@pytest.mark.anyio
async def test_conversations_expire_and_are_capped(backend: FakeBackend) -> None:
    now = [0.0]
    model = ScriptedModel([answer("Ciao.") for _ in range(2 * (server.MAX_CONVERSATIONS + 2))])
    async with _opener(backend, model)(Settings()) as agent:
        service = server.AgentService(agent, clock=lambda: now[0])
        for _ in range(server.MAX_CONVERSATIONS + 1):
            [item async for item in service.stream("Ciao", None)]
        assert len(service.conversations) == server.MAX_CONVERSATIONS
        now[0] += server.CONVERSATION_TTL_SECONDS + 1
        [item async for item in service.stream("Ciao", None)]
        assert len(service.conversations) == 1


def test_contract_lists_the_streamed_events() -> None:
    import yaml

    from tests.fake_backend import TESTS_DIR

    spec = yaml.safe_load((TESTS_DIR.parent / "docs" / "AGENT_API.yaml").read_text("utf-8"))
    schemas = spec["components"]["schemas"]
    assert set(schemas["StepEvent"]["properties"]["event"]["enum"]) == set(server._STEP_FIELDS)
    step_props = set(schemas["StepEvent"]["properties"])
    for fields in server._STEP_FIELDS.values():
        assert set(fields) <= step_props
    assert {"error", "count", "search_mode", "publication_number", "tool_calls"} <= step_props
    assert set(schemas["ErrorEvent"]["properties"]["code"]["enum"]) == {"busy", "internal"}
    body = spec["paths"]["/agent/ask"]["post"]["requestBody"]["content"]["application/json"]
    assert set(body["schema"]["properties"]) == set(server.AskBody.model_fields)
    assert body["schema"]["properties"]["question"]["maxLength"] == server.MAX_QUESTION_CHARS


def test_draft_text_is_streamed_before_the_checked_answer(backend: FakeBackend) -> None:
    model = ScriptedModel(
        [
            call(("get_tender", {"tender_id": 102}), text="Leggo la gara."),
            answer("La gara 231877-2026 (id 102) è aperta."),
        ]
    )
    with _client(backend, model) as client:
        events = _events(_ask(client, {"question": "Com'è la gara 102?"}).text)
    names = [name for name, _ in events]
    last_request = max(
        i for i, (n, d) in enumerate(events) if n == "step" and d["event"] == "model_request"
    )
    deltas = [d["text"] for n, d in events[last_request:] if n == "delta"]
    assert "".join(deltas).strip() == "La gara 231877-2026 (id 102) è aperta."
    assert names.index("delta") < names.index("answer")
    assert all(set(d) == {"text"} for n, d in events if n == "delta")


def test_model_metrics_reach_the_panel() -> None:
    step = server.stream_step(
        {
            "event": "model_response",
            "seq": 4,
            "ts": "t",
            "round": 1,
            "stop": "answer",
            "text": "Ok",
            "elapsed_ms": 900,
            "metrics": {"prompt_tokens": 10, "prompt_ms": 100},
        }
    )
    assert step["metrics"] == {"prompt_tokens": 10, "prompt_ms": 100}


class _WarmModel(ScriptedModel):
    def __init__(self, fail: bool = False) -> None:
        super().__init__([])
        self.fail = fail
        self.warmed: list[tuple[str, int]] = []

    @property
    def label(self) -> str:
        return "ollama:finto"

    async def warm_up(self, system: str, tools) -> dict[str, int]:
        self.warmed.append((system, len(tools)))
        if self.fail:
            raise ModelError("Il modello locale non risponde: verificare che Ollama sia avviato.")
        return {"load_ms": 1}


def _health_after_warm_up(client: TestClient) -> dict[str, Any]:
    for _ in range(100):
        body = client.get("/agent/health").json()
        if body["warm_up"] not in ("off", "running"):
            return body
        time.sleep(0.01)
    return body


@pytest.mark.parametrize(("fail", "state"), [(False, "ready"), (True, "failed")])
def test_local_model_is_warmed_up_at_start(backend: FakeBackend, fail: bool, state: str) -> None:
    model = _WarmModel(fail)
    with _client(backend, model) as client:
        body = _health_after_warm_up(client)
    assert body["warm_up"] == state
    assert len(model.warmed) == 1
    system, tools = model.warmed[0]
    assert "Radar Gare IT" in system and tools == len(TOOL_NAMES)


def test_warm_up_can_be_disabled(backend: FakeBackend) -> None:
    model = _WarmModel()
    app = server.create_app(Settings(ollama_warm_up=False), _opener(backend, model))
    with TestClient(app, base_url=LOCAL) as client:
        assert client.get("/agent/health").json()["warm_up"] == "off"
    assert model.warmed == []


def test_contract_describes_the_result_tables() -> None:
    import yaml

    from gare_agent.agent.tables import MAX_TABLE_ROWS, TABLE_TOOLS, TenderRow
    from tests.fake_backend import TESTS_DIR

    spec = yaml.safe_load((TESTS_DIR.parent / "docs" / "AGENT_API.yaml").read_text("utf-8"))
    schemas = spec["components"]["schemas"]
    assert "tables" in schemas["AnswerEvent"]["required"]
    table = schemas["ResultTable"]
    assert set(table["properties"]["tool"]["enum"]) == set(TABLE_TOOLS)
    assert table["properties"]["rows"]["maxItems"] == MAX_TABLE_ROWS
    row = TenderRow(1, "1-2026", "", "", None, "EUR", "").as_dict()
    assert set(schemas["TenderRow"]["required"]) == set(row)
