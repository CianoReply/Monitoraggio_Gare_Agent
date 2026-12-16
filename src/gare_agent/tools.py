from __future__ import annotations

import logging
import math
import re
from datetime import date
from typing import Any, Literal

from gare_agent.backend_client import (
    BackendClient,
    BackendError,
    InvalidRequestError,
    NotFoundError,
    SemanticSearchUnavailableError,
)
from gare_agent.text import clean_list, clean_text, rome_time

logger = logging.getLogger(__name__)

PAGE_SIZE = 20
MAX_PAGE = 1000
MAX_SECTION_ITEMS = 50
MAX_REPORT_FIELDS = 60
MAX_DOCUMENTS = 30
MAX_CPV = 20
MAX_ID = 2_147_483_647

TITLE_LEN = 300
DESCRIPTION_LEN = 1500
NAME_LEN = 200
SHORT_LEN = 100
URL_LEN = 500
SUMMARY_LEN = 2000
FIELD_LABEL_LEN = 150
FIELD_VALUE_LEN = 600
REASON_LEN = 500
DOWNLOAD_MESSAGE_LEN = 1000

Section = Literal["today", "watchlist", "decisions"]
ReportStatus = Literal["none", "to_review", "verified"]
SortOrder = Literal["relevance", "deadline", "published"]

IDENTIFIER_QUERY = re.compile(r"^[\d\s-]+$")
NOTE_TEXT_ONLY = (
    "Nota: la ricerca per significato non era disponibile, quindi ho cercato solo per parole. "
    "Alcune gare pertinenti potrebbero mancare."
)
NOTE_NOT_EMBEDDED = (
    "Nota: alcune gare non sono ancora indicizzate per significato e potrebbero mancare dai "
    "risultati."
)
USER_NOTICES = frozenset({NOTE_TEXT_ONLY, NOTE_NOT_EMBEDDED})
USER_NOTICES_KEY = "user_notices"
BACKEND_NOTICE_TOOLS = frozenset({"download_tender_documents"})
DOWNLOAD_OUTCOMES = frozenset(
    {"downloaded", "partial", "not_available", "retry_later", "not_relevant"}
)
NOTICE_OUTCOMES = DOWNLOAD_OUTCOMES - {"downloaded"}

SECTION_QUERY: dict[str, dict[str, str]] = {
    "today": {"published": "today"},
    "watchlist": {"watch": "active"},
    "decisions": {"decided": "true"},
}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _check_tender_id(tender_id: int) -> None:
    if tender_id < 1 or tender_id > MAX_ID:
        raise InvalidRequestError("tender_id: deve essere un numero intero positivo.")


def _check_document_id(document_id: int) -> None:
    if document_id < 1 or document_id > MAX_ID:
        raise InvalidRequestError("document_id: deve essere un numero intero positivo.")


def tender_summary(raw: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "id": _integer(raw.get("id")),
        "publication_number": clean_text(raw.get("publication_number"), SHORT_LEN),
        "title": clean_text(raw.get("title"), TITLE_LEN),
        "buyer": clean_text(raw.get("buyer_name"), NAME_LEN),
        "relevance_score": _integer(raw.get("relevance_score")),
        "submission_deadline": rome_time(raw.get("submission_deadline")),
        "estimated_value": _number(raw.get("estimated_value")),
        "currency": clean_text(raw.get("currency"), SHORT_LEN),
        "report_status": clean_text(raw.get("report_status"), SHORT_LEN),
    }
    if raw.get("discard_reason"):
        summary["discard_reason"] = clean_text(raw.get("discard_reason"), REASON_LEN)
    similarity = _number(raw.get("similarity"))
    if similarity is not None:
        summary["similarity"] = round(similarity, 3)
    if raw.get("match") in ("semantic", "text", "both"):
        summary["match"] = raw["match"]
    return summary


