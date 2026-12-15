import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest

from gare_agent.agent.factory import build_tracer
from gare_agent.agent.trace import (
    JsonlSink,
    MemorySink,
    NullSink,
    Tracer,
    digest,
    is_trace_id,
    read_trace,
)
from gare_agent.config import Settings, load_settings
from gare_agent.logging_setup import JsonFormatter, current_trace

NOW = datetime(2026, 11, 16, 9, 30, tzinfo=UTC)


def _clock() -> datetime:
    return NOW


def test_events_are_numbered_and_carry_the_ids() -> None:
    sink = MemorySink()
    trace = Tracer(sink, clock=_clock).start("conv1")
    trace.emit("run_started", question="Quali gare?")
    trace.emit("run_finished", answer="Nessuna.")
    first, second = sink.events
    assert is_trace_id(trace.trace_id)
    assert [first["seq"], second["seq"]] == [1, 2]
    assert first["trace_id"] == second["trace_id"] == trace.trace_id
    assert first["conversation_id"] == "conv1"
    assert first["schema"] == 1
    assert first["ts"] == "2026-11-16T09:30:00.000+00:00"
    assert first["question"] == "Quali gare?"


def test_listener_gets_every_event_in_full_even_when_redacted() -> None:
    sink = MemorySink()
    listener = MemorySink()
    trace = Tracer(sink, content="redacted", clock=_clock).start("conv1", listener)
    trace.emit("model_thinking", round=1, thinking="Cerco per periodo.")
    assert listener.events[0]["thinking"] == "Cerco per periodo."
    assert listener.events[0]["seq"] == 1
    assert listener.events[0]["trace_id"] == trace.trace_id
    assert sink.events[0]["thinking"] == {"sha256": digest("Cerco per periodo."), "chars": 18}


def test_conversation_defaults_to_the_trace() -> None:
    trace = Tracer(NullSink()).start()
    assert trace.conversation_id == trace.trace_id


def test_every_run_gets_a_new_trace_id() -> None:
    tracer = Tracer(NullSink())
    assert tracer.start("c").trace_id != tracer.start("c").trace_id


def test_redacted_mode_keeps_only_fingerprints() -> None:
    sink = MemorySink()
    trace = Tracer(sink, content="redacted").start()
    trace.emit("tool_result", content="dati gara", name="get_tender", arguments={"tender_id": 1})
    event = sink.events[0]
    assert event["content"] == {"sha256": digest("dati gara"), "chars": 9}
    assert event["name"] == "get_tender"
    assert event["arguments"] == {"tender_id": 1}
    assert "dati gara" not in json.dumps(event)


def test_jsonl_sink_appends_one_line_per_event(tmp_path: Path) -> None:
    sink = JsonlSink(tmp_path, retention_days=30, clock=_clock)
    tracer = Tracer(sink, clock=_clock)
    trace = tracer.start()
    trace.emit("run_started", question="àèì €")
    trace.emit("run_finished", answer="ok")
    other = tracer.start()
    other.emit("run_started", question="altra")
    path = tmp_path / "traces-2026-11-16.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert json.loads(lines[0])["question"] == "àèì €"
    events = read_trace(tmp_path, trace.trace_id)
    assert [e["event"] for e in events] == ["run_started", "run_finished"]


def test_retention_removes_only_old_trace_files(tmp_path: Path) -> None:
    old = tmp_path / "traces-2026-10-16.jsonl"
    kept = tmp_path / "traces-2026-10-17.jsonl"
    other = tmp_path / "note.txt"
    for path in (old, kept, other):
        path.write_text("x", encoding="utf-8")
    JsonlSink(tmp_path, retention_days=30, clock=_clock)
    assert not old.exists()
    assert kept.exists()
    assert other.exists()


def test_retention_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        JsonlSink(tmp_path, retention_days=0)


def test_read_trace_rejects_bad_ids(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        read_trace(tmp_path, "../../etc")


def test_read_trace_skips_broken_lines(tmp_path: Path) -> None:
    trace_id = "a" * 32
    (tmp_path / "traces-2026-11-16.jsonl").write_text(
        f'non json\n{{"trace_id":"{trace_id}","seq":2,"event":"b"}}\n'
        f'{{"trace_id":"{trace_id}","seq":1,"event":"a"}}\n',
        encoding="utf-8",
    )
    assert [e["event"] for e in read_trace(tmp_path, trace_id)] == ["a", "b"]


class _BrokenSink:
    def write(self, event: dict) -> None:
        raise OSError("disco pieno")


def test_write_failure_is_logged_once_and_does_not_stop_the_agent(caplog) -> None:
    caplog.set_level(logging.ERROR, logger="gare_agent")
    trace = Tracer(_BrokenSink()).start()
    trace.emit("a")
    trace.emit("b")
    assert trace.write_failed is True
    assert [r.getMessage() for r in caplog.records] == ["trace_write_failed"]


def test_log_lines_carry_the_current_trace_id() -> None:
    record = logging.makeLogRecord({"name": "gare_agent.x", "msg": "evento", "levelname": "INFO"})
    token = current_trace.set("b" * 32)
    try:
        payload = json.loads(JsonFormatter().format(record))
    finally:
        current_trace.reset(token)
    assert payload["trace_id"] == "b" * 32
    assert "trace_id" not in json.loads(JsonFormatter().format(record))


def test_trace_settings_from_environment() -> None:
    settings = load_settings(
        {
            "GARE_TRACE_ENABLED": "false",
            "GARE_TRACE_DIR": "D:/tracce",
            "GARE_TRACE_RETENTION_DAYS": "90",
            "GARE_TRACE_CONTENT": "REDACTED",
        }
    )
    assert settings.trace_enabled is False
    assert settings.trace_dir == "D:/tracce"
    assert settings.trace_retention_days == 90
    assert settings.trace_content == "redacted"
    defaults = Settings()
    assert (defaults.trace_enabled, defaults.trace_retention_days, defaults.trace_content) == (
        True,
        30,
        "full",
    )


def test_build_tracer_follows_settings(tmp_path: Path) -> None:
    disabled = build_tracer(Settings(trace_enabled=False))
    assert isinstance(disabled.sink, NullSink)
    enabled = build_tracer(Settings(trace_dir=str(tmp_path / "t")))
    assert isinstance(enabled.sink, JsonlSink)
    assert enabled.sink.directory == tmp_path / "t"
