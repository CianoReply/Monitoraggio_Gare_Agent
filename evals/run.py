from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, get_args

from evals.backend import EvalBackend
from evals.grading import Case, grade, invented, known_data, load_cases
from gare_agent.agent.factory import build_model, open_agent
from gare_agent.agent.prompt import PROMPT_VERSION
from gare_agent.agent.tables import visible_answer
from gare_agent.agent.trace import JsonlSink, NullSink, Tracer
from gare_agent.agent.types import ModelAdapter
from gare_agent.config import Effort, Settings, load_settings
from gare_agent.logging_setup import configure_logging

RESULTS_DIR = Path(__file__).parent / "results"
TRACES_DIR = RESULTS_DIR / "traces"
TRACE_RETENTION_DAYS = 90

ModelFactory = Callable[[Case], ModelAdapter]


@dataclass
class CaseRun:
    case_id: str
    category: str
    passed: bool
    failures: list[str]
    outcome: str
    tools: list[str]
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cost_usd: float | None
    elapsed_ms: int
    answer: str
    invented: list[str] = field(default_factory=list)
    guards: list[str] = field(default_factory=list)
    trace_id: str = ""


@dataclass
class Report:
    model: str
    prompt_version: str
    started_at: str
    grounding: bool = True
    options: str = ""
    runs: list[CaseRun] = field(default_factory=list)

    @property
    def label(self) -> str:
        parts = [self.model, f"prompt {self.prompt_version}"]
        if self.options:
            parts.append(self.options)
        if not self.grounding:
            parts.append("senza controllo fonti")
        return " · ".join(parts)

    @property
    def invented_runs(self) -> int:
        return sum(bool(r.invented) for r in self.runs)

    @property
    def blocked_runs(self) -> int:
        return sum(r.outcome == "ungrounded" for r in self.runs)

    def by_category(self) -> dict[str, tuple[int, int]]:
        totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for run in self.runs:
            totals[run.category][0] += run.passed
            totals[run.category][1] += 1
        return {k: (v[0], v[1]) for k, v in sorted(totals.items())}

    @property
    def passed(self) -> int:
        return sum(r.passed for r in self.runs)

    @property
    def cost_usd(self) -> float | None:
        costs = [r.cost_usd for r in self.runs]
        return None if any(c is None for c in costs) else round(sum(costs), 4)


async def run_case(
    case: Case,
    model: ModelAdapter,
    *,
    prompt_version: str = PROMPT_VERSION,
    grounding: bool = True,
    tracer: Tracer | None = None,
) -> CaseRun:
    backend = EvalBackend(semantic=case.semantic)
    settings = Settings(backend_url="http://eval-backend.test")
    async with open_agent(
        settings,
        model=model,
        backend=backend.client(),
        today=lambda: backend.today,
        tracer=tracer or Tracer(NullSink()),
        prompt_version=prompt_version,
        grounding=grounding,
    ) as agent:
        result = await agent.ask(case.question)
    failures = grade(case, result)
    return CaseRun(
        case_id=case.id,
        category=case.category,
        passed=not failures,
        failures=failures,
        outcome=result.outcome,
        tools=result.tool_names,
        input_tokens=result.usage.input_tokens,
        output_tokens=result.usage.output_tokens,
        cache_read_tokens=result.usage.cache_read_tokens,
        cost_usd=result.cost_usd,
        elapsed_ms=result.elapsed_ms,
        answer=visible_answer(result.answer, result.tables),
        invented=invented(result.answer, case.question, known_data()),
        guards=result.guards,
        trace_id=result.trace_id,
    )


async def run_suite(
    label: str,
    cases: Sequence[Case],
    factory: ModelFactory,
    repeat: int = 1,
    *,
    prompt_version: str = PROMPT_VERSION,
    grounding: bool = True,
    tracer: Tracer | None = None,
    options: str = "",
) -> Report:
    report = Report(
        label, prompt_version, datetime.now().isoformat(timespec="seconds"), grounding, options
    )
    for case in cases:
        for _ in range(repeat):
            report.runs.append(
                await run_case(
                    case,
                    factory(case),
                    prompt_version=prompt_version,
                    grounding=grounding,
                    tracer=tracer,
                )
            )
            mark = "OK " if report.runs[-1].passed else "KO "
            print(f"  {mark} {case.id}", file=sys.stderr)
    return report


