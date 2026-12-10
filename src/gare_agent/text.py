from __future__ import annotations

import re
from typing import Any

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
