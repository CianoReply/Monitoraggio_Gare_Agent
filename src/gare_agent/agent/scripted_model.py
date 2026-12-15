from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from gare_agent.agent.types import (
    Entry,
    ModelError,
    ModelTurn,
    ToolCall,
    ToolSpec,
    Usage,
    text_listener,
)

Step = ModelTurn | ModelError | Callable[[Sequence[Entry]], ModelTurn]


def answer(text: str, tokens: int = 10) -> ModelTurn:
    return ModelTurn(text=text, tool_calls=(), stop="answer", usage=Usage(tokens, tokens))


def call(*calls: tuple[str, dict[str, Any]], text: str = "", tokens: int = 10) -> ModelTurn:
    return ModelTurn(
        text=text,
        tool_calls=tuple(
            ToolCall(id=f"t{i}_{name}", name=name, arguments=args)
            for i, (name, args) in enumerate(calls)
        ),
        stop="tool_calls",
        usage=Usage(tokens, tokens),
    )


@dataclass
class Request:
    system: str
    history: list[Entry]
    tools: list[ToolSpec]


@dataclass
class ScriptedModel:
    steps: list[Step]
    requests: list[Request] = field(default_factory=list)
    closed: bool = False

    @property
    def label(self) -> str:
        return "scripted:test"

    async def aclose(self) -> None:
        self.closed = True

    async def complete(
        self, system: str, history: Sequence[Entry], tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        self.requests.append(Request(system, list(history), list(tools)))
        if not self.steps:
            raise AssertionError("Il modello finto non ha altri passi")
        step = self.steps.pop(0)
        if isinstance(step, ModelError):
            raise step
        turn = step(history) if callable(step) and not isinstance(step, ModelTurn) else step
        listener = text_listener.get()
        if listener is not None and turn.text:
            for word in turn.text.split(" "):
                listener(word + " ")
        return turn
