import inspect
from datetime import date

import httpx
import pytest

from gare_agent.backend_client import (
    MSG_INVALID_RESPONSE,
    MSG_SERVER_ERROR,
    MSG_TOO_LARGE,
    MSG_UNAUTHORIZED,
    MSG_UNAVAILABLE,
    BackendClient,
    BackendError,
    BackendUnavailableError,
    DocumentNotDownloadedError,
    InvalidRequestError,
    NotFoundError,
    ReadOnlyViolation,
)
from gare_agent.config import Settings
from tests.fake_backend import BASE_URL, FakeBackend, error

pytestmark = pytest.mark.anyio

READ_METHODS = {
    "list_tenders",
    "get_tender",
    "get_tender_report",
    "list_deadlines",
    "get_stats",
    "get_monitoring_status",
    "get_frontend_tender",
    "list_frontend_tenders",
    "download_tender_documents",
    "get_document_file_info",
    "aclose",
}


def test_client_exposes_only_read_methods() -> None:
    public = {
        name
        for name, member in inspect.getmembers(BackendClient, inspect.isfunction)
        if not name.startswith("_")
    }
    assert public == READ_METHODS


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_write_requests_are_blocked(method: str) -> None:
    backend = FakeBackend()
    async with backend.client() as client:
        with pytest.raises(ReadOnlyViolation):
            await client._http.request(method, "/tenders")
    assert backend.requests == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PUT", "/tenders/102/documents/download"),
        ("DELETE", "/tenders/102/documents/download"),
        ("POST", "/tenders/102/documents"),
        ("POST", "/tenders/102/documents/download/x"),
        ("POST", "/api/tenders/102/documents/download"),
        ("POST", "/tenders/0/documents/download"),
        ("POST", "/tenders/102/watch"),
    ],
)
async def test_only_the_documents_download_may_post(method: str, path: str) -> None:
    backend = FakeBackend()
    async with backend.client() as client:
        with pytest.raises(ReadOnlyViolation):
            await client._http.request(method, path)
    assert backend.requests == []


async def test_documents_download_posts_with_its_own_timeout() -> None:
    backend = FakeBackend()
    settings = Settings(backend_url=BASE_URL, download_timeout_seconds=90)
    async with backend.client(settings=settings) as client:
        body = await client.download_tender_documents(102)
    assert body["outcome"] == "not_available"
    request = backend.requests[0]
    assert request.method == "POST"
    assert request.url.path == "/tenders/102/documents/download"
    assert request.extensions["timeout"]["read"] == 90


async def test_document_file_info_reads_only_the_headers(backend: FakeBackend) -> None:
    async with backend.client() as client:
        info = await client.get_document_file_info(102, 22)
    assert info == {
        "name": "Disciplinare gara IBM.pdf",
        "content_type": "application/pdf",
        "size_bytes": 14,
    }


async def test_document_not_downloaded_gets_an_agent_message() -> None:
    message = "richiedi prima il download con POST /tenders/102/documents/download."
    backend = FakeBackend(
        {"/tenders/102/documents/23/file": lambda r: error(409, "document_not_downloaded", message)}
    )
    async with backend.client() as client:
        with pytest.raises(DocumentNotDownloadedError) as caught:
            await client.get_document_file_info(102, 23)
    assert "non è ancora stato scaricato" in caught.value.message
    assert "POST" not in caught.value.message


async def test_document_file_errors_are_decoded() -> None:
    backend = FakeBackend(
        {
            "/tenders/102/documents/24/file": lambda r: error(
                404, "document_not_found", "Il documento 24 non appartiene alla gara 102."
            ),
            "/tenders/102/documents/25/file": lambda r: httpx.Response(500),
        }
    )
    async with backend.client() as client:
        with pytest.raises(NotFoundError, match="non appartiene"):
            await client.get_document_file_info(102, 24)
        with pytest.raises(BackendUnavailableError):
            await client.get_document_file_info(102, 25)


