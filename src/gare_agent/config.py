from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]
TraceContent = Literal["full", "redacted"]

DEFAULT_AGENT_MODEL = "anthropic:claude-opus-5-5"
_MODEL_SPEC = re.compile(r"^(anthropic|ollama):[A-Za-z0-9][A-Za-z0-9._:/\-]{0,99}$")


def _check_url(value: str, name: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"{name} deve essere un indirizzo http o https completo")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError(f"{name} non deve contenere credenziali, query o frammenti")
    return value.rstrip("/")


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_url: str = "http://localhost:8000"
    timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    download_timeout_seconds: float = Field(default=60.0, gt=0, le=170)
    max_response_bytes: int = Field(default=2_000_000, gt=0)
    log_level: LogLevel = "INFO"
    agent_model: str = DEFAULT_AGENT_MODEL
    agent_effort: Effort = "medium"
    ollama_url: str = "http://localhost:11434"
    ollama_think: bool | None = None
    ollama_context_tokens: int = Field(default=16384, ge=2048, le=262144)
    ollama_keep_alive: str = Field(default="30m", pattern=r"^(-1|0|[1-9][0-9]{0,4}[smh]?)$")
    ollama_warm_up: bool = True
    trace_enabled: bool = True
    trace_dir: str = Field(default="traces", min_length=1)
    trace_retention_days: int = Field(default=30, ge=1, le=3650)
    trace_content: TraceContent = "full"
    serve_port: int = Field(default=8100, ge=1024, le=65535)

    @field_validator("backend_url")
    @classmethod
    def _check_backend_url(cls, value: str) -> str:
        return _check_url(value, "GARE_BACKEND_URL")

    @field_validator("ollama_url")
    @classmethod
    def _check_ollama_url(cls, value: str) -> str:
        return _check_url(value, "GARE_OLLAMA_URL")

    @field_validator("agent_model")
    @classmethod
    def _check_agent_model(cls, value: str) -> str:
        if not _MODEL_SPEC.match(value):
            raise ValueError(
                "GARE_AGENT_MODEL deve avere la forma anthropic:<modello> oppure ollama:<modello>"
            )
        return value


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ
    values: dict[str, object] = {}
    if url := env.get("GARE_BACKEND_URL"):
        values["backend_url"] = url
    if timeout := env.get("GARE_BACKEND_TIMEOUT_SECONDS"):
        values["timeout_seconds"] = timeout
    if download_timeout := env.get("GARE_DOWNLOAD_TIMEOUT_SECONDS"):
        values["download_timeout_seconds"] = download_timeout
    if level := env.get("GARE_LOG_LEVEL"):
        values["log_level"] = level.upper()
    if model := env.get("GARE_AGENT_MODEL"):
        values["agent_model"] = model.strip()
    if effort := env.get("GARE_AGENT_EFFORT"):
        values["agent_effort"] = effort.strip().lower()
    if ollama := env.get("GARE_OLLAMA_URL"):
        values["ollama_url"] = ollama
    if think := env.get("GARE_OLLAMA_THINK"):
        values["ollama_think"] = think.strip().lower()
    if context := env.get("GARE_OLLAMA_NUM_CTX"):
        values["ollama_context_tokens"] = context
    if keep_alive := env.get("GARE_OLLAMA_KEEP_ALIVE"):
        values["ollama_keep_alive"] = keep_alive.strip().lower()
    if warm_up := env.get("GARE_OLLAMA_WARM_UP"):
        values["ollama_warm_up"] = warm_up.strip().lower()
    if enabled := env.get("GARE_TRACE_ENABLED"):
        values["trace_enabled"] = enabled.strip().lower()
    if trace_dir := env.get("GARE_TRACE_DIR"):
        values["trace_dir"] = trace_dir.strip()
    if retention := env.get("GARE_TRACE_RETENTION_DAYS"):
        values["trace_retention_days"] = retention
    if content := env.get("GARE_TRACE_CONTENT"):
        values["trace_content"] = content.strip().lower()
    if port := env.get("GARE_SERVE_PORT"):
        values["serve_port"] = port
    return Settings.model_validate(values)
