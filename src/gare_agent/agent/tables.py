from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from gare_agent.agent.types import Entry, ModelTurn, ToolCall, ToolResults

TABLE_TOOLS = ("search_tenders", "list_section", "list_deadlines")
NOTE_KEY = "nota_per_la_risposta"
TABLE_NOTE = (
    "Nota interna per l'assistente, da non riportare: queste gare sono già in una tabella "
    "sotto la risposta. Non ricopiarle: scrivi in 1-3 frasi quante sono e cosa hanno in "
    "comune, rispondi al resto della domanda e cita con id e numero di pubblicazione solo le "
    "gare da evidenziare."
)
NOTE_FALLBACK = "Ecco le gare trovate: sono nella tabella qui sotto."
MIN_NOTE_FRAGMENT = 12
PAGED_TOOL = "search_tenders"
MAX_TABLE_ROWS = 100
COLUMNS = (
    "Id",
    "Numero di pubblicazione",
    "Titolo",
    "Ente appaltante",
    "Importo stimato",
    "Scadenza",
)


@dataclass(frozen=True)
class TenderRow:
    id: int
    publication_number: str
    title: str
    buyer: str
    estimated_value: float | None
    currency: str
    submission_deadline: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "publication_number": self.publication_number,
            "title": self.title,
            "buyer": self.buyer,
            "estimated_value": self.estimated_value,
            "currency": self.currency,
            "submission_deadline": self.submission_deadline,
        }


@dataclass
class ResultTable:
    call_id: str
    tool: str
    arguments: dict[str, Any]
    total: int
    rows: list[TenderRow] = field(default_factory=list)
    pages: int = 1
    page: int = 1

    @property
    def complete(self) -> bool:
        return len(self.rows) >= self.total

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "arguments": dict(self.arguments),
            "total": self.total,
            "rows": [row.as_dict() for row in self.rows],
        }


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _row(item: Any) -> TenderRow | None:
    if not isinstance(item, dict):
        return None
    tender_id = item.get("id")
    number = _text(item.get("publication_number"))
    if isinstance(tender_id, bool) or not isinstance(tender_id, int) or not number:
        return None
    value = item.get("estimated_value")
    if isinstance(value, bool) or not isinstance(value, int | float):
        value = None
    return TenderRow(
        id=tender_id,
        publication_number=number,
        title=_text(item.get("title")),
        buyer=_text(item.get("buyer")),
        estimated_value=float(value) if value is not None else None,
        currency=_text(item.get("currency")) or "EUR",
        submission_deadline=_text(item.get("submission_deadline")),
    )


def parse_rows(content: str) -> tuple[list[TenderRow], dict[str, Any]] | None:
    try:
        body = json.loads(content)
    except ValueError:
        return None
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        return None
    rows = [row for row in map(_row, body["items"]) if row is not None]
    return rows, body


