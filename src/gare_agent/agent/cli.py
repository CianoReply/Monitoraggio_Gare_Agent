from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, get_args

from pydantic import ValidationError

from gare_agent.agent.factory import open_agent
from gare_agent.agent.loop import AgentResult
from gare_agent.agent.tables import visible_answer
from gare_agent.agent.trace import is_trace_id, new_id, read_trace
from gare_agent.agent.types import Entry
from gare_agent.config import Effort, Settings, load_settings
from gare_agent.logging_setup import configure_logging

EXIT_WORDS = {"esci", "exit", "quit"}
EXCERPT_CHARS = 300
_COMMON = {"schema", "ts", "trace_id", "conversation_id", "seq", "event"}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gare-agent",
        description="Assistente in sola lettura su Radar Gare IT.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    ask = commands.add_parser("ask", help="Fa una domanda e stampa la risposta.")
    ask.add_argument("question", help="La domanda, tra virgolette.")
    chat = commands.add_parser("chat", help="Conversazione interattiva (scrivi 'esci' per uscire).")
    for command in (ask, chat):
        command.add_argument("--model", help="anthropic:<modello> oppure ollama:<modello>.")
        command.add_argument("--effort", choices=get_args(Effort), help="Solo per Claude.")
        command.add_argument(
            "--details", action="store_true", help="Mostra strumenti usati, token e costo stimato."
        )
    serve = commands.add_parser(
        "serve", help="Avvia il servizio HTTP locale per il frontend (solo 127.0.0.1)."
    )
    serve.add_argument("--model", help="anthropic:<modello> oppure ollama:<modello>.")
    serve.add_argument("--effort", choices=get_args(Effort), help="Solo per Claude.")
    serve.add_argument("--port", type=int, help="Porta locale (predefinita 8100).")
    trace = commands.add_parser("trace", help="Mostra la traccia completa di una domanda.")
    trace.add_argument("trace_id", help="L'identificativo mostrato con --details.")
    trace.add_argument("--json", action="store_true", help="Stampa gli eventi in JSON.")
    return parser


def _details(result: AgentResult) -> str:
    tools = ", ".join(result.tool_names) or "nessuno"
    cost = result.cost_usd
    cost_text = "n.d." if cost is None else f"${cost:.4f}"
    return (
        f"[{result.model} · prompt {result.prompt_version} · esito {result.outcome} · "
        f"strumenti: {tools} · token {result.usage.input_tokens} in, "
        f"{result.usage.cache_read_tokens} da cache, {result.usage.output_tokens} out · "
        f"costo stimato {cost_text} · {result.elapsed_ms / 1000:.1f} s · "
        f"traccia {result.trace_id}]"
    )


def _print(result: AgentResult, details: bool) -> None:
    print(visible_answer(result.answer, result.tables), flush=True)
    if details:
        print(_details(result), file=sys.stderr)


async def _ask(settings: Settings, args: argparse.Namespace) -> int:
    async with open_agent(settings, effort=args.effort) as agent:
        result = await agent.ask(args.question)
    _print(result, args.details)
    return 0 if result.outcome == "answer" else 1


async def _chat(settings: Settings, args: argparse.Namespace) -> int:
    history: list[Entry] = []
    conversation_id = new_id()
    async with open_agent(settings, effort=args.effort) as agent:
        print("Radar Gare IT – assistente in sola lettura. Scrivi 'esci' per terminare.")
        while True:
            try:
                question = (await asyncio.to_thread(input, "\nTu: ")).strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
            if question.lower() in EXIT_WORDS:
                return 0
            if not question:
                continue
            result = await agent.ask(question, history, conversation_id=conversation_id)
            print()
            _print(result, args.details)
            if result.outcome == "answer":
                history = result.history


