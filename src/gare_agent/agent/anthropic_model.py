from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import anthropic

from gare_agent.agent.types import (
    Entry,
    Feedback,
    ModelError,
    ModelTurn,
    StopKind,
    ToolCall,
    ToolResults,
    ToolSpec,
    Usage,
    UserMessage,
    feedback_text,
)
from gare_agent.config import Effort

logger = logging.getLogger(__name__)


DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

MSG_AUTH = (
    "Accesso al modello Claude non configurato o non valido. "
    "Eseguire 'ant auth login' oppure impostare ANTHROPIC_API_KEY."
)
MSG_RATE = "Il modello Claude è momentaneamente sovraccarico. Riprova tra poco."
MSG_UNAVAILABLE = "Il modello Claude non risponde. Riprova tra poco."
MSG_REQUEST = "Il modello Claude ha rifiutato la richiesta per un errore di configurazione."

_STOP_MAP: dict[str, StopKind] = {
    "end_turn": "answer",
    "stop_sequence": "answer",
    "pause_turn": "answer",
    "tool_use": "tool_calls",
    "max_tokens": "max_tokens",
    "model_context_window_exceeded": "max_tokens",
    "refusal": "refusal",
}


def tools_param(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {"name": t.name, "description": t.description, "input_schema": t.input_schema}
        for t in tools
    ]


def messages_param(history: Sequence[Entry]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for entry in history:
        if isinstance(entry, UserMessage):
            messages.append({"role": "user", "content": entry.text})
        elif isinstance(entry, Feedback):
            messages.append({"role": "user", "content": feedback_text(entry)})
        elif isinstance(entry, ModelTurn):
            if entry.raw is not None:
                content: Any = entry.raw
            else:
                content = []
                if entry.text:
                    content.append({"type": "text", "text": entry.text})
                content.extend(
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                    for c in entry.tool_calls
                )
            messages.append({"role": "assistant", "content": content})
        elif isinstance(entry, ToolResults):
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": r.call_id,
                            "content": r.content,
                            "is_error": r.is_error,
                        }
                        for r in entry.results
                    ],
                }
            )
    return messages


def turn_from_message(message: Any) -> ModelTurn:
    texts: list[str] = []
    thoughts: list[str] = []
    calls: list[ToolCall] = []
    for block in message.content:
        if block.type == "text":
            texts.append(block.text)
        elif block.type == "thinking":
            thoughts.append(getattr(block, "thinking", "") or "")
        elif block.type == "tool_use":
            arguments = block.input if isinstance(block.input, dict) else {}
            calls.append(ToolCall(id=block.id, name=block.name, arguments=arguments))
    stop = _STOP_MAP.get(message.stop_reason or "", "answer")
    if stop == "answer" and calls:
        stop = "tool_calls"
    usage = message.usage
    return ModelTurn(
        text="\n".join(t for t in texts if t).strip(),
        tool_calls=tuple(calls),
        stop=stop,
        usage=Usage(
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_read_tokens=usage.cache_read_input_tokens or 0,
            cache_write_tokens=usage.cache_creation_input_tokens or 0,
        ),
        raw=list(message.content),
        thinking="\n\n".join(t for t in thoughts if t).strip(),
    )


class AnthropicModel:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        effort: Effort = "medium",
        max_tokens: int = 8000,
        fallbacks: bool = True,
        client: anthropic.AsyncAnthropic | None = None,
        timeout_seconds: float = 120.0,
    ) -> None:
        self._model = model
        self._effort = effort
        self._max_tokens = max_tokens
        self._fallbacks = fallbacks
        self._client = client or anthropic.AsyncAnthropic(timeout=timeout_seconds, max_retries=2)

    @property
    def label(self) -> str:
        return f"anthropic:{self._model}"

    async def aclose(self) -> None:
        await self._client.close()

    async def complete(
        self, system: str, history: Sequence[Entry], tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        extra: dict[str, Any] = {}
        if self._fallbacks:
            extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        try:
            message = await self._client.beta.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=system,
                messages=messages_param(history),
                tools=tools_param(tools),
                tool_choice={"type": "auto"},
                thinking={"type": "adaptive", "display": "summarized"},
                output_config={"effort": self._effort},
                cache_control={"type": "ephemeral"},
                **extra,
            )
        except anthropic.AuthenticationError as exc:
            raise ModelError(MSG_AUTH) from exc
        except anthropic.PermissionDeniedError as exc:
            raise ModelError(MSG_AUTH) from exc
        except anthropic.RateLimitError as exc:
            raise ModelError(MSG_RATE) from exc
        except anthropic.BadRequestError as exc:
            logger.error("anthropic_bad_request", extra={"status": exc.status_code})
            raise ModelError(MSG_REQUEST) from exc
        except anthropic.APIStatusError as exc:
            logger.warning("anthropic_status_error", extra={"status": exc.status_code})
            raise ModelError(MSG_UNAVAILABLE) from exc
        except anthropic.APIConnectionError as exc:
            raise ModelError(MSG_UNAVAILABLE) from exc
        except anthropic.AnthropicError as exc:
            logger.warning("anthropic_error", extra={"error": type(exc).__name__})
            raise ModelError(MSG_UNAVAILABLE) from exc
        except TypeError as exc:
            if "authentication" not in str(exc):
                raise
            raise ModelError(MSG_AUTH) from exc
        turn = turn_from_message(message)
        if turn.stop == "refusal":
            details = getattr(message, "stop_details", None)
            logger.warning(
                "anthropic_refusal",
                extra={"category": getattr(details, "category", None)},
            )
        return turn
