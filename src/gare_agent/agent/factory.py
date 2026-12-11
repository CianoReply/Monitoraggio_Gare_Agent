from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date

from gare_agent.agent.loop import Agent, Limits, rome_today
from gare_agent.agent.ollama_model import OllamaModel
from gare_agent.agent.toolbox import connect
from gare_agent.agent.types import ModelAdapter
from gare_agent.backend_client import BackendClient
from gare_agent.config import Effort, Settings
from gare_agent.mcp_server import build_server


def build_model(spec: str, settings: Settings, effort: Effort | None = None) -> ModelAdapter:
    provider, _, name = spec.partition(":")
    if not name:
        raise ValueError("Modello non valido: usare anthropic:<modello> oppure ollama:<modello>")
    if provider == "anthropic":
        from gare_agent.agent.anthropic_model import AnthropicModel

        return AnthropicModel(name, effort=effort or settings.agent_effort)
    if provider == "ollama":
        return OllamaModel(name, base_url=settings.ollama_url)
    raise ValueError("Fornitore non supportato: usare anthropic oppure ollama")


@asynccontextmanager
async def open_agent(
    settings: Settings,
    *,
    model: ModelAdapter | None = None,
    effort: Effort | None = None,
    limits: Limits | None = None,
    backend: BackendClient | None = None,
    today: Callable[[], date] = rome_today,
) -> AsyncIterator[Agent]:
    adapter = model or build_model(settings.agent_model, settings, effort)
    try:
        async with connect(build_server(backend or BackendClient(settings))) as toolbox:
            yield Agent(adapter, toolbox, limits=limits, today=today)
    finally:
        await adapter.aclose()
