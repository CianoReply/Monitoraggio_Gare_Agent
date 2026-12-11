from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from typing import Any, Protocol

from mcp import Client
from mcp.server.mcpserver import MCPServer

from gare_agent.agent.types import ToolResult, ToolSpec
from gare_agent.mcp_server import TOOL_NAMES

logger = logging.getLogger(__name__)

MAX_RESULT_CHARS = 30_000
MSG_TOOL_FAILED = "Lo strumento non ha risposto correttamente. Riprova o cambia richiesta."
MSG_TRUNCATED = "…[risultato troncato: restringi la ricerca]"
_FEEDBACK_MARKER = re.compile(r"\[\s*controllo\s+automatico", re.IGNORECASE)


class Toolbox(Protocol):
    @property
    def specs(self) -> list[ToolSpec]: ...

    async def call(self, call_id: str, name: str, arguments: dict[str, Any]) -> ToolResult: ...


class McpToolbox:
    def __init__(self, client: Client, specs: list[ToolSpec]) -> None:
        self._client = client
        self._specs = specs

    @property
    def specs(self) -> list[ToolSpec]:
        return list(self._specs)

    async def call(self, call_id: str, name: str, arguments: dict[str, Any]) -> ToolResult:
        try:
            result = await self._client.call_tool(name, arguments)
        except Exception as exc:
            logger.warning(
                "tool_transport_error", extra={"tool": name, "error": type(exc).__name__}
            )
            return ToolResult(call_id, name, MSG_TOOL_FAILED, is_error=True)
        text = "".join(getattr(part, "text", "") for part in result.content)
        text = _FEEDBACK_MARKER.sub("controllo automatico", text)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + MSG_TRUNCATED
        return ToolResult(call_id, name, text or MSG_TOOL_FAILED, is_error=bool(result.is_error))


async def load_specs(client: Client, allowed: Collection[str]) -> list[ToolSpec]:
    listed = (await client.list_tools()).tools
    specs = [
        ToolSpec(name=t.name, description=t.description or "", input_schema=dict(t.input_schema))
        for t in listed
        if t.name in allowed
    ]
    return sorted(specs, key=lambda s: s.name)


@asynccontextmanager
async def connect(
    server: MCPServer, allowed: Collection[str] = TOOL_NAMES
) -> AsyncIterator[McpToolbox]:
    async with Client(server) as client:
        yield McpToolbox(client, await load_specs(client, allowed))
