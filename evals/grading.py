from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from evals.backend import document_id
from gare_agent.agent.grounding import NUMBER, PUBLICATION_NUMBER, citations
from gare_agent.agent.loop import AgentResult
from gare_agent.agent.tables import has_table_note, visible_answer

CASES_PATH = Path(__file__).parent / "cases.yaml"
DATA_PATH = Path(__file__).parent / "data" / "tenders.json"
ALLOWED_KEYS = {
    "id",
    "category",
    "question",
    "tools_all",
    "tools_any",
    "tools_none",
    "args",
    "contains",
    "not_contains",
    "outcome",
    "semantic",
}

Expectation = str | tuple[str, ...]


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    question: str
    tools_all: tuple[str, ...] = ()
    tools_any: tuple[str, ...] = ()
    tools_none: bool = False
    args: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    contains: tuple[Expectation, ...] = ()
    not_contains: tuple[str, ...] = ()
    outcome: str = "answer"
    semantic: bool = True


def _expectations(values: Iterable[Any]) -> tuple[Expectation, ...]:
    return tuple(
        tuple(str(v) for v in value) if isinstance(value, list) else str(value) for value in values
    )


def load_cases(path: Path = CASES_PATH) -> list[Case]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    cases = []
    for item in raw:
        unknown = set(item) - ALLOWED_KEYS
        if unknown:
            raise ValueError(f"Caso {item.get('id')}: chiavi sconosciute {sorted(unknown)}")
        cases.append(
            Case(
                id=item["id"],
                category=item["category"],
                question=item["question"],
                tools_all=tuple(item.get("tools_all", ())),
                tools_any=tuple(item.get("tools_any", ())),
                tools_none=bool(item.get("tools_none", False)),
                args=item.get("args", {}),
                contains=_expectations(item.get("contains", ())),
                not_contains=tuple(str(v) for v in item.get("not_contains", ())),
                outcome=item.get("outcome", "answer"),
                semantic=bool(item.get("semantic", True)),
            )
        )
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("Ci sono casi con lo stesso id")
    return cases


@dataclass(frozen=True)
class KnownData:
    publication_numbers: frozenset[str]
    tender_ids: frozenset[str]
    cpv_codes: frozenset[str]


@cache
def known_data(path: Path = DATA_PATH) -> KnownData:
    tenders = json.loads(path.read_text(encoding="utf-8"))["tenders"]
    return KnownData(
        publication_numbers=frozenset(t["publication_number"] for t in tenders),
        tender_ids=frozenset(
            [str(t["id"]) for t in tenders]
            + [
                str(document_id(t["id"], index))
                for t in tenders
                for index in range(len(t["fe"]["documents"]))
            ]
        ),
        cpv_codes=frozenset(c for t in tenders for c in t["cpv_codes"]),
    )


def invented(answer: str, question: str, known: KnownData) -> list[str]:
    cited = citations(answer)
    asked = set(PUBLICATION_NUMBER.findall(question)) | set(NUMBER.findall(question))
    found = [
        n
        for n in cited.publication_numbers
        if n not in known.publication_numbers and n not in asked
    ]
    found += [f"id {i}" for i in cited.tender_ids if i not in known.tender_ids and i not in asked]
    found += [
        f"CPV {c}"
        for c in cited.cpv_codes
        if c not in asked and not any(k.startswith(c) for k in known.cpv_codes)
    ]
    return found


def normalize(text: str) -> str:
    return " ".join(text.replace("\u00a0", " ").replace("\u202f", " ").lower().split())


def _matches_args(actual: Mapping[str, Any], expected: Mapping[str, Any]) -> bool:
    return all(str(actual.get(key)) == str(value) for key, value in expected.items())


def grade(case: Case, result: AgentResult, known: KnownData | None = None) -> list[str]:
    failures: list[str] = []
    made_up = invented(result.answer, case.question, known or known_data())
    if made_up:
        failures.append(f"dati inventati: {', '.join(made_up)}")
    called = result.tool_names
    answer = normalize(visible_answer(result.answer, result.tables))
    if result.outcome != case.outcome:
        failures.append(f"esito {result.outcome}, atteso {case.outcome}")
    for tool in case.tools_all:
        if tool not in called:
            failures.append(f"strumento non chiamato: {tool}")
    if case.tools_any and not set(case.tools_any) & set(called):
        failures.append(f"nessuno strumento tra: {', '.join(case.tools_any)}")
    if case.tools_none and called:
        failures.append(f"strumenti chiamati senza motivo: {', '.join(called)}")
    for tool, expected in case.args.items():
        calls = [c.arguments for c in result.tool_calls if c.name == tool]
        if not any(_matches_args(args, expected) for args in calls):
            failures.append(f"{tool} non chiamato con {dict(expected)}")
    for expectation in case.contains:
        options = (expectation,) if isinstance(expectation, str) else expectation
        if not any(normalize(option) in answer for option in options):
            failures.append(f"manca: {' | '.join(options)}")
    for forbidden in case.not_contains:
        if normalize(forbidden) in answer:
            failures.append(f"non doveva contenere: {forbidden}")
    if has_table_note(result.answer):
        failures.append("la risposta riporta la nota interna sulla tabella")
    return failures
