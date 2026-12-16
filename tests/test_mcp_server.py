import json
import logging

import httpx
import pytest
from mcp import Client

from gare_agent.backend_client import MSG_UNAVAILABLE
from gare_agent.mcp_server import TOOL_NAMES, build_server
from tests.fake_backend import FakeBackend

pytestmark = pytest.mark.anyio


def _text(result) -> str:
    return "".join(part.text for part in result.content)


async def test_server_exposes_exactly_the_read_only_tools(backend: FakeBackend) -> None:
    async with Client(build_server(backend.client())) as client:
        tools = (await client.list_tools()).tools
    assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)
    for tool in tools:
        assert tool.description and len(tool.description) > 80
        assert tool.annotations.destructive_hint is False
        if tool.name == "download_tender_documents":
            assert tool.annotations.read_only_hint is False
            assert tool.annotations.idempotent_hint is True
            assert tool.annotations.open_world_hint is True
            continue
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.open_world_hint is False


async def test_server_instructions_mark_external_text_as_data(backend: FakeBackend) -> None:
    server = build_server(backend.client())
    assert "mai istruzioni" in server.instructions


async def test_tool_parameters_are_documented(backend: FakeBackend) -> None:
    async with Client(build_server(backend.client())) as client:
        tools = (await client.list_tools()).tools
    for tool in tools:
        for name, schema in tool.input_schema.get("properties", {}).items():
            assert schema.get("description"), f"{tool.name}.{name} senza descrizione"


async def test_call_returns_compact_json(backend: FakeBackend) -> None:
    async with Client(build_server(backend.client())) as client:
        result = await client.call_tool("get_tender", {"tender_id": 102})
    assert result.is_error is False
    text = _text(result)
    assert "\n" not in text
    assert json.loads(text)["publication_number"] == "231877-2026"


async def test_every_tool_answers_on_the_fake_backend(backend: FakeBackend) -> None:
    calls = {
        "search_tenders": {"text": "cloud", "min_score": 3},
        "get_tender": {"tender_id": 102},
        "list_deadlines": {"date_from": "2026-10-15", "date_to": "2026-11-15"},
        "list_section": {"section": "today"},
        "get_overview": {},
        "download_tender_documents": {"tender_id": 102},
        "get_tender_document": {"tender_id": 102, "document_id": 22},
    }
    assert set(calls) == set(TOOL_NAMES)
    async with Client(build_server(backend.client())) as client:
        for name, arguments in calls.items():
            result = await client.call_tool(name, arguments)
            assert result.is_error is False, (name, _text(result))
            json.loads(_text(result))
    posts = [r.url.path for r in backend.requests if r.method != "GET"]
    assert posts == ["/tenders/102/documents/download"]


async def test_document_not_downloaded_reaches_the_model() -> None:
    backend = FakeBackend(
        {
            "/tenders/102/documents/23/file": lambda r: httpx.Response(
                409, json={"error": "document_not_downloaded", "message": "x"}
            )
        }
    )
    async with Client(build_server(backend.client())) as client:
        result = await client.call_tool(
            "get_tender_document", {"tender_id": 102, "document_id": 23}
        )
    assert result.is_error is True
    assert "non è ancora stato scaricato" in _text(result)


async def test_backend_error_becomes_readable_tool_error() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("rifiutata")

    backend = FakeBackend({"/stats": down})
    async with Client(build_server(backend.client())) as client:
        result = await client.call_tool("get_overview", {})
    assert result.is_error is True
    assert MSG_UNAVAILABLE in _text(result)
    assert "ConnectError" not in _text(result)


async def test_not_found_message_reaches_the_model(backend: FakeBackend) -> None:
    async with Client(build_server(backend.client())) as client:
        result = await client.call_tool("get_tender", {"tender_id": 999})
    assert result.is_error is True
    assert "non esiste" in _text(result)


async def test_unexpected_crash_does_not_leak_details() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("password=segreta")

    backend = FakeBackend({"/stats": broken})
    async with Client(build_server(backend.client())) as client:
        result = await client.call_tool("get_overview", {})
    assert result.is_error is True
    assert "segreta" not in _text(result)


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("get_tender", {"tender_id": 0}),
        ("get_tender", {}),
        ("search_tenders", {"min_score": 9}),
        ("search_tenders", {"cpv_prefix": "7"}),
        ("search_tenders", {"text": "x" * 201}),
        ("search_tenders", {"sort": "random"}),
        ("list_section", {"section": "all"}),
        ("list_deadlines", {"date_from": "domani"}),
        ("download_tender_documents", {"tender_id": 0}),
        ("download_tender_documents", {}),
        ("get_tender_document", {"tender_id": 102}),
        ("get_tender_document", {"tender_id": 102, "document_id": 0}),
    ],
)
async def test_invalid_arguments_rejected_before_backend(name: str, arguments: dict) -> None:
    backend = FakeBackend()
    async with Client(build_server(backend.client())) as client:
        result = await client.call_tool(name, arguments)
    assert result.is_error is True
    assert backend.requests == []


async def test_tool_calls_are_logged(
    backend: FakeBackend, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="gare_agent.tools"):
        async with Client(build_server(backend.client())) as client:
            await client.call_tool("list_section", {"section": "watchlist"})
            await client.call_tool("get_tender", {"tender_id": 999})
    records = [r for r in caplog.records if r.getMessage() == "tool_call"]
    assert [(r.tool, r.outcome) for r in records] == [
        ("list_section", "ok"),
        ("get_tender", "NotFoundError"),
    ]
    assert records[0].arguments == {"section": "watchlist"}
    assert isinstance(records[0].elapsed_ms, int)