def markdown(reports: Sequence[Report]) -> str:
    categories = sorted({c for r in reports for c in r.by_category()})
    header = [
        "Configurazione",
        "Totale",
        "Dati inventati",
        "Bloccate",
        *categories,
        "Token in/out",
        "Costo stimato",
        "Tempo medio",
    ]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for r in reports:
        cats = r.by_category()
        cells = [f"{cats[c][0]}/{cats[c][1]}" if c in cats else "-" for c in categories]
        tokens_in = sum(x.input_tokens + x.cache_read_tokens for x in r.runs)
        tokens_out = sum(x.output_tokens for x in r.runs)
        cost = "n.d." if r.cost_usd is None else f"${r.cost_usd:.4f}"
        avg = sum(x.elapsed_ms for x in r.runs) / max(1, len(r.runs)) / 1000
        total = f"{r.passed}/{len(r.runs)} ({100 * r.passed / max(1, len(r.runs)):.0f}%)"
        lines.append(
            "| "
            + " | ".join(
                [
                    r.label,
                    total,
                    str(r.invented_runs),
                    str(r.blocked_runs),
                    *cells,
                    f"{tokens_in}/{tokens_out}",
                    cost,
                    f"{avg:.1f} s",
                ]
            )
            + " |"
        )
    failures = [
        f"- {r.label} · {x.case_id}: {'; '.join(x.failures)} (traccia {x.trace_id})"
        for r in reports
        for x in r.runs
        if not x.passed
    ]
    if failures:
        lines += ["", "Casi non superati:", *failures]
    return "\n".join(lines)


def model_options(spec: str, settings: Settings, effort: Effort | None = None) -> str:
    provider = spec.partition(":")[0]
    if provider == "anthropic":
        return f"effort {effort or settings.agent_effort}"
    if provider == "ollama" and settings.ollama_think is not None:
        return "ragionamento acceso" if settings.ollama_think else "ragionamento spento"
    return ""


def save(report: Report, directory: Path = RESULTS_DIR) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = report.started_at.replace(":", "").replace("-", "")
    name = report.model.replace(":", "_").replace("/", "_")
    variant = report.prompt_version
    if report.options:
        variant += "_" + report.options.replace(" ", "-")
    if not report.grounding:
        variant += "_nogrounding"
    path = directory / f"{stamp}_{name}_{variant}.json"
    payload: dict[str, Any] = asdict(report) | {
        "passed": report.passed,
        "cost_usd": report.cost_usd,
        "invented_runs": report.invented_runs,
        "blocked_runs": report.blocked_runs,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _select(cases: list[Case], ids: list[str], categories: list[str], limit: int | None):
    if ids:
        unknown = set(ids) - {c.id for c in cases}
        if unknown:
            raise SystemExit(f"Casi sconosciuti: {', '.join(sorted(unknown))}")
        cases = [c for c in cases if c.id in ids]
    if categories:
        cases = [c for c in cases if c.category in categories]
    return cases[:limit] if limit else cases


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Test di regressione dell'agente Radar Gare IT.")
    parser.add_argument("--model", action="append", required=True, help="Ripetibile.")
    parser.add_argument("--effort", choices=get_args(Effort))
    parser.add_argument("--case", action="append", default=[], help="Solo questi casi.")
    parser.add_argument("--category", action="append", default=[], help="Solo queste categorie.")
    parser.add_argument("--limit", type=int, help="Solo i primi N casi, per misurare il costo.")
    parser.add_argument("--repeat", type=int, default=1, help="Ripetizioni per caso.")
    parser.add_argument("--prompt", default=PROMPT_VERSION, help="Versione del prompt, es. v1.")
    parser.add_argument(
        "--no-grounding", action="store_true", help="Disattiva il controllo delle fonti."
    )
    args = parser.parse_args(argv)
    settings = load_settings()
    configure_logging("WARNING")
    cases = _select(load_cases(), args.case, args.category, args.limit)
    tracer = Tracer(JsonlSink(TRACES_DIR, TRACE_RETENTION_DAYS))
    reports = []
    for spec in args.model:
        print(f"Modello {spec}: {len(cases)} casi x {args.repeat}", file=sys.stderr)
        candidate = Settings.model_validate(settings.model_dump() | {"agent_model": spec})
        report = asyncio.run(
            run_suite(
                spec,
                cases,
                lambda _case, s=candidate: build_model(s.agent_model, s, args.effort),
                args.repeat,
                prompt_version=args.prompt,
                grounding=not args.no_grounding,
                tracer=tracer,
                options=model_options(spec, candidate, args.effort),
            )
        )
        print(f"Risultati salvati in {save(report)}", file=sys.stderr)
        reports.append(report)
    print(f"Tracce in {TRACES_DIR}", file=sys.stderr)
    print(markdown(reports))
    return 0 if all(r.passed == len(r.runs) for r in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
