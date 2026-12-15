from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sse_starlette import EventSourceResponse
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from gare_agent.agent.loop import MAX_QUESTION_CHARS, Agent, AgentResult
from gare_agent.agent.trace import new_id
from gare_agent.agent.types import Entry, ModelError, text_listener
from gare_agent.config import Settings

logger = logging.getLogger(__name__)

SERVE_HOST = "127.0.0.1"
LOOPBACK_HOSTS = ("localhost", "127.0.0.1")
MAX_BODY_BYTES = 16_384
MAX_CONVERSATIONS = 50
CONVERSATION_TTL_SECONDS = 3600.0
PING_SECONDS = 15
MAX_THINKING_CHARS = 20_000
MAX_TEXT_CHARS = 4_000
DELTA_EVENT = "answer_delta"

MSG_BUSY = "L'assistente sta già rispondendo a un'altra domanda. Riprova tra poco."
MSG_INTERNAL = "Si è verificato un errore interno dell'assistente. Riprova."
MSG_BAD_REQUEST = "Richiesta non valida."
MSG_TOO_LARGE = "Richiesta troppo grande."
MSG_MEDIA_TYPE = "Inviare la richiesta in formato JSON."
MSG_ORIGIN = "Origine della richiesta non ammessa."
MSG_QUESTION = f"Scrivi una domanda di al massimo {MAX_QUESTION_CHARS} caratteri."

AgentOpener = Callable[[Settings], AbstractAsyncContextManager[Agent]]
Clock = Callable[[], float]

_COMMON = ("seq", "ts", "event")
_STEP_FIELDS: dict[str, tuple[str, ...]] = {
    "run_started": ("model", "prompt_version"),
    "model_request": ("round",),
    "model_thinking": ("round", "thinking"),
    "model_response": ("round", "stop", "text", "elapsed_ms", "metrics"),
    "model_error": ("round", "message", "elapsed_ms"),
    "tool_call": ("round", "call_id", "name", "arguments"),
    "tool_result": ("round", "call_id", "name", "executed", "is_error", "elapsed_ms"),
    "grounding_check": ("round", "passed", "unknown"),
    "guard": ("round", "kind"),
    "feedback": ("round",),
    "nudge_confirmed": ("round",),
    "user_notice": ("notices",),
    "table_page": ("round", "call_id", "page", "rows", "is_error", "elapsed_ms"),
    "result_tables": ("round", "tables"),
    "run_finished": ("outcome", "elapsed_ms"),
    "run_cancelled": ("elapsed_ms",),
}


class AskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    conversation_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


def _clip(value: Any, limit: int) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "…"
    return value


def _result_details(content: Any) -> dict[str, Any]:
    if not isinstance(content, str):
        return {}
    try:
        body = json.loads(content)
    except ValueError:
        return {}
    if not isinstance(body, dict):
        return {}
    details: dict[str, Any] = {}
    for key in ("total", "count"):
        if isinstance(body.get(key), int):
            details["count"] = body[key]
            break
    if isinstance(body.get("search_mode"), str):
        details["search_mode"] = body["search_mode"]
    if isinstance(body.get("publication_number"), str):
        details["publication_number"] = body["publication_number"]
    return details


def stream_step(event: dict[str, Any]) -> dict[str, Any]:
    kind = event.get("event")
    step = {key: event.get(key) for key in _COMMON}
    for key in _STEP_FIELDS.get(str(kind), ()):
        if key in event:
            step[key] = event[key]
    if kind == "model_thinking":
        step["thinking"] = _clip(step.get("thinking"), MAX_THINKING_CHARS)
    elif kind == "model_response":
        step["text"] = _clip(step.get("text"), MAX_TEXT_CHARS)
        step["tool_calls"] = [c.get("name") for c in event.get("tool_calls") or []]
    elif kind == "tool_result":
        if event.get("is_error"):
            step["error"] = _clip(event.get("content"), 300)
        else:
            step.update(_result_details(event.get("content")))
    return step


def summary(result: AgentResult) -> dict[str, Any]:
    return {
        "trace_id": result.trace_id,
        "conversation_id": result.conversation_id,
        "outcome": result.outcome,
        "model": result.model,
        "prompt_version": result.prompt_version,
        "rounds": result.rounds,
        "tools": result.tool_names,
        "input_tokens": result.usage.input_tokens,
        "output_tokens": result.usage.output_tokens,
        "cost_usd": result.cost_usd,
        "elapsed_ms": result.elapsed_ms,
    }


def _sse(event: str, data: dict[str, Any]) -> dict[str, str]:
    return {"event": event, "data": json.dumps(data, ensure_ascii=False, default=str)}


class _QueueSink:
    def __init__(self, queue: asyncio.Queue[dict[str, Any] | None]) -> None:
        self._queue = queue

    def write(self, event: dict[str, Any]) -> None:
        self._queue.put_nowait(event)


@dataclass
class _Conversation:
    history: list[Entry]
    expires: float