async def test_query_parameters_are_encoded(backend: FakeBackend) -> None:
    async with backend.client() as client:
        await client.list_tenders(
            {"q": "cloud", "min_score": 3, "deadline_from": date(2026, 1, 2), "x": None, "b": True}
        )
    query = dict(backend.requests[0].url.params)
    assert query == {"q": "cloud", "min_score": "3", "deadline_from": "2026-01-02", "b": "true"}


async def test_no_authorization_header_without_token(backend: FakeBackend) -> None:
    async with backend.client() as client:
        await client.get_stats()
    assert "authorization" not in backend.requests[0].headers


async def test_bearer_token_forwarded(backend: FakeBackend) -> None:
    async with backend.client(token_provider=lambda: "token-di-prova") as client:
        await client.get_stats()
    assert backend.requests[0].headers["authorization"] == "Bearer token-di-prova"


async def test_unsafe_path_rejected(backend: FakeBackend) -> None:
    async with backend.client() as client:
        for path in ("http://altro.example.org/x", "/tenders/../admin", "//altro", "/a?b=1"):
            with pytest.raises(ValueError):
                await client._get(path)
    assert backend.requests == []


async def test_report_missing_returns_none(backend: FakeBackend) -> None:
    async with backend.client() as client:
        assert await client.get_tender_report(555) is None


@pytest.mark.parametrize(
    ("response", "exc_type", "message"),
    [
        (
            error(404, "tender_not_found", "La gara 999 non esiste."),
            NotFoundError,
            "La gara 999 non esiste.",
        ),
        (
            error(422, "validation_error", "page_size: troppo grande."),
            InvalidRequestError,
            "page_size: troppo grande.",
        ),
        (httpx.Response(401), BackendError, MSG_UNAUTHORIZED),
        (httpx.Response(403), BackendError, MSG_UNAUTHORIZED),
        (
            httpx.Response(500, text="Traceback: segreto interno"),
            BackendUnavailableError,
            MSG_SERVER_ERROR,
        ),
        (
            httpx.Response(302, headers={"location": "http://169.254.169.254/"}),
            BackendError,
            MSG_INVALID_RESPONSE,
        ),
        (httpx.Response(200, text="<html>non json</html>"), BackendError, MSG_INVALID_RESPONSE),
        (httpx.Response(200, json=[1, 2]), BackendError, MSG_INVALID_RESPONSE),
    ],
)
async def test_error_mapping(
    response: httpx.Response, exc_type: type[BackendError], message: str
) -> None:
    backend = FakeBackend({"/stats": lambda r: response})
    async with backend.client() as client:
        with pytest.raises(exc_type) as info:
            await client.get_stats()
    assert info.value.message == message
    assert len(backend.requests) == 1


async def test_backend_error_message_is_sanitized() -> None:
    dirty = "Valore\x00 non valido‮" + "x" * 1000
    backend = FakeBackend({"/stats": lambda r: error(422, "validation_error", dirty)})
    async with backend.client() as client:
        with pytest.raises(InvalidRequestError) as info:
            await client.get_stats()
    assert "\x00" not in info.value.message
    assert "‮" not in info.value.message
    assert len(info.value.message) <= 300


async def test_too_large_response_rejected() -> None:
    backend = FakeBackend({"/stats": lambda r: httpx.Response(200, json={"x": "y" * 500})})
    settings = Settings(backend_url=BASE_URL, max_response_bytes=100)
    async with backend.client(settings=settings) as client:
        with pytest.raises(BackendError) as info:
            await client.get_stats()
    assert info.value.message == MSG_TOO_LARGE


@pytest.mark.parametrize("exc", [httpx.ConnectError("rifiutata"), httpx.ReadTimeout("lento")])
async def test_network_failures_are_unavailable(exc: Exception) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise exc

    backend = FakeBackend({"/stats": fail})
    async with backend.client() as client:
        with pytest.raises(BackendUnavailableError) as info:
            await client.get_stats()
    assert info.value.message == MSG_UNAVAILABLE