def _int(value: Any, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def table_from_result(call: ToolCall, content: str) -> ResultTable | None:
    parsed = parse_rows(content)
    if parsed is None:
        return None
    rows, body = parsed
    total = _int(body.get("total", body.get("count")), len(rows))
    return ResultTable(
        call_id=call.id,
        tool=call.name,
        arguments=dict(call.arguments),
        total=max(total, len(rows)),
        rows=rows,
        pages=max(1, _int(body.get("pages"), 1)),
        page=max(1, _int(body.get("page"), 1)),
    )


def last_tables(entries: Sequence[Entry]) -> list[ResultTable]:
    calls: dict[str, ToolCall] = {}
    found: list[ResultTable] = []
    for entry in entries:
        if isinstance(entry, ModelTurn):
            calls.update({c.id: c for c in entry.tool_calls})
            continue
        if not isinstance(entry, ToolResults):
            continue
        tables = []
        for result in entry.results:
            call = calls.get(result.call_id)
            if result.is_error or call is None or call.name not in TABLE_TOOLS:
                continue
            table = table_from_result(call, result.content)
            if table is not None:
                tables.append(table)
        if tables:
            found = tables
    return found


def _cell(value: str) -> str:
    return " ".join(value.replace("|", "/").split()) or "—"


def _amount(row: TenderRow) -> str:
    if row.estimated_value is None:
        return "—"
    whole = f"{row.estimated_value:,.2f}".replace(",", " ").replace(".", ",").replace(" ", ".")
    whole = whole.removesuffix(",00")
    return f"{whole} €" if row.currency == "EUR" else f"{whole} {row.currency}"


def count_label(table: ResultTable) -> str:
    shown = "1 gara" if len(table.rows) == 1 else f"{len(table.rows)} gare"
    return shown if table.complete else f"{shown} su {table.total}"


def table_markdown(table: ResultTable) -> str:
    lines = [
        "| " + " | ".join(COLUMNS) + " |",
        "|" + "---|" * len(COLUMNS),
    ]
    for row in table.rows:
        cells = (
            str(row.id),
            row.publication_number,
            row.title,
            row.buyer,
            _amount(row),
            row.submission_deadline,
        )
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    return "\n".join([count_label(table), "", *lines])


def tables_markdown(tables: Sequence[ResultTable]) -> str:
    return "\n\n".join(table_markdown(t) for t in tables if t.rows)


def visible_answer(answer: str, tables: Sequence[ResultTable]) -> str:
    shown = tables_markdown(tables)
    return f"{answer}\n\n{shown}" if shown else answer


def with_table_note(content: str) -> str:
    try:
        body = json.loads(content)
    except ValueError:
        return content
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        return content
    body.pop(NOTE_KEY, None)
    if not any(_row(item) for item in body["items"]):
        return json.dumps(body, ensure_ascii=False)
    return json.dumps({NOTE_KEY: TABLE_NOTE} | body, ensure_ascii=False)


def _fragment_pattern(fragment: str) -> str:
    words = [re.escape(word).replace("'", "['’]") for word in fragment.split()]
    return r"\s+".join(words)


_NOTE_FRAGMENTS = sorted(
    (
        part.strip()
        for part in re.split(r"[.:,;]", TABLE_NOTE)
        if len(part.strip()) >= MIN_NOTE_FRAGMENT
    ),
    key=len,
    reverse=True,
)
_NOTE_PATTERN = re.compile(
    "|".join(
        [
            rf"[\"“”']?{re.escape(NOTE_KEY)}[\"“”']?\s*[:=]?",
            *(_fragment_pattern(fragment) for fragment in _NOTE_FRAGMENTS),
        ]
    ),
    re.IGNORECASE,
)
_EMPTY_BRACKETS = re.compile(r"\s*(?:\(\s*\)|\[\s*\]|«\s*»|\"\s*\")")
_STRAY_PUNCTUATION = re.compile(r"(?:\s+[,:;.])+(?=\s|$)")
_LEFTOVER = re.compile(r"^[\s.,:;\-–—*_\"“”'`()\[\]{}>]*$")


def has_table_note(text: str) -> bool:
    return bool(_NOTE_PATTERN.search(text or ""))


def strip_table_note(text: str) -> str:
    if not has_table_note(text):
        return text
    cleaned = _EMPTY_BRACKETS.sub("", _NOTE_PATTERN.sub("", text))
    lines = [_STRAY_PUNCTUATION.sub("", line).rstrip() for line in cleaned.splitlines()]
    kept: list[str] = []
    for line in lines:
        if _LEFTOVER.match(line):
            if kept and kept[-1] != "":
                kept.append("")
            continue
        kept.append(re.sub(r"^[\s.,:;]+", "", line) if not kept or kept[-1] == "" else line)
    answer = "\n".join(kept).strip()
    if not answer:
        return NOTE_FALLBACK
    return answer[0].upper() + answer[1:]


def _without_note(content: str) -> str:
    try:
        body = json.loads(content)
    except ValueError:
        return content
    if not isinstance(body, dict) or NOTE_KEY not in body:
        return content
    body.pop(NOTE_KEY)
    return json.dumps(body, ensure_ascii=False)


def without_table_notes(entries: Sequence[Entry]) -> list[Entry]:
    cleaned: list[Entry] = []
    for entry in entries:
        if isinstance(entry, ToolResults):
            results = tuple(
                replace(result, content=_without_note(result.content)) for result in entry.results
            )
            cleaned.append(replace(entry, results=results))
        else:
            cleaned.append(entry)
    return cleaned
