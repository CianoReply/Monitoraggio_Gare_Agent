import pytest
from pydantic import ValidationError

from gare_agent.config import Settings, load_settings
from gare_agent.text import ELLIPSIS, clean_list, clean_text, rome_time


def test_default_settings() -> None:
    settings = load_settings({})
    assert settings.backend_url == "http://localhost:8000"
    assert settings.timeout_seconds == 10
    assert settings.log_level == "INFO"


def test_settings_from_environment() -> None:
    settings = load_settings(
        {
            "GARE_BACKEND_URL": "https://gare.example.org/",
            "GARE_BACKEND_TIMEOUT_SECONDS": "5",
            "GARE_LOG_LEVEL": "debug",
        }
    )
    assert settings.backend_url == "https://gare.example.org"
    assert settings.timeout_seconds == 5
    assert settings.log_level == "DEBUG"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://gare.example.org",
        "gare.example.org",
        "http://utente:segreto@gare.example.org",
        "http://gare.example.org/?x=1",
        "http://gare.example.org/#a",
    ],
)
def test_backend_url_rejected(url: str) -> None:
    with pytest.raises(ValidationError):
        Settings(backend_url=url)


@pytest.mark.parametrize("timeout", [0, -1, 120])
def test_timeout_out_of_range(timeout: float) -> None:
    with pytest.raises(ValidationError):
        Settings(timeout_seconds=timeout)


def test_settings_are_immutable() -> None:
    settings = Settings()
    with pytest.raises(ValidationError):
        settings.backend_url = "http://altro"  # type: ignore[misc]


def test_clean_text_none() -> None:
    assert clean_text(None, 10) is None


def test_clean_text_removes_control_and_invisible_characters() -> None:
    raw = "Gara\x00 cloud​ ‮evil‬﻿\x07 fine"
    assert clean_text(raw, 100) == "Gara cloud evil fine"


def test_clean_text_normalizes_spaces_and_newlines() -> None:
    assert clean_text("  a\r\nb\t\t c\n\n\n\nd  ", 100) == "a\nb c\n\nd"


def test_clean_text_truncates_with_ellipsis() -> None:
    result = clean_text("x" * 50, 10)
    assert result == "x" * 9 + ELLIPSIS
    assert len(result) == 10


def test_clean_list_limits_and_skips_empty() -> None:
    assert clean_list(["72000000", "", None, "48000000", "30200000"], 2, 8) == ["72000000"]
    assert clean_list("non una lista", 5, 8) == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-10-21T13:00:00+02:00", "2026-10-21 13:00"),
        ("2026-11-20T12:00:00+01:00", "2026-11-20 12:00"),
        ("2026-11-20T11:00:00Z", "2026-11-20 12:00"),
        ("2026-07-01T10:00:00+00:00", "2026-07-01 12:00"),
        ("2026-10-21T13:00", "2026-10-21 13:00"),
        ("2026-10-21", "2026-10-21"),
        ("non è una data", "non è una data"),
        (None, None),
        ("", ""),
    ],
)
def test_rome_time_gives_italian_local_time(value, expected) -> None:
    assert rome_time(value) == expected
