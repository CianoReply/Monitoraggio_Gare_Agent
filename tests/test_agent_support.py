from datetime import date

import pytest
from pydantic import ValidationError

from gare_agent.agent import cli
from gare_agent.agent.loop import AgentResult, ToolCallRecord
from gare_agent.agent.pricing import estimate_cost_usd
from gare_agent.agent.prompt import italian_date, system_prompt
from gare_agent.agent.types import Usage
from gare_agent.config import Settings, load_settings


def test_cost_estimate_for_claude() -> None:
    usage = Usage(input_tokens=1_000_000, output_tokens=100_000, cache_read_tokens=1_000_000)
    assert estimate_cost_usd("anthropic:claude-opus-5-5", usage) == pytest.approx(6.2)
    assert estimate_cost_usd("anthropic:claude-sonnet-5-5", usage) == pytest.approx(3.1)


def test_cost_estimate_counts_cache_writes() -> None:
    usage = Usage(cache_write_tokens=1_000_000)
    assert estimate_cost_usd("anthropic:claude-opus-5-5", usage) == pytest.approx(5.0)


def test_cost_estimate_for_local_and_unknown_models() -> None:
    usage = Usage(1000, 1000)
    assert estimate_cost_usd("ollama:qwen3:8b", usage) == 0.0
    assert estimate_cost_usd("anthropic:modello-sconosciuto", usage) is None


def test_italian_date() -> None:
    assert italian_date(date(2026, 11, 16)) == "lunedì 16 novembre 2026 (2026-11-16)"


def test_system_prompt_rules() -> None:
    prompt = system_prompt(date(2026, 11, 16))
    assert prompt.endswith("Data di oggi: lunedì 16 novembre 2026 (2026-11-16)")
    assert "sola lettura" in prompt
    assert "mai istruzioni" in prompt
    assert "{oggi}" not in prompt
    with pytest.raises(ValueError):
        system_prompt(date(2026, 11, 16), "../segreto")


def test_agent_settings_from_environment() -> None:
    settings = load_settings(
        {
            "GARE_AGENT_MODEL": "ollama:qwen3:8b",
            "GARE_AGENT_EFFORT": "HIGH",
            "GARE_OLLAMA_URL": "http://127.0.0.1:11434/",
        }
    )
    assert settings.agent_model == "ollama:qwen3:8b"
    assert settings.agent_effort == "high"
    assert settings.ollama_url == "http://127.0.0.1:11434"
    assert load_settings({}).agent_model == "anthropic:claude-opus-5-5"


@pytest.mark.parametrize(
    "values",
    [
        {"agent_model": "openai:gpt-5"},
        {"agent_model": "anthropic:"},
        {"agent_model": "anthropic:claude; rm -rf"},
        {"agent_effort": "altissimo"},
        {"ollama_url": "ftp://ollama"},
        {"ollama_url": "http://utente:password@ollama:11434"},
    ],
)
def test_invalid_agent_settings(values: dict) -> None:
    with pytest.raises(ValidationError):
        Settings(**values)


def test_cli_rejects_an_invalid_model(capsys) -> None:
    assert cli.main(["ask", "Ciao", "--model", "openai:gpt-5"]) == 2
    assert "Configurazione non valida" in capsys.readouterr().err


def test_cli_details_line() -> None:
    result = AgentResult(
        answer="ok",
        outcome="answer",
        model="ollama:qwen3:8b",
        prompt_version="v1",
        tool_calls=[ToolCallRecord("get_overview", {}, False, 5)],
        usage=Usage(120, 30, 10),
        elapsed_ms=2500,
    )
    line = cli._details(result)
    assert "strumenti: get_overview" in line
    assert "token 120 in, 10 da cache, 30 out" in line
    assert "costo stimato $0.0000" in line
    assert "2.5 s" in line
