from __future__ import annotations

import calendar
from datetime import date, timedelta
from importlib import resources

PROMPT_VERSION = "v3"

_WEEKDAYS = ("lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica")
_MONTHS = (
    "gennaio",
    "febbraio",
    "marzo",
    "aprile",
    "maggio",
    "giugno",
    "luglio",
    "agosto",
    "settembre",
    "ottobre",
    "novembre",
    "dicembre",
)


def italian_date(day: date) -> str:
    weekday = _WEEKDAYS[day.weekday()]
    month = _MONTHS[day.month - 1]
    return f"{weekday} {day.day} {month} {day.year} ({day.isoformat()})"


def italian_range(first: date, last: date) -> str:
    return (
        f"da {italian_date(first).split(' (')[0]} a {italian_date(last).split(' (')[0]} "
        f"({first.isoformat()} → {last.isoformat()})"
    )


def calendar_values(today: date) -> dict[str, str]:
    monday = today - timedelta(days=today.weekday())
    month_end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    return {
        "{oggi}": italian_date(today),
        "{domani}": italian_date(today + timedelta(days=1)),
        "{settimana}": italian_range(monday, monday + timedelta(days=6)),
        "{mese}": italian_range(today.replace(day=1), month_end),
    }


def system_prompt(today: date, version: str = PROMPT_VERSION) -> str:
    if not version.isalnum():
        raise ValueError("Versione del prompt non valida")
    template = (
        resources.files("gare_agent.agent")
        .joinpath("prompts", f"system_{version}.md")
        .read_text(encoding="utf-8")
    )
    for placeholder, value in calendar_values(today).items():
        template = template.replace(placeholder, value)
    return template.strip()
