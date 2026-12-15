import json
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import httpx2
import pytest

from gare_agent.agent import anthropic_model, ollama_model
from gare_agent.agent.anthropic_model import AnthropicModel
from gare_agent.agent.factory import build_model
from gare_agent.agent.ollama_model import OllamaModel
from gare_agent.agent.types import (
    FEEDBACK_PREFIX,
    Feedback,
    ModelError,
    ModelTurn,
    ToolCall,
    ToolResult,
    ToolResults,
    ToolSpec,
    UserMessage,
)
from gare_agent.config import Settings, load_settings

pytestmark = pytest.mark.anyio

SPEC = ToolSpec("get_tender", "Dettaglio gara", {"type": "object", "properties": {}})
HISTORY = [
    UserMessage("Parlami della gara 102"),
    ModelTurn("Controllo.", (ToolCall("c1", "get_tender", {"tender_id": 102}),), "tool_calls"),
    ToolResults((ToolResult("c1", "get_tender", '{"id":102}', is_error=False),)),
]


def _usage(**values: int) -> SimpleNamespace:
    base = {
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_read_input_tokens": 50,
        "cache_creation_input_tokens": 10,
    }
    return SimpleNamespace(**(base | values))


def _message(content: list, stop: str, **extra: Any) -> SimpleNamespace:
    return SimpleNamespace(content=content, stop_reason=stop, usage=_usage(), **extra)


class _FakeMessages:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.kwargs: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class _FakeAnthropic:
    def __init__(self, outcome: Any) -> None:
        self.messages = _FakeMessages(outcome)
        self.beta = SimpleNamespace(messages=self.messages)
        self.closed = False

    async def close(self) -> None:
        self.closed = True


def test_anthropic_messages_and_tools_conversion() -> None:
    messages = anthropic_model.messages_param(HISTORY)
    assert messages[0] == {"role": "user", "content": "Parlami della gara 102"}
    assert messages[1] == {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "Controllo."},
            {"type": "tool_use", "id": "c1", "name": "get_tender", "input": {"tender_id": 102}},
        ],
    }
    assert messages[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "c1", "content": '{"id":102}', "is_error": False}
    ]
    assert anthropic_model.tools_param([SPEC]) == [
        {"name": "get_tender", "description": "Dettaglio gara", "input_schema": SPEC.input_schema}
    ]


def test_anthropic_raw_content_is_replayed_unchanged() -> None:
    raw = [SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text="ok")]
    messages = anthropic_model.messages_param([ModelTurn("ok", (), "answer", raw=raw)])
    assert messages[0]["content"] is raw


def test_anthropic_response_is_converted() -> None:
    message = _message(
        [
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text="Cerco."),
            SimpleNamespace(type="tool_use", id="tu1", name="get_tender", input={"tender_id": 1}),
        ],
        "tool_use",
    )
    turn = anthropic_model.turn_from_message(message)
    assert turn.text == "Cerco."
    assert turn.tool_calls == (ToolCall("tu1", "get_tender", {"tender_id": 1}),)
    assert turn.stop == "tool_calls"
    assert (turn.usage.input_tokens, turn.usage.output_tokens) == (100, 20)
    assert (turn.usage.cache_read_tokens, turn.usage.cache_write_tokens) == (50, 10)
    assert turn.raw == message.content
    assert turn.thinking == ""


def test_anthropic_thinking_summary_is_kept() -> None:
    message = _message(
        [
            SimpleNamespace(type="thinking", thinking="Serve cercare per periodo."),
            SimpleNamespace(type="text", text="Cerco."),
            SimpleNamespace(type="thinking", thinking="Ora leggo la gara."),
        ],
        "end_turn",
    )
    turn = anthropic_model.turn_from_message(message)
    assert turn.thinking == "Serve cercare per periodo.\n\nOra leggo la gara."
    assert turn.text == "Cerco."


@pytest.mark.parametrize(
    ("stop", "expected"),
    [
        ("end_turn", "answer"),
        ("max_tokens", "max_tokens"),
        ("model_context_window_exceeded", "max_tokens"),
        ("refusal", "refusal"),
        (None, "answer"),
    ],
)
def test_anthropic_stop_reasons(stop: str | None, expected: str) -> None:
    turn = anthropic_model.turn_from_message(_message([], stop))
    assert turn.stop == expected