def _decision(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    return {
        "status": clean_text(raw.get("status"), SHORT_LEN),
        "reason": clean_text(raw.get("reason"), REASON_LEN),
        "decided_at": clean_text(raw.get("decided_at"), SHORT_LEN),
        "decided_by": clean_text(raw.get("decided_by"), NAME_LEN),
    }


def section_item(raw: dict[str, Any]) -> dict[str, Any]:
    report_status = raw.get("report_status")
    return {
        "id": _integer(raw.get("id")),
        "publication_number": clean_text(raw.get("publication_number"), SHORT_LEN),
        "title": clean_text(raw.get("title"), TITLE_LEN),
        "buyer": clean_text(raw.get("buyer_name"), NAME_LEN),
        "relevance_score": _integer(raw.get("relevance_score")),
        "submission_deadline": rome_time(raw.get("submission_deadline")),
        "estimated_value": _number(raw.get("estimated_value")),
        "report_status": "none" if report_status == "absent" else clean_text(report_status, 20),
        "watch_status": clean_text(raw.get("watch_status"), SHORT_LEN),
        "decision": _decision(raw.get("decision")),
    }


def _report(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    fields = raw.get("fields") if isinstance(raw.get("fields"), list) else []
    return {
        "status": clean_text(raw.get("status"), SHORT_LEN),
        "ai_label": clean_text(raw.get("ai_label"), NAME_LEN),
        "generated_at": rome_time(raw.get("generated_at")),
        "summary": clean_text(raw.get("summary"), SUMMARY_LEN),
        "fields": [
            {
                "label": clean_text(f.get("label"), FIELD_LABEL_LEN),
                "value": clean_text(f.get("value"), FIELD_VALUE_LEN),
                "source_doc": clean_text(f.get("source_doc"), NAME_LEN),
                "source_page": _integer(f.get("source_page")),
                "is_critical": f.get("is_critical") is True,
                "verification_status": clean_text(f.get("verification_status"), SHORT_LEN),
            }
            for f in fields[:MAX_REPORT_FIELDS]
            if isinstance(f, dict)
        ],
        "fields_truncated": len(fields) > MAX_REPORT_FIELDS,
    }


def _documents(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [
        {
            "name": clean_text(d.get("name"), NAME_LEN),
            "status": clean_text(d.get("status"), SHORT_LEN),
            "url": clean_text(d.get("url"), URL_LEN),
        }
        for d in raw[:MAX_DOCUMENTS]
        if isinstance(d, dict)
    ]


def _downloaded_documents(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [
        {
            "id": _integer(d.get("id")),
            "name": clean_text(d.get("name"), NAME_LEN),
            "status": clean_text(d.get("status"), SHORT_LEN),
            "url": clean_text(d.get("url"), URL_LEN),
            "downloaded_at": rome_time(d.get("downloaded_at")),
        }
        for d in raw[:MAX_DOCUMENTS]
        if isinstance(d, dict)
    ]


class GareTools:
    def __init__(self, client: BackendClient) -> None:
        self._client = client

    async def search_tenders(
        self,
        *,
        text: str | None = None,
        min_score: int | None = None,
        cpv_prefix: str | None = None,
        deadline_from: date | None = None,
        deadline_to: date | None = None,
        min_value: float | None = None,
        max_value: float | None = None,
        report_status: ReportStatus | None = None,
        include_discarded: bool = False,
        sort: SortOrder | None = None,
        page: int = 1,
    ) -> dict[str, Any]:
        if deadline_from and deadline_to and deadline_from > deadline_to:
            raise InvalidRequestError(
                "deadline_from deve essere uguale o precedente a deadline_to."
            )
        if min_value is not None and max_value is not None and min_value > max_value:
            raise InvalidRequestError("min_value deve essere minore o uguale a max_value.")
        if not 1 <= page <= MAX_PAGE:
            raise InvalidRequestError(f"page: deve essere tra 1 e {MAX_PAGE}.")
        query = (text or "").strip() or None
        mode = "hybrid" if query and not IDENTIFIER_QUERY.match(query) else None
        params = {
            "q": query,
            "mode": mode,
            "min_score": min_score,
            "cpv": cpv_prefix,
            "deadline_from": deadline_from,
            "deadline_to": deadline_to,
            "min_value": min_value,
            "max_value": max_value,
            "report_status": report_status,
            "include_discarded": True if include_discarded else None,
            "sort": sort,
            "page": page,
            "page_size": PAGE_SIZE,
        }
        notes = []
        try:
            body = await self._client.list_tenders(params)
        except SemanticSearchUnavailableError:
            logger.warning("semantic_search_fallback", extra={"fallback": "text"})
            mode = None
            body = await self._client.list_tenders(params | {"mode": None})
            notes.append(NOTE_TEXT_ONLY)
        items = body.get("items") if isinstance(body.get("items"), list) else []
        total = _integer(body.get("total")) or 0
        result: dict[str, Any] = {
            "total": total,
            "page": page,
            "pages": max(1, math.ceil(total / PAGE_SIZE)),
            "items": [tender_summary(t) for t in items if isinstance(t, dict)],
        }
        if query:
            result["search_mode"] = mode or "text"
        not_embedded = _integer(body.get("not_embedded"))
        if mode and not_embedded:
            result["not_embedded"] = not_embedded
            notes.append(NOTE_NOT_EMBEDDED)
        if notes:
            result = {USER_NOTICES_KEY: notes} | result
        return result

    async def get_tender(self, tender_id: int) -> dict[str, Any]:
        _check_tender_id(tender_id)
        raw = await self._client.get_tender(tender_id)
        report = await self._client.get_tender_report(tender_id)
        try:
            frontend = await self._client.get_frontend_tender(tender_id)
        except NotFoundError:
            frontend = {}
        return {
            "id": _integer(raw.get("id")),
            "publication_number": clean_text(raw.get("publication_number"), SHORT_LEN),
            "title": clean_text(raw.get("title"), TITLE_LEN),
            "description": clean_text(raw.get("description"), DESCRIPTION_LEN),
            "buyer": clean_text(raw.get("buyer_name"), NAME_LEN),
            "buyer_city": clean_text(raw.get("buyer_city"), NAME_LEN),
            "cpv_codes": clean_list(raw.get("cpv_codes"), MAX_CPV, 8),
            "notice_type": clean_text(raw.get("notice_type"), SHORT_LEN),
            "estimated_value": _number(raw.get("estimated_value")),
            "currency": clean_text(raw.get("currency"), SHORT_LEN),
            "publication_date": clean_text(raw.get("publication_date"), SHORT_LEN),
            "submission_deadline": rome_time(raw.get("submission_deadline")),
            "relevance_score": _integer(raw.get("relevance_score")),
            "is_relevant": raw.get("is_relevant") is True,
            "discard_reason": clean_text(raw.get("discard_reason"), REASON_LEN),
            "ted_url": clean_text(raw.get("ted_url"), URL_LEN),
            "documents_url": clean_text(raw.get("documents_url"), URL_LEN),
            "watch_status": clean_text(frontend.get("watch_status"), SHORT_LEN),
            "watched_at": clean_text(frontend.get("watched_at"), SHORT_LEN),
            "decision": _decision(frontend.get("decision")),
            "documents": _documents(frontend.get("documents")),
            "report": _report(report),
        }

    async def download_tender_documents(self, tender_id: int) -> dict[str, Any]:
        _check_tender_id(tender_id)
        raw = await self._client.download_tender_documents(tender_id)
        outcome = raw.get("outcome")
        message = clean_text(raw.get("message"), DOWNLOAD_MESSAGE_LEN)
        if outcome not in DOWNLOAD_OUTCOMES or not message:
            raise BackendError(
                "Il servizio delle gare ha restituito un esito del download non valido."
            )
        documents = raw.get("items") if isinstance(raw.get("items"), list) else []
        result: dict[str, Any] = {
            "tender_id": _integer(raw.get("tender_id")) or tender_id,
            "outcome": outcome,
            "message": message,
            "downloaded_count": _integer(raw.get("downloaded_count")) or 0,
            "documents": _downloaded_documents(documents),
            "documents_truncated": len(documents) > MAX_DOCUMENTS,
        }
        if outcome in NOTICE_OUTCOMES:
            result = {USER_NOTICES_KEY: [message]} | result
        return result

    async def get_tender_document(self, tender_id: int, document_id: int) -> dict[str, Any]:
        _check_tender_id(tender_id)
        _check_document_id(document_id)
        info = await self._client.get_document_file_info(tender_id, document_id)
        return {
            "tender_id": tender_id,
            "document_id": document_id,
            "available": True,
            "name": info.get("name"),
            "content_type": info.get("content_type"),
            "size_bytes": info.get("size_bytes"),
        }

    async def list_deadlines(
        self, *, date_from: date | None = None, date_to: date | None = None
    ) -> dict[str, Any]:
        if date_from and date_to and date_from > date_to:
            raise InvalidRequestError("date_from deve essere uguale o precedente a date_to.")
        body = await self._client.list_deadlines({"from": date_from, "to": date_to})
        items = body.get("items") if isinstance(body.get("items"), list) else []
        return {
            "count": len(items),
            "items": [
                {
                    "id": _integer(d.get("tender_id")),
                    "publication_number": clean_text(d.get("publication_number"), SHORT_LEN),
                    "title": clean_text(d.get("title"), TITLE_LEN),
                    "buyer": clean_text(d.get("buyer_name"), NAME_LEN),
                    "submission_deadline": rome_time(d.get("submission_deadline")),
                    "relevance_score": _integer(d.get("relevance_score")),
                    "days_left": _integer(d.get("days_left")),
                    "urgency": clean_text(d.get("urgency"), SHORT_LEN),
                }
                for d in items
                if isinstance(d, dict)
            ],
        }

    async def list_section(self, section: Section) -> dict[str, Any]:
        if section not in SECTION_QUERY:
            raise InvalidRequestError("section: valori ammessi today, watchlist, decisions.")
        items = await self._client.list_frontend_tenders(SECTION_QUERY[section])
        valid = [t for t in items if isinstance(t, dict)]
        return {
            "section": section,
            "count": len(valid),
            "truncated": len(valid) > MAX_SECTION_ITEMS,
            "items": [section_item(t) for t in valid[:MAX_SECTION_ITEMS]],
        }

    async def get_overview(self) -> dict[str, Any]:
        stats = await self._client.get_stats()
        status = await self._client.get_monitoring_status()
        return {
            "new_tenders_today": _integer(stats.get("new_tenders_today")),
            "relevant_tenders": _integer(stats.get("relevant_tenders")),
            "deadlines_next_7_days": _integer(stats.get("deadlines_next_7_days")),
            "reports_to_verify": _integer(stats.get("reports_to_verify")),
            "monitoring_state": clean_text(status.get("state"), SHORT_LEN),
            "last_run_at": rome_time(status.get("last_run_at")),
            "next_run_at": rome_time(status.get("next_run_at")),
        }