@dataclass
class AgentService:
    agent: Agent
    clock: Clock = time.monotonic
    busy: bool = False
    warm_up: str = "off"
    conversations: OrderedDict[str, _Conversation] = field(default_factory=OrderedDict)

    def _purge(self) -> None:
        now = self.clock()
        for key in [k for k, c in self.conversations.items() if c.expires <= now]:
            del self.conversations[key]
        while len(self.conversations) > MAX_CONVERSATIONS:
            self.conversations.popitem(last=False)

    def _open(self, conversation_id: str | None) -> tuple[str, list[Entry], bool]:
        self._purge()
        if conversation_id and conversation_id in self.conversations:
            return conversation_id, list(self.conversations[conversation_id].history), False
        return new_id(), [], conversation_id is not None

    def _save(self, conversation_id: str, history: list[Entry]) -> None:
        self.conversations[conversation_id] = _Conversation(
            history, self.clock() + CONVERSATION_TTL_SECONDS
        )
        self.conversations.move_to_end(conversation_id)
        self._purge()

    async def stream(
        self, question: str, conversation_id: str | None
    ) -> AsyncIterator[dict[str, str]]:
        if self.busy:
            yield _sse("error", {"code": "busy", "message": MSG_BUSY})
            return
        self.busy = True
        try:
            async for item in self._run(question, conversation_id):
                yield item
        finally:
            self.busy = False

    async def _run(self, question: str, requested: str | None) -> AsyncIterator[dict[str, str]]:
        conversation_id, history, expired = self._open(requested)
        yield _sse("start", {"conversation_id": conversation_id, "expired": expired})
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        token = text_listener.set(
            lambda text: queue.put_nowait({"event": DELTA_EVENT, "text": text})
        )
        try:
            task = asyncio.create_task(
                self.agent.ask(
                    question,
                    history,
                    conversation_id=conversation_id,
                    listener=_QueueSink(queue),
                )
            )
        finally:
            text_listener.reset(token)
        task.add_done_callback(lambda _: queue.put_nowait(None))
        try:
            while (event := await queue.get()) is not None:
                if event.get("event") == DELTA_EVENT:
                    yield _sse("delta", {"text": event.get("text", "")})
                    continue
                yield _sse("step", stream_step(event))
            result = task.result()
        except Exception:
            logger.exception("agent_stream_failed")
            yield _sse("error", {"code": "internal", "message": MSG_INTERNAL})
            return
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        if result.outcome == "answer":
            self._save(conversation_id, result.history)
        yield _sse(
            "answer",
            {
                "text": result.answer,
                "outcome": result.outcome,
                "tables": [t.as_dict() for t in result.tables],
            },
        )
        yield _sse("done", summary(result))

    async def warm(self) -> None:
        self.warm_up = "running"
        try:
            await self.agent.warm_up()
        except ModelError as exc:
            self.warm_up = "failed"
            logger.warning("agent_warm_up_failed", extra={"reason": exc.message})
            return
        self.warm_up = "ready"


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status)


def _origin_allowed(origin: str | None) -> bool:
    if origin is None:
        return True
    parsed = urlparse(origin)
    return parsed.scheme in ("http", "https") and parsed.hostname in LOOPBACK_HOSTS


async def ask(request: Request) -> Response:
    if not _origin_allowed(request.headers.get("origin")):
        return _error(403, "forbidden_origin", MSG_ORIGIN)
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type != "application/json":
        return _error(415, "unsupported_media_type", MSG_MEDIA_TYPE)
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
        return _error(413, "too_large", MSG_TOO_LARGE)
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY_BYTES:
            return _error(413, "too_large", MSG_TOO_LARGE)
    try:
        body = AskBody.model_validate_json(raw)
    except ValidationError as exc:
        fields = {str(e["loc"][0]) for e in exc.errors() if e["loc"]}
        message = MSG_QUESTION if fields == {"question"} else MSG_BAD_REQUEST
        return _error(422, "validation_error", message)
    question = body.question.strip()
    if not question:
        return _error(422, "validation_error", MSG_QUESTION)
    service: AgentService = request.app.state.service
    return EventSourceResponse(
        service.stream(question, body.conversation_id),
        ping=PING_SECONDS,
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


async def health(request: Request) -> Response:
    service: AgentService = request.app.state.service
    return JSONResponse(
        {
            "status": "ok",
            "busy": service.busy,
            "model": service.agent.model_label,
            "prompt_version": service.agent.prompt_version,
            "warm_up": service.warm_up,
        },
        headers={"Cache-Control": "no-store"},
    )


def create_app(settings: Settings, opener: AgentOpener, clock: Clock = time.monotonic) -> Starlette:
    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async with opener(settings) as agent:
            service = AgentService(agent, clock)
            app.state.service = service
            warming = None
            if settings.ollama_warm_up and agent.model_label.startswith("ollama:"):
                warming = asyncio.create_task(service.warm())
            logger.info("agent_server_ready", extra={"model": agent.model_label})
            try:
                yield
            finally:
                if warming is not None and not warming.done():
                    warming.cancel()
                    with suppress(asyncio.CancelledError):
                        await warming

    return Starlette(
        routes=[
            Route("/agent/ask", ask, methods=["POST"]),
            Route("/agent/health", health, methods=["GET"]),
        ],
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=list(LOOPBACK_HOSTS))],
        lifespan=lifespan,
    )