async def test_anthropic_request_parameters() -> None:
    fake = _FakeAnthropic(_message([SimpleNamespace(type="text", text="Ciao")], "end_turn"))
    model = AnthropicModel("claude-opus-5-5", effort="high", client=fake)
    turn = await model.complete("sistema", HISTORY, [SPEC])
    kwargs = fake.messages.kwargs
    assert turn.text == "Ciao"
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["system"] == "sistema"
    assert kwargs["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert kwargs["output_config"] == {"effort": "high"}
    assert kwargs["tool_choice"] == {"type": "auto"}
    assert kwargs["cache_control"] == {"type": "ephemeral"}
    assert kwargs["betas"] == [anthropic_model.FALLBACK_BETA]
    assert kwargs["fallbacks"] == "default"
    assert "temperature" not in kwargs
    assert model.label == "anthropic:claude-opus-5-5"
    await model.aclose()
    assert fake.closed is True


async def test_anthropic_fallbacks_can_be_disabled() -> None:
    fake = _FakeAnthropic(_message([], "end_turn"))
    await AnthropicModel(fallbacks=False, client=fake).complete("s", HISTORY, [SPEC])
    assert "fallbacks" not in fake.messages.kwargs
    assert "betas" not in fake.messages.kwargs


def _status_error(cls: type, status: int) -> Exception:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("errore", response=httpx2.Response(status, request=request), body=None)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (_status_error(anthropic.AuthenticationError, 401), anthropic_model.MSG_AUTH),
        (_status_error(anthropic.PermissionDeniedError, 403), anthropic_model.MSG_AUTH),
        (_status_error(anthropic.RateLimitError, 429), anthropic_model.MSG_RATE),
        (_status_error(anthropic.BadRequestError, 400), anthropic_model.MSG_REQUEST),
        (_status_error(anthropic.InternalServerError, 500), anthropic_model.MSG_UNAVAILABLE),
        (
            TypeError('"Could not resolve authentication method. Expected one of api_key"'),
            anthropic_model.MSG_AUTH,
        ),
        (anthropic.AnthropicError("errore generico"), anthropic_model.MSG_UNAVAILABLE),
        (
            anthropic.APIConnectionError(
                request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
            ),
            anthropic_model.MSG_UNAVAILABLE,
        ),
    ],
)
async def test_anthropic_errors_become_readable(error: Exception, message: str) -> None:
    model = AnthropicModel(client=_FakeAnthropic(error))
    with pytest.raises(ModelError) as raised:
        await model.complete("s", HISTORY, [SPEC])
    assert raised.value.message == message


def test_ollama_messages_and_tools_conversion() -> None:
    messages = ollama_model.messages_param("sistema", HISTORY)
    assert messages[0] == {"role": "system", "content": "sistema"}
    assert messages[1] == {"role": "user", "content": "Parlami della gara 102"}
    assert messages[2] == {
        "role": "assistant",
        "content": "Controllo.",
        "tool_calls": [{"function": {"name": "get_tender", "arguments": {"tender_id": 102}}}],
    }
    assert messages[3] == {"role": "tool", "tool_name": "get_tender", "content": '{"id":102}'}
    assert ollama_model.tools_param([SPEC]) == [
        {
            "type": "function",
            "function": {
                "name": "get_tender",
                "description": "Dettaglio gara",
                "parameters": SPEC.input_schema,
            },
        }
    ]


def _ollama(handler) -> OllamaModel:
    return OllamaModel("qwen3:8b", transport=httpx.MockTransport(handler))


async def test_ollama_request_and_tool_calls() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "get_tender", "arguments": {"tender_id": 7}}},
                        {"function": {"name": "get_overview", "arguments": "{}"}},
                    ],
                },
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 300,
                "eval_count": 40,
            },
        )

    model = _ollama(handler)
    turn = await model.complete("sistema", HISTORY, [SPEC])
    await model.aclose()
    assert seen["url"] == "http://localhost:11434/api/chat"
    body = seen["body"]
    assert body["model"] == "qwen3:8b"
    assert body["stream"] is False
    assert body["options"]["temperature"] == 0
    assert body["tools"][0]["function"]["name"] == "get_tender"
    assert turn.stop == "tool_calls"
    assert [c.name for c in turn.tool_calls] == ["get_tender", "get_overview"]
    assert turn.tool_calls[0].arguments == {"tender_id": 7}
    assert turn.tool_calls[1].arguments == {}
    assert len({c.id for c in turn.tool_calls}) == 2
    assert (turn.usage.input_tokens, turn.usage.output_tokens) == (300, 40)
    assert model.label == "ollama:qwen3:8b"


