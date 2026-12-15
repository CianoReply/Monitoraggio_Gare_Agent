from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

import httpx

from gare_agent.agent.types import (
    Entry,
    Feedback,
    ModelError,
    ModelTurn,
    TextListener,
    ToolCall,
    ToolResults,
    ToolSpec,
    Usage,
    UserMessage,
    feedback_text,
    text_listener,
)

logger = logging.getLogger(__name__)

DEFAULT_URL = "http://localhost:11434"

MSG_UNAVAILABLE = "Il modello locale non risponde: verificare che Ollama sia avviato."
MSG_ERROR = "Il modello locale ha restituito un errore."
MSG_INVALID = "Il modello locale ha restituito una risposta non valida."


def tools_param(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.input_schema,
            },
        }
        for t in tools
    ]


def messages_param(system: str, history: Sequence[Entry]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for entry in history:
        if isinstance(entry, UserMessage):
            messages.append({"role": "user", "content": entry.text})
        elif isinstance(entry, Feedback):
            messages.append({"role": "user", "content": feedback_text(entry)})
        elif isinstance(entry, ModelTurn):
            message: dict[str, Any] = {"role": "assistant", "content": entry.text}
            if entry.tool_calls:
                message["tool_calls"] = [
                    {"function": {"name": c.name, "arguments": c.arguments}}
                    for c in entry.tool_calls
                ]
            messages.append(message)
        elif isinstance(entry, ToolResults):
            messages.extend(
                {"role": "tool", "tool_name": r.name, "content": r.content} for r in entry.results
            )
    return messages


def _arguments(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def turn_from_response(body: Any, round_index: int) -> ModelTurn:
    if not isinstance(body, dict) or not isinstance(body.get("message"), dict):
        raise ModelError(MSG_INVALID)
    message = body["message"]
    calls = tuple(
        ToolCall(
            id=f"call_{round_index}_{i}",
            name=str(call["function"].get("name", "")),
            arguments=_arguments(call["function"].get("arguments")),
        )
        for i, call in enumerate(message.get("tool_calls") or [])
        if isinstance(call, dict) and isinstance(call.get("function"), dict)
    )
    if calls:
        stop = "tool_calls"
    elif body.get("done_reason") == "length":
        stop = "max_tokens"
    else:
        stop = "answer"
    return ModelTurn(
        text=str(message.get("content") or "").strip(),
        tool_calls=calls,
        stop=stop,
        usage=Usage(
            input_tokens=int(body.get("prompt_eval_count") or 0),
            output_tokens=int(body.get("eval_count") or 0),
        ),
        thinking=str(message.get("thinking") or "").strip(),
    )


_METRICS = {
    "prompt_tokens": ("prompt_eval_count", 1),
    "prompt_ms": ("prompt_eval_duration", 1_000_000),
    "output_tokens": ("eval_count", 1),
    "output_ms": ("eval_duration", 1_000_000),
    "load_ms": ("load_duration", 1_000_000),
}


def metrics_from(body: dict[str, Any]) -> dict[str, int] | None:
    metrics = {
        name: round(value / scale)
        for name, (key, scale) in _METRICS.items()
        if isinstance(value := body.get(key), int | float) and not isinstance(value, bool)
    }
    return metrics or None


def keep_alive_param(value: str) -> str | int:
    return int(value) if value.lstrip("-").isdigit() else value


def _detail(text: str) -> str:
    return text.strip()[:300]


def _chunk(line: str) -> dict[str, Any]:
    try:
        chunk = json.loads(line)
    except ValueError as exc:
        raise ModelError(MSG_INVALID) from exc
    if not isinstance(chunk, dict):
        raise ModelError(MSG_INVALID)
    if chunk.get("error"):
        logger.warning("ollama_stream_error")
        raise ModelError(MSG_ERROR)
    return chunk


async def collect_stream(
    lines: AsyncIterator[str], listener: TextListener | None
) -> dict[str, Any]:
    content: list[str] = []
    thinking: list[str] = []
    calls: list[Any] = []
    final: dict[str, Any] = {}
    seen = False
    async for raw in lines:
        line = raw.strip()
        if not line:
            continue
        chunk = _chunk(line)
        message = chunk.get("message")
        if isinstance(message, dict):
            seen = True
            delta = message.get("content")
            if isinstance(delta, str) and delta:
                content.append(delta)
                if listener is not None:
                    listener(delta)
            if isinstance(message.get("thinking"), str):
                thinking.append(message["thinking"])
            if isinstance(message.get("tool_calls"), list):
                calls.extend(message["tool_calls"])
        final = chunk
    if not seen:
        raise ModelError(MSG_INVALID)
    message = {"content": "".join(content), "thinking": "".join(thinking), "tool_calls": calls}
    return final | {"message": message}


class OllamaModel:
    def __init__(
        self,
        model: str,
        *,
        base_url: str = DEFAULT_URL,
        context_tokens: int = 16384,
        max_tokens: int = 2048,
        timeout_seconds: float = 300.0,
        think: bool | None = None,
        keep_alive: str = "30m",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("L'indirizzo di Ollama deve essere un URL http o https")
        self._model = model
        self._options = {"temperature": 0, "num_ctx": context_tokens, "num_predict": max_tokens}
        self._think = think
        self._keep_alive = keep_alive
        self._rounds = 0
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout_seconds,
            transport=transport,
            trust_env=False,
            follow_redirects=False,
        )

    @property
    def label(self) -> str:
        return f"ollama:{self._model}"

    async def aclose(self) -> None:
        await self._http.aclose()

    def _body(self, messages: list[dict[str, Any]], tools: Sequence[ToolSpec]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "tools": tools_param(tools),
            "stream": True,
            "options": self._options,
            "keep_alive": keep_alive_param(self._keep_alive),
        }
        if self._think is not None:
            body["think"] = self._think
        return body

    async def complete(
        self, system: str, history: Sequence[Entry], tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        body = self._body(messages_param(system, history), tools)
        listener = text_listener.get()
        try:
            async with self._http.stream("POST", "/api/chat", json=body) as response:
                if response.status_code != 200:
                    detail = _detail((await response.aread()).decode("utf-8", "replace"))
                    logger.warning(
                        "ollama_status_error",
                        extra={"status": response.status_code, "detail": detail},
                    )
                    raise ModelError(MSG_ERROR)
                payload = await collect_stream(response.aiter_lines(), listener)
        except httpx.TransportError as exc:
            raise ModelError(MSG_UNAVAILABLE) from exc
        self._rounds += 1
        return replace(turn_from_response(payload, self._rounds), metrics=metrics_from(payload))

    async def warm_up(self, system: str, tools: Sequence[ToolSpec]) -> dict[str, int] | None:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": "Pronto?"}]
        body = self._body(messages, tools) | {
            "stream": False,
            "options": self._options | {"num_predict": 1},
        }
        try:
            response = await self._http.post("/api/chat", json=body)
        except httpx.TransportError as exc:
            raise ModelError(MSG_UNAVAILABLE) from exc
        if response.status_code != 200:
            logger.warning(
                "ollama_status_error",
                extra={"status": response.status_code, "detail": _detail(response.text)},
            )
            raise ModelError(MSG_ERROR)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ModelError(MSG_INVALID) from exc
        return metrics_from(payload) if isinstance(payload, dict) else None
