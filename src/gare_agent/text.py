from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩﻿]")
_SPACES = re.compile(r"[ \t]+")
_BLANK_LINES = re.compile(r"\n{3,}")

ELLIPSIS = "…"


def clean_text(value: Any, max_length: int) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", text)
    text = _SPACES.sub(" ", text)
    text = _BLANK_LINES.sub("\n\n", text).strip()
    if len(text) > max_length:
        text = text[: max_length - 1].rstrip() + ELLIPSIS
    return text


def clean_list(values: Any, max_items: int, max_length: int) -> list[str]:
    if not isinstance(values, list):
        return []
    cleaned = (clean_text(v, max_length) for v in values[:max_items])
    return [v for v in cleaned if v]


ROME = ZoneInfo("Europe/Rome")


def rome_time(value: Any) -> str | None:
    text = clean_text(value, 100)
    if not text:
        return text
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if len(text) == 10:
        return moment.date().isoformat()
    if moment.tzinfo is not None:
        moment = moment.astimezone(ROME)
    return moment.strftime("%Y-%m-%d %H:%M")
