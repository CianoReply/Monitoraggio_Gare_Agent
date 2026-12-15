from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from gare_agent.config import TraceContent

SCHEMA_VERSION = 1
REDACTED_FIELDS = frozenset({"question", "answer", "text", "content", "feedback", "thinking"})
_FILE_NAME = re.compile(r"^traces-(\d{4}-\d{2}-\d{2})\.jsonl$")
_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def new_id() -> str:
    return uuid.uuid4().hex


class TraceSink(Protocol):
    def write(self, event: dict[str, Any]) -> None: ...


class NullSink:
    def write(self, event: dict[str, Any]) -> None:
        return None


class MemorySink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def write(self, event: dict[str, Any]) -> None:
        self.events.append(event)


class JsonlSink:
    def __init__(self, directory: Path, retention_days: int, clock: Clock = utc_now) -> None:
        if retention_days < 1:
            raise ValueError("La conservazione delle tracce deve essere di almeno un giorno")
        self.directory = directory
        self._retention_days = retention_days
        self._clock = clock
        directory.mkdir(parents=True, exist_ok=True)
        self.purge()

    def path_for(self, day: date) -> Path:
        return self.directory / f"traces-{day.isoformat()}.jsonl"

    def write(self, event: dict[str, Any]) -> None:
        line = json.dumps(event, ensure_ascii=False, default=str, separators=(",", ":"))
        path = self.path_for(self._clock().date())
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")

    def purge(self) -> list[Path]:
        oldest = self._clock().date() - timedelta(days=self._retention_days)
        removed = []
        for path in sorted(self.directory.glob("traces-*.jsonl")):
            match = _FILE_NAME.match(path.name)
            if match and date.fromisoformat(match.group(1)) < oldest:
                path.unlink()
                removed.append(path)
        if removed:
            logger.info("traces_purged", extra={"files": len(removed)})
        return removed


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        return {"sha256": digest(value), "chars": len(value)}
    return value


class Trace:
    def __init__(
        self,
        sink: TraceSink,
        content: TraceContent,
        trace_id: str,
        conversation_id: str,
        clock: Clock,
        listener: TraceSink | None = None,
    ) -> None:
        self._sink = sink
        self._listener = listener
        self._content = content
        self._clock = clock
        self.trace_id = trace_id
        self.conversation_id = conversation_id
        self.seq = 0
        self.write_failed = False

    def emit(self, event: str, **fields: Any) -> None:
        self.seq += 1
        header = {
            "schema": SCHEMA_VERSION,
            "ts": self._clock().isoformat(timespec="milliseconds"),
            "trace_id": self.trace_id,
            "conversation_id": self.conversation_id,
            "seq": self.seq,
            "event": event,
        }
        if self._listener is not None:
            self._listener.write(header | fields)
        if self._content == "redacted":
            fields = {k: _redact(v) if k in REDACTED_FIELDS else v for k, v in fields.items()}
        record = header | fields
        try:
            self._sink.write(record)
        except OSError as exc:
            if not self.write_failed:
                logger.error(
                    "trace_write_failed",
                    extra={"trace_id": self.trace_id, "error": type(exc).__name__},
                )
            self.write_failed = True


class Tracer:
    def __init__(
        self, sink: TraceSink, content: TraceContent = "full", clock: Clock = utc_now
    ) -> None:
        self.sink = sink
        self._content = content
        self._clock = clock

    def start(self, conversation_id: str | None = None, listener: TraceSink | None = None) -> Trace:
        trace_id = new_id()
        return Trace(
            self.sink,
            self._content,
            trace_id,
            conversation_id or trace_id,
            self._clock,
            listener,
        )


def is_trace_id(value: str) -> bool:
    return bool(_TRACE_ID.match(value))


def read_trace(directory: Path, trace_id: str) -> list[dict[str, Any]]:
    if not is_trace_id(trace_id):
        raise ValueError("Identificativo di traccia non valido")
    events = [e for e in _events(directory) if e.get("trace_id") == trace_id]
    return sorted(events, key=lambda e: e.get("seq", 0))


def _events(directory: Path) -> Iterator[dict[str, Any]]:
    for path in sorted(directory.glob("traces-*.jsonl"), reverse=True):
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    yield event