async def test_ollama_answer_and_truncation() -> None:
    responses = iter(
        [
            {"message": {"content": " Ecco le gare. "}, "done_reason": "stop"},
            {"message": {"content": "Ecco"}, "done_reason": "length"},
        ]
    )
    model = _ollama(lambda r: httpx.Response(200, json=next(responses)))
    first = await model.complete("s", HISTORY, [SPEC])
    second = await model.complete("s", HISTORY, [SPEC])
    assert (first.text, first.stop) == ("Ecco le gare.", "answer")
    assert second.stop == "max_tokens"
    assert first.thinking == ""


async def test_ollama_thinking_is_kept() -> None:
    body = {"message": {"content": "Ecco.", "thinking": " Devo cercare. "}, "done_reason": "stop"}
    model = _ollama(lambda r: httpx.Response(200, json=body))
    turn = await model.complete("s", HISTORY, [SPEC])
    await model.aclose()
    assert turn.thinking == "Devo cercare."
    assert turn.text == "Ecco."


@pytest.mark.parametrize(
    ("handler", "message"),
    [
        (lambda r: httpx.Response(500, json={"error": "boom"}), ollama_model.MSG_ERROR),
        (lambda r: httpx.Response(200, content=b"non json"), ollama_model.MSG_INVALID),
        (lambda r: httpx.Response(200, json={"done": True}), ollama_model.MSG_INVALID),
    ],
)
async def test_ollama_errors_become_readable(handler, message: str) -> None:
    with pytest.raises(ModelError) as raised:
        await _ollama(handler).complete("s", HISTORY, [SPEC])
    assert raised.value.message == message


async def test_ollama_unreachable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("rifiutata", request=request)

    with pytest.raises(ModelError) as raised:
        await _ollama(handler).complete("s", HISTORY, [SPEC])
    assert raised.value.message == ollama_model.MSG_UNAVAILABLE


def test_ollama_rejects_bad_url() -> None:
    with pytest.raises(ValueError):
        OllamaModel("qwen3:8b", base_url="file:///etc/passwd")


def test_factory_builds_the_right_adapter(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "chiave-finta-per-test")
    settings = Settings(agent_effort="low", ollama_url="http://ollama.test:11434")
    claude = build_model("anthropic:claude-sonnet-5-5", settings)
    local = build_model("ollama:qwen3:8b", settings)
    assert isinstance(claude, AnthropicModel)
    assert claude.label == "anthropic:claude-sonnet-5-5"
    assert claude._effort == "low"
    assert isinstance(local, OllamaModel)
    assert local.label == "ollama:qwen3:8b"
    assert local._think is None
    quiet = build_model("ollama:x", Settings(ollama_think=False))
    assert quiet._think is False
    with pytest.raises(ValueError):
        build_model("openai:gpt", settings)
    with pytest.raises(ValueError):
        build_model("anthropic:", settings)


async def test_anthropic_unrelated_type_errors_are_not_hidden() -> None:
    model = AnthropicModel(client=_FakeAnthropic(TypeError("altro errore di programmazione")))
    with pytest.raises(TypeError):
        await model.complete("s", HISTORY, [SPEC])


def test_feedback_is_sent_as_a_marked_user_message() -> None:
    history = [*HISTORY, ModelTurn("Gara 999999-2026.", (), "answer"), Feedback("Controlla.")]
    expected = f"{FEEDBACK_PREFIX}\nControlla."
    assert anthropic_model.messages_param(history)[-1] == {"role": "user", "content": expected}
    assert ollama_model.messages_param("s", history)[-1] == {"role": "user", "content": expected}


@pytest.mark.parametrize(("think", "expected"), [(None, "assente"), (False, False), (True, True)])
async def test_ollama_think_flag_is_sent_only_when_set(think, expected) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "ok"}})

    model = OllamaModel("m", think=think, transport=httpx.MockTransport(handler))
    await model.complete("s", HISTORY, [SPEC])
    assert seen.get("think", "assente") == expected
    await model.aclose()


def test_ollama_think_from_environment() -> None:
    assert load_settings({"GARE_OLLAMA_THINK": "false"}).ollama_think is False
    assert load_settings({}).ollama_think is None
