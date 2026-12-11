from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from typing import get_args

from pydantic import ValidationError

from gare_agent.agent.factory import open_agent
from gare_agent.agent.loop import AgentResult
from gare_agent.agent.types import Entry
from gare_agent.config import Effort, Settings, load_settings
from gare_agent.logging_setup import configure_logging

EXIT_WORDS = {"esci", "exit", "quit"}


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
    return parser


def _details(result: AgentResult) -> str:
    tools = ", ".join(result.tool_names) or "nessuno"
    cost = result.cost_usd
    cost_text = "n.d." if cost is None else f"${cost:.4f}"
    return (
        f"[{result.model} · prompt {result.prompt_version} · esito {result.outcome} · "
        f"strumenti: {tools} · token {result.usage.input_tokens} in, "
        f"{result.usage.cache_read_tokens} da cache, {result.usage.output_tokens} out · "
        f"costo stimato {cost_text} · {result.elapsed_ms / 1000:.1f} s]"
    )


def _print(result: AgentResult, details: bool) -> None:
    print(result.answer, flush=True)
    if details:
        print(_details(result), file=sys.stderr)


async def _ask(settings: Settings, args: argparse.Namespace) -> int:
    async with open_agent(settings, effort=args.effort) as agent:
        result = await agent.ask(args.question)
    _print(result, args.details)
    return 0 if result.outcome == "answer" else 1


async def _chat(settings: Settings, args: argparse.Namespace) -> int:
    history: list[Entry] = []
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
            result = await agent.ask(question, history)
            print()
            _print(result, args.details)
            if result.outcome == "answer":
                history = result.history


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = _parser().parse_args(argv)
    try:
        settings = load_settings()
        if args.model:
            settings = Settings.model_validate(settings.model_dump() | {"agent_model": args.model})
    except ValidationError as exc:
        messages = "; ".join(str(e["msg"]) for e in exc.errors())
        print(f"Configurazione non valida: {messages}", file=sys.stderr)
        return 2
    configure_logging(settings.log_level)
    runner = _ask if args.command == "ask" else _chat
    return asyncio.run(runner(settings, args))


if __name__ == "__main__":
    raise SystemExit(main())