def _excerpt(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= EXCERPT_CHARS else text[:EXCERPT_CHARS] + "…"


def _describe(event: dict[str, Any]) -> str:
    kind = event.get("event")
    if kind == "run_started":
        detail = f"{event.get('model')} · prompt {event.get('prompt_version')} · domanda: "
        return detail + _excerpt(event.get("question"))
    if kind == "model_request":
        return f"passaggio {event.get('round')} · {event.get('entries')} messaggi"
    if kind == "model_response":
        calls = ", ".join(c.get("name", "?") for c in event.get("tool_calls") or []) or "nessuno"
        usage = event.get("usage") or {}
        return (
            f"stop {event.get('stop')} · strumenti: {calls} · token "
            f"{usage.get('input_tokens')} in, {usage.get('output_tokens')} out · "
            f"{event.get('elapsed_ms')} ms · testo: {_excerpt(event.get('text') or '')}"
        )
    if kind == "tool_call":
        return f"{event.get('call_id')} {event.get('name')} {_excerpt(event.get('arguments'))}"
    if kind == "tool_result":
        state = "errore" if event.get("is_error") else "ok"
        return (
            f"{event.get('call_id')} {event.get('name')} · {state} · {event.get('chars')} "
            f"caratteri · {event.get('elapsed_ms')} ms · {_excerpt(event.get('content'))}"
        )
    if kind == "guard":
        extra = {k: v for k, v in event.items() if k not in _COMMON | {"kind", "round"}}
        return f"{event.get('kind')} {_excerpt(extra) if extra else ''}".strip()
    if kind == "grounding_check":
        state = "superato" if event.get("passed") else "NON superato"
        return f"{state} · non trovati: {_excerpt(event.get('unknown'))}"
    if kind == "run_finished":
        return (
            f"esito {event.get('outcome')} · controlli: {event.get('guards')} · "
            f"{event.get('elapsed_ms')} ms · risposta: {_excerpt(event.get('answer'))}"
        )
    extra = {k: v for k, v in event.items() if k not in _COMMON}
    return _excerpt(extra)


def _show_trace(settings: Settings, args: argparse.Namespace) -> int:
    if not is_trace_id(args.trace_id):
        print("Identificativo di traccia non valido.", file=sys.stderr)
        return 2
    events = read_trace(Path(settings.trace_dir), args.trace_id)
    if not events:
        print(
            "Traccia non trovata (forse è scaduta o le tracce sono disattivate).", file=sys.stderr
        )
        return 1
    for event in events:
        if args.json:
            print(json.dumps(event, ensure_ascii=False))
        else:
            print(f"#{event.get('seq')} {event.get('ts')} {event.get('event')}: {_describe(event)}")
    return 0


def _serve(settings: Settings, args: argparse.Namespace) -> int:
    import uvicorn

    from gare_agent.agent.server import SERVE_HOST, create_app

    def opener(current: Settings):
        return open_agent(current, effort=args.effort)

    app = create_app(settings, opener)
    print(
        f"Assistente in ascolto su http://{SERVE_HOST}:{settings.serve_port} "
        f"con {settings.agent_model}. Ctrl+C per fermarlo.",
        file=sys.stderr,
    )
    uvicorn.run(app, host=SERVE_HOST, port=settings.serve_port, log_config=None)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = _parser().parse_args(argv)
    try:
        settings = load_settings()
        overrides: dict[str, Any] = {}
        if model := getattr(args, "model", None):
            overrides["agent_model"] = model
        if port := getattr(args, "port", None):
            overrides["serve_port"] = port
        if overrides:
            settings = Settings.model_validate(settings.model_dump() | overrides)
    except ValidationError as exc:
        messages = "; ".join(str(e["msg"]) for e in exc.errors())
        print(f"Configurazione non valida: {messages}", file=sys.stderr)
        return 2
    configure_logging(settings.log_level)
    if args.command == "trace":
        return _show_trace(settings, args)
    if args.command == "serve":
        return _serve(settings, args)
    runner = _ask if args.command == "ask" else _chat
    return asyncio.run(runner(settings, args))


if __name__ == "__main__":
    raise SystemExit(main())
