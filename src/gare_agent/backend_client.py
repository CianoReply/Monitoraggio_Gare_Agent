from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping
from datetime import date
from email.message import Message
from typing import Any

import httpx

from gare_agent.config import Settings
from gare_agent.text import clean_text

logger = logging.getLogger(__name__)

TokenProvider = Callable[[], str | None]

USER_AGENT = "gare-agent/0.1"
MAX_ERROR_MESSAGE = 300
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9_\-/]*$")
_DOWNLOAD_PATH = re.compile(r"^/tenders/[1-9][0-9]*/documents/download$")

MSG_UNAVAILABLE = "Il servizio delle gare non risponde. Riprova tra poco."
MSG_SERVER_ERROR = "Il servizio delle gare ha avuto un errore interno. Riprova più tardi."
MSG_UNAUTHORIZED = "Accesso al servizio delle gare non autorizzato."
MSG_INVALID_RESPONSE = "Il servizio delle gare ha restituito una risposta non valida."
MSG_TOO_LARGE = "La risposta del servizio delle gare è troppo grande."
MSG_NOT_FOUND = "Elemento non trovato."
MSG_INVALID_REQUEST = "Richiesta non valida."
MSG_SEMANTIC_UNAVAILABLE = "La ricerca per significato non è disponibile."
SEMANTIC_UNAVAILABLE_CODE = "semantic_search_unavailable"
MSG_DOCUMENT_NOT_DOWNLOADED = (
    "Il documento non è ancora stato scaricato: scarica prima gli allegati della gara."
)
DOCUMENT_NOT_DOWNLOADED_CODE = "document_not_downloaded"
FILE_NAME_LEN = 200
CONTENT_TYPE_LEN = 100


class BackendError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(BackendError):
    pass


class InvalidRequestError(BackendError):
    pass


class BackendUnavailableError(BackendError):
    pass


class SemanticSearchUnavailableError(BackendUnavailableError):
    pass


class DocumentNotDownloadedError(BackendError):
    pass


class ReadOnlyViolation(RuntimeError):
    pass


async def _allowed_method(request: httpx.Request) -> None:
    if request.method == "GET":
        return
    if request.method == "POST" and _DOWNLOAD_PATH.match(request.url.path):
        return
    raise ReadOnlyViolation(
        f"Metodo {request.method} non consentito su {request.url.path}: il client è in sola "
        "lettura, salvo il download degli allegati"
    )


def _file_name(response: httpx.Response) -> str | None:
    header = response.headers.get("content-disposition")
    if not header:
        return None
    message = Message()
    message["content-disposition"] = header
    return clean_text(message.get_filename(), FILE_NAME_LEN)


def _query_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _backend_code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    return body.get("error", "") if isinstance(body, dict) else ""


def _backend_message(response: httpx.Response, fallback: str) -> str:
    try:
        body = response.json()
    except ValueError:
        return fallback
    if isinstance(body, dict):
        message = clean_text(body.get("message"), MAX_ERROR_MESSAGE)
        if message:
            return message
    return fallback


class BackendClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        token_provider: TokenProvider | None = None,
    ) -> None:
        self._max_bytes = settings.max_response_bytes
        self._token_provider = token_provider
        self._http = httpx.AsyncClient(
            base_url=settings.backend_url,
            timeout=settings.timeout_seconds,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            event_hooks={"request": [_allowed_method]},
        )
        self._download_timeout = settings.download_timeout_seconds

    async def __aenter__(self) -> BackendClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def list_tenders(self, params: Mapping[str, Any]) -> dict[str, Any]:
        return await self._get_object("/tenders", params)

    async def get_tender(self, tender_id: int) -> dict[str, Any]:
        return await self._get_object(f"/tenders/{tender_id}")

    async def get_tender_report(self, tender_id: int) -> dict[str, Any] | None:
        try:
            return await self._get_object(f"/tenders/{tender_id}/report")
        except NotFoundError:
            return None

    async def list_deadlines(self, params: Mapping[str, Any]) -> dict[str, Any]:
        return await self._get_object("/deadlines", params)

    async def get_stats(self) -> dict[str, Any]:
        return await self._get_object("/stats")

    async def get_monitoring_status(self) -> dict[str, Any]:
        return await self._get_object("/api/monitoring/status")

    async def get_frontend_tender(self, tender_id: int) -> dict[str, Any]:
        return await self._get_object(f"/api/tenders/{tender_id}")

    async def list_frontend_tenders(self, params: Mapping[str, Any]) -> list[Any]:
        body = await self._get("/api/tenders", params)
        if not isinstance(body, list):
            raise BackendError(MSG_INVALID_RESPONSE)
        return body

    async def download_tender_documents(self, tender_id: int) -> dict[str, Any]:
        path = f"/tenders/{tender_id}/documents/download"
        body = await self._request("POST", path, timeout=self._download_timeout)
        if not isinstance(body, dict):
            raise BackendError(MSG_INVALID_RESPONSE)
        return body

    async def get_document_file_info(self, tender_id: int, document_id: int) -> dict[str, Any]:
        path = self._checked_path(f"/tenders/{tender_id}/documents/{document_id}/file")
        request = self._http.build_request("GET", path, headers=self._auth_headers())
        try:
            response = await self._http.send(request, stream=True)
        except httpx.TimeoutException as exc:
            logger.warning("backend_timeout", extra={"path": path})
            raise BackendUnavailableError(MSG_UNAVAILABLE) from exc
        except httpx.TransportError as exc:
            logger.warning("backend_unreachable", extra={"path": path})
            raise BackendUnavailableError(MSG_UNAVAILABLE) from exc
        try:
            if response.status_code != 200:
                await response.aread()
                if (
                    response.status_code == 409
                    and _backend_code(response) == DOCUMENT_NOT_DOWNLOADED_CODE
                ):
                    raise DocumentNotDownloadedError(MSG_DOCUMENT_NOT_DOWNLOADED)
                self._decode(response)
                raise BackendError(MSG_INVALID_RESPONSE)
            declared = response.headers.get("content-length", "")
            content_type = response.headers.get("content-type", "").split(";")[0]
            return {
                "name": _file_name(response),
                "content_type": clean_text(content_type, CONTENT_TYPE_LEN),
                "size_bytes": int(declared) if declared.isdigit() else None,
            }
        finally:
            await response.aclose()

    async def _get_object(
        self, path: str, params: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        body = await self._get(path, params)
        if not isinstance(body, dict):
            raise BackendError(MSG_INVALID_RESPONSE)
        return body

    async def _get(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        return await self._request("GET", path, params)

    @staticmethod
    def _checked_path(path: str) -> str:
        if not _SAFE_PATH.match(path) or "//" in path:
            raise ValueError(f"Percorso non valido: {path!r}")
        return path

    def _auth_headers(self) -> dict[str, str]:
        if self._token_provider is not None and (token := self._token_provider()):
            return {"Authorization": f"Bearer {token}"}
        return {}

    async def _request(
        self,
        method: str,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        self._checked_path(path)
        query = {k: _query_value(v) for k, v in (params or {}).items() if v is not None}
        extra: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
        started = time.perf_counter()
        try:
            response = await self._http.request(
                method, path, params=query, headers=self._auth_headers(), **extra
            )
        except httpx.TimeoutException as exc:
            logger.warning("backend_timeout", extra={"path": path})
            raise BackendUnavailableError(MSG_UNAVAILABLE) from exc
        except httpx.TransportError as exc:
            logger.warning("backend_unreachable", extra={"path": path})
            raise BackendUnavailableError(MSG_UNAVAILABLE) from exc
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        logger.debug(
            "backend_call",
            extra={"path": path, "status": response.status_code, "elapsed_ms": elapsed_ms},
        )
        return self._decode(response)

    def _decode(self, response: httpx.Response) -> Any:
        status = response.status_code
        if status == 404:
            raise NotFoundError(_backend_message(response, MSG_NOT_FOUND))
        if status in (400, 422):
            raise InvalidRequestError(_backend_message(response, MSG_INVALID_REQUEST))
        if status in (401, 403):
            raise BackendError(MSG_UNAUTHORIZED)
        if status == 503 and _backend_code(response) == SEMANTIC_UNAVAILABLE_CODE:
            raise SemanticSearchUnavailableError(MSG_SEMANTIC_UNAVAILABLE)
        if status >= 500:
            raise BackendUnavailableError(MSG_SERVER_ERROR)
        if status != 200:
            raise BackendError(MSG_INVALID_RESPONSE)
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > self._max_bytes:
            raise BackendError(MSG_TOO_LARGE)
        if len(response.content) > self._max_bytes:
            raise BackendError(MSG_TOO_LARGE)
        try:
            return response.json()
        except ValueError as exc:
            raise BackendError(MSG_INVALID_RESPONSE) from exc
