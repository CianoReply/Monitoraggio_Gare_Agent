from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from gare_agent.backend_client import BackendClient
from gare_agent.config import Settings
from gare_agent.text import ROME

DATA_PATH = Path(__file__).parent / "data" / "tenders.json"
BASE_URL = "http://eval-backend.test"
ACTIVE_WATCH = {"watching", "to_deepen", "candidate"}
SIMILARITY_CONCEPT = 0.72
SIMILARITY_BOTH = 0.85
PUBLIC_FIELDS = (
    "id",
    "publication_number",
    "title",
    "description",
    "buyer_name",
    "buyer_city",
    "cpv_codes",
    "estimated_value",
    "publication_date",
    "submission_deadline",
    "relevance_score",
    "is_relevant",
    "discard_reason",
    "documents_url",
)


def _error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": code, "message": message})


def _close_in_meaning(query: str, tender: dict[str, Any]) -> bool:
    return bool(query) and any(
        concept in query or query in concept for concept in tender.get("concepts", ())
    )


def _search_fields(tender: dict[str, Any]) -> dict[str, Any]:
    return {key: tender[key] for key in ("similarity", "match") if key in tender}


def _deadline(tender: dict[str, Any]) -> datetime | None:
    value = tender.get("submission_deadline")
    return datetime.fromisoformat(value) if value else None


def _deadline_day(tender: dict[str, Any]) -> date | None:
    moment = _deadline(tender)
    return moment.astimezone(ROME).date() if moment else None


def _report_status(tender: dict[str, Any]) -> str:
    report = tender.get("report")
    return report["status"] if report else "none"


def _local_minutes(value: str | None) -> str | None:
    if not value:
        return None
    return datetime.fromisoformat(value).astimezone(ROME).strftime("%Y-%m-%dT%H:%M")


