from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_url: str = "http://localhost:8000"
    timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    max_response_bytes: int = Field(default=2_000_000, gt=0)
    log_level: LogLevel = "INFO"

    @field_validator("backend_url")
    @classmethod
    def _check_backend_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("GARE_BACKEND_URL deve essere un indirizzo http o https completo")
        if parsed.query or parsed.fragment or parsed.username or parsed.password:
            raise ValueError("GARE_BACKEND_URL non deve contenere credenziali, query o frammenti")
        return value.rstrip("/")


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ
    values: dict[str, object] = {}
    if url := env.get("GARE_BACKEND_URL"):
        values["backend_url"] = url
    if timeout := env.get("GARE_BACKEND_TIMEOUT_SECONDS"):
        values["timeout_seconds"] = timeout
    if level := env.get("GARE_LOG_LEVEL"):
        values["log_level"] = level.upper()
    return Settings.model_validate(values)
