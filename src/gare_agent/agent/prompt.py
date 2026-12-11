from __future__ import annotations

from datetime import date
from importlib import resources

PROMPT_VERSION = "v1"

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


def system_prompt(today: date, version: str = PROMPT_VERSION) -> str:
    if not version.isalnum():
        raise ValueError("Versione del prompt non valida")
    template = (
        resources.files("gare_agent.agent")
        .joinpath("prompts", f"system_{version}.md")
        .read_text(encoding="utf-8")
    )
    return template.replace("{oggi}", italian_date(today)).strip()
