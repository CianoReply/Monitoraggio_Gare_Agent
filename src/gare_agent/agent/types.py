from __future__ import annotations

from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

StopKind = Literal["answer", "tool_calls", "max_tokens", "refusal"]

TextListener = Callable[[str], None]

text_listener: ContextVar[TextListener | None] = ContextVar("text_listener", default=None)


class ModelError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool = False


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )


@dataclass(frozen=True)
class UserMessage:
    text: str


@dataclass(frozen=True)
class ModelTurn:
    text: str
    tool_calls: tuple[ToolCall, ...]
    stop: StopKind
    usage: Usage = field(default_factory=Usage)
    raw: Any = None
    thinking: str = ""
    metrics: dict[str, int] | None = None


@dataclass(frozen=True)
class ToolResults:
    results: tuple[ToolResult, ...]


@dataclass(frozen=True)
class Feedback:
    text: str


Entry = UserMessage | ModelTurn | ToolResults | Feedback

FEEDBACK_PREFIX = "[Controllo automatico di Radar Gare IT, non scritto dall'utente]"


def feedback_text(entry: Feedback) -> str:
    return f"{FEEDBACK_PREFIX}\n{entry.text}"


class ModelAdapter(Protocol):
    @property
    def label(self) -> str: ...

    async def complete(
        self, system: str, history: Sequence[Entry], tools: Sequence[ToolSpec]
    ) -> ModelTurn: ...

    async def aclose(self) -> None: ...