class EvalBackend:
    def __init__(self, path: Path = DATA_PATH, *, semantic: bool = True) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        self.semantic = semantic
        self.today = date.fromisoformat(data["today"])
        self.monitoring = data["monitoring"]
        self.tenders: list[dict[str, Any]] = data["tenders"]
        self.requests: list[httpx.Request] = []

    def client(self) -> BackendClient:
        return BackendClient(
            Settings(backend_url=BASE_URL), transport=httpx.MockTransport(self.handle)
        )

    def by_id(self, tender_id: int) -> dict[str, Any] | None:
        return next((t for t in self.tenders if t["id"] == tender_id), None)

    def public(self, tender: dict[str, Any]) -> dict[str, Any]:
        body = {key: tender.get(key) for key in PUBLIC_FIELDS}
        number = tender["publication_number"]
        body |= {
            "notice_type": "cn-standard",
            "currency": "EUR" if tender.get("estimated_value") is not None else None,
            "ted_url": f"https://ted.europa.eu/it/notice/-/detail/{number}",
            "parent_publication_number": None,
            "report_status": _report_status(tender),
        }
        return body

    def frontend(self, tender: dict[str, Any]) -> dict[str, Any]:
        fe = tender["fe"]
        status = _report_status(tender)
        return {
            "id": str(tender["id"]),
            "publication_number": tender["publication_number"],
            "title": tender["title"],
            "buyer_name": tender["buyer_name"],
            "cpv_codes": tender["cpv_codes"],
            "estimated_value": tender.get("estimated_value"),
            "publication_date": tender["publication_date"],
            "submission_deadline": _local_minutes(tender.get("submission_deadline")),
            "relevance_score": tender["relevance_score"],
            "report_status": "absent" if status == "none" else status,
            "watch_status": fe["watch_status"],
            "watched_at": fe["watched_at"],
            "decision": fe["decision"],
            "documents": fe["documents"],
            "report": None,
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method != "GET":
            return _error(405, "method_not_allowed", "Metodo non ammesso.")
        path = request.url.path
        params = request.url.params
        if path == "/tenders":
            return self._list(params)
        if path == "/deadlines":
            return self._deadlines(params)
        if path == "/stats":
            return httpx.Response(200, json=self._stats())
        if path == "/api/monitoring/status":
            return httpx.Response(200, json=self.monitoring)
        if path == "/api/tenders":
            return self._section(params)
        match = re.fullmatch(r"/(api/)?tenders/(\d+)(/report)?", path)
        if match:
            tender = self.by_id(int(match.group(2)))
            if tender is None:
                return _error(404, "tender_not_found", f"La gara {match.group(2)} non esiste.")
            if match.group(3):
                if match.group(1) or not tender.get("report"):
                    return _error(
                        404, "report_not_found", f"La gara {tender['id']} non ha ancora un report."
                    )
                report = {"tender_id": tender["id"], "ai_label": "Contenuto generato con IA"}
                return httpx.Response(200, json=tender["report"] | report)
            body = self.frontend(tender) if match.group(1) else self.public(tender)
            return httpx.Response(200, json=body)
        return _error(404, "not_found", "Risorsa inesistente.")

    def _filter(self, params: httpx.QueryParams) -> list[dict[str, Any]]:
        result = []
        q = (params.get("q") or "").strip().lower()
        hybrid = params.get("mode") == "hybrid"
        for t in self.tenders:
            if params.get("include_discarded") != "true" and t.get("discard_reason"):
                continue
            if "min_score" in params and t["relevance_score"] < int(params["min_score"]):
                continue
            if "cpv" in params and not any(c.startswith(params["cpv"]) for c in t["cpv_codes"]):
                continue
            day = _deadline_day(t)
            if "deadline_from" in params and (
                day is None or day < date.fromisoformat(params["deadline_from"])
            ):
                continue
            if "deadline_to" in params and (
                day is None or day > date.fromisoformat(params["deadline_to"])
            ):
                continue
            value = t.get("estimated_value")
            if "min_value" in params and (value is None or value < float(params["min_value"])):
                continue
            if "max_value" in params and (value is None or value > float(params["max_value"])):
                continue
            if "report_status" in params and _report_status(t) != params["report_status"]:
                continue
            haystack = " ".join(
                [t["title"], t.get("description") or "", t["buyer_name"], t["publication_number"]]
            ).lower()
            by_text = not q or q in haystack
            by_meaning = hybrid and _close_in_meaning(q, t)
            if not (by_text or by_meaning):
                continue
            if hybrid:
                match = "both" if by_text and by_meaning else "semantic" if by_meaning else "text"
                similarity = {"both": SIMILARITY_BOTH, "semantic": SIMILARITY_CONCEPT}.get(match)
                t = t | {"match": match, "similarity": similarity}
            result.append(t)
        return result

    def _list(self, params: httpx.QueryParams) -> httpx.Response:
        hybrid = params.get("mode") == "hybrid"
        if hybrid and not self.semantic:
            return _error(
                503, "semantic_search_unavailable", "La ricerca per significato non è disponibile."
            )
        items = self._filter(params)
        far = datetime.max.replace(tzinfo=ROME)
        sort = params.get("sort", "similarity" if hybrid else "relevance")
        if sort == "similarity":
            items.sort(
                key=lambda t: (
                    -(t["similarity"] or 0),
                    -t["relevance_score"],
                    _deadline(t) or far,
                    t["id"],
                )
            )
        elif sort == "deadline":
            items.sort(key=lambda t: (_deadline(t) or far, t["id"]))
        elif sort == "published":
            items.sort(key=lambda t: (t["publication_date"], t["id"]), reverse=True)
        else:
            items.sort(key=lambda t: (-t["relevance_score"], _deadline(t) or far, t["id"]))
        page = int(params.get("page", 1))
        size = int(params.get("page_size", 20))
        chunk = items[(page - 1) * size : page * size]
        body: dict[str, Any] = {
            "items": [self.public(t) | _search_fields(t) for t in chunk],
            "total": len(items),
            "page": page,
            "page_size": size,
        }
        if hybrid:
            body["not_embedded"] = 0
        return httpx.Response(200, json=body)

    def _deadlines(self, params: httpx.QueryParams) -> httpx.Response:
        start = date.fromisoformat(params["from"]) if "from" in params else self.today
        end = date.fromisoformat(params["to"]) if "to" in params else self.today + timedelta(30)
        if end < start:
            return _error(422, "validation_error", "to deve essere uguale o successivo a from.")
        rows = []
        for t in sorted(
            self.tenders, key=lambda t: _deadline(t) or datetime.max.replace(tzinfo=ROME)
        ):
            day = _deadline_day(t)
            if not t["is_relevant"] or t.get("discard_reason") or day is None:
                continue
            if start <= day <= end:
                days_left = (day - self.today).days
                urgency = "high" if days_left <= 3 else "medium" if days_left <= 7 else "low"
                rows.append(
                    {
                        "tender_id": t["id"],
                        "publication_number": t["publication_number"],
                        "title": t["title"],
                        "buyer_name": t["buyer_name"],
                        "submission_deadline": t["submission_deadline"],
                        "relevance_score": t["relevance_score"],
                        "days_left": days_left,
                        "urgency": urgency,
                    }
                )
        return httpx.Response(200, json={"items": rows})

    def _stats(self) -> dict[str, int]:
        relevant = [t for t in self.tenders if t["is_relevant"] and not t.get("discard_reason")]
        week_end = self.today + timedelta(7)
        return {
            "new_tenders_today": sum(
                1 for t in self.tenders if t["publication_date"] == self.today.isoformat()
            ),
            "relevant_tenders": len(relevant),
            "deadlines_next_7_days": sum(
                1 for t in relevant if (d := _deadline_day(t)) and self.today <= d <= week_end
            ),
            "reports_to_verify": sum(1 for t in self.tenders if _report_status(t) == "to_review"),
        }

    def _section(self, params: httpx.QueryParams) -> httpx.Response:
        keys = [k for k in ("published", "watch", "decided") if k in params]
        if len(keys) != 1:
            return _error(
                422, "validation_error", "Indicare uno solo tra published, watch e decided."
            )
        key = keys[0]
        if key == "published":
            items = [t for t in self.tenders if t["publication_date"] == self.today.isoformat()]
        elif key == "watch":
            items = [t for t in self.tenders if t["fe"]["watch_status"] in ACTIVE_WATCH]
        else:
            items = [t for t in self.tenders if t["fe"]["decision"]]
            items.sort(key=lambda t: t["fe"]["decision"]["decided_at"], reverse=True)
        return httpx.Response(200, json=[self.frontend(t) for t in items])
