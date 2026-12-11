from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from gare_agent.agent.types import Entry, ModelTurn, ToolResults, UserMessage

PUBLICATION_NUMBER = re.compile(r"(?<![\d-])(\d{5,8}-\d{4})(?![\d-])")
TENDER_ID = re.compile(
    r"\bid\b(?:\s+(?:della\s+)?gara)?[\s:#=*]*(?:n\.?\s*|n°\s*)?(\d{1,10})\b", re.I
)
CPV_MENTION = re.compile(r"\bcpv\b[^\d\n]{0,20}(\d{5,8})", re.I)
CPV_FULL = re.compile(r"(?<![\d-])(\d{8})-\d(?!\d)")
NUMBER = re.compile(r"\d+")
_ID_KEYS = frozenset({"id", "tender_id"})
_ID_HEADERS = frozenset({"id", "id gara"})

NO_TOOLS_FEEDBACK = (
    "Hai risposto senza consultare nessuno strumento. Se la domanda chiede informazioni su gare, "
    "scadenze, enti, decisioni, report o il quadro generale, chiama prima lo strumento adatto e "
    "rispondi solo con i dati che restituisce. Se invece la domanda è fuori ambito, oppure chiede "
    "di fare un'azione (mettere in osservazione, decidere, verificare un report, avviare il "
    "monitoraggio), la tua risposta era giusta: ripetila senza chiamare strumenti."
)


@dataclass(frozen=True)
class Citations:
    publication_numbers: tuple[str, ...] = ()
    tender_ids: tuple[str, ...] = ()
    cpv_codes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, list[str]]:
        return {
            "publication_numbers": list(self.publication_numbers),
            "tender_ids": list(self.tender_ids),
            "cpv_codes": list(self.cpv_codes),
        }

    def __bool__(self) -> bool:
        return bool(self.publication_numbers or self.tender_ids or self.cpv_codes)


@dataclass(frozen=True)
class GroundingReport:
    cited: Citations
    unknown: Citations
    used_tools: bool

    @property
    def ok(self) -> bool:
        return not self.unknown

    def feedback(self) -> str:
        parts = []
        if self.unknown.publication_numbers:
            parts.append("numeri di pubblicazione " + ", ".join(self.unknown.publication_numbers))
        if self.unknown.tender_ids:
            parts.append("id " + ", ".join(self.unknown.tender_ids))
        if self.unknown.cpv_codes:
            parts.append("codici CPV " + ", ".join(self.unknown.cpv_codes))
        return (
            "La tua risposta cita dati che non compaiono nei risultati degli strumenti di questa "
            f"conversazione: {'; '.join(parts)}. Non inventare dati. Chiama lo strumento adatto "
            "per verificarli oppure riscrivi la risposta senza quei dati, dicendo chiaramente "
            "cosa non hai trovato."
        )


@dataclass
class Sources:
    publication_numbers: set[str] = field(default_factory=set)
    tender_ids: set[str] = field(default_factory=set)
    cpv_codes: set[str] = field(default_factory=set)
    numbers: set[str] = field(default_factory=set)
    used_tools: bool = False

    def allows_cpv(self, code: str) -> bool:
        return code in self.numbers or any(known.startswith(code) for known in self.cpv_codes)


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


def _table_ids(text: str) -> Iterator[str]:
    column: int | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            column = None
            continue
        cells = [c.strip().strip("*").strip().lower() for c in stripped.strip("|").split("|")]
        if column is None:
            matches = [i for i, c in enumerate(cells) if c in _ID_HEADERS]
            column = matches[0] if matches else None
            continue
        if column < len(cells) and cells[column].isdigit():
            yield cells[column]


def citations(text: str) -> Citations:
    cpv = [*CPV_FULL.findall(text), *CPV_MENTION.findall(text)]
    return Citations(
        publication_numbers=_unique(PUBLICATION_NUMBER.findall(text)),
        tender_ids=_unique([*TENDER_ID.findall(text), *_table_ids(text)]),
        cpv_codes=_unique(cpv),
    )


def _walk(value: Any, sources: Sources) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _ID_KEYS and isinstance(item, int) and not isinstance(item, bool):
                sources.tender_ids.add(str(item))
            elif key == "cpv_codes" and isinstance(item, list):
                sources.cpv_codes.update(str(c) for c in item if isinstance(c, str))
            else:
                _walk(item, sources)
    elif isinstance(value, list):
        for item in value:
            _walk(item, sources)


def _add_request(text: str, sources: Sources) -> None:
    sources.publication_numbers.update(PUBLICATION_NUMBER.findall(text))
    sources.numbers.update(NUMBER.findall(text))


def collect_sources(entries: Sequence[Entry]) -> Sources:
    sources = Sources()
    for entry in entries:
        if isinstance(entry, UserMessage):
            _add_request(entry.text, sources)
        elif isinstance(entry, ModelTurn):
            for call in entry.tool_calls:
                _add_request(json.dumps(call.arguments, ensure_ascii=False, default=str), sources)
        elif isinstance(entry, ToolResults):
            for result in entry.results:
                sources.used_tools = True
                sources.publication_numbers.update(PUBLICATION_NUMBER.findall(result.content))
                try:
                    _walk(json.loads(result.content), sources)
                except ValueError:
                    continue
    return sources


def check_answer(text: str, entries: Sequence[Entry]) -> GroundingReport:
    cited = citations(text)
    sources = collect_sources(entries)
    unknown = Citations(
        publication_numbers=tuple(
            n for n in cited.publication_numbers if n not in sources.publication_numbers
        ),
        tender_ids=tuple(
            i for i in cited.tender_ids if i not in sources.tender_ids and i not in sources.numbers
        ),
        cpv_codes=tuple(c for c in cited.cpv_codes if not sources.allows_cpv(c)),
    )
    return GroundingReport(cited=cited, unknown=unknown, used_tools=sources.used_tools)
