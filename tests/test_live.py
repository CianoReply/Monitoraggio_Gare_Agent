import json

import pytest
from mcp import Client

from gare_agent.backend_client import BackendClient
from gare_agent.config import load_settings
from gare_agent.mcp_server import build_server

pytestmark = [pytest.mark.anyio, pytest.mark.live]


async def test_all_tools_on_running_backend() -> None:
    server = build_server(BackendClient(load_settings()))
    async with Client(server) as client:
        overview = await client.call_tool("get_overview", {})
        assert overview.is_error is False, overview.content
        search = await client.call_tool("search_tenders", {"include_discarded": True})
        assert search.is_error is False, search.content
        items = json.loads(search.content[0].text)["items"]
        assert items, "il backend non ha gare: eseguire il seed"
        detail = await client.call_tool("get_tender", {"tender_id": items[0]["id"]})
        assert detail.is_error is False, detail.content
        for section in ("today", "watchlist", "decisions"):
            result = await client.call_tool("list_section", {"section": section})
            assert result.is_error is False, result.content
        deadlines = await client.call_tool("list_deadlines", {})
        assert deadlines.is_error is False, deadlines.content
