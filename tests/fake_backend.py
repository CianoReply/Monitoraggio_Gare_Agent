from __future__ import annotations

import copy
import json
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import yaml

from gare_agent.backend_client import BackendClient
from gare_agent.config import Settings

TESTS_DIR = Path(__file__).parent
FIXTURES = TESTS_DIR / "fixtures"
CONTRACT_PATH = TESTS_DIR / "contract" / "API_CONTRACT.yaml"
BASE_URL = "http://backend.test"

Handler = Callable[[httpx.Request], httpx.Response]


@cache
def contract() -> dict[str, Any]:
    return yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))


def contract_example(path: str) -> Any:
    operation = contract()["paths"][path]["get"]
    example = operation["responses"]["200"]["content"]["application/json"]["example"]
    return copy.deepcopy(example)


def download_example(name: str, tender_id: int | None = None) -> dict[str, Any]:
    operation = contract()["paths"]["/tenders/{id}/documents/download"]["post"]
    content = operation["responses"]["200"]["content"]["application/json"]
    example = copy.deepcopy(content["examples"][name]["value"])
    if tender_id is not None:
        example["tender_id"] = tender_id
        for item in example["items"]:
            item["tender_id"] = tender_id
    return example


def document_file(name: str = "Disciplinare gara IBM.pdf") -> httpx.Response:
    return httpx.Response(
        200,
        content=b"%PDF-1.7 prova",
        headers={
            "content-type": "application/pdf",
            "content-disposition": f'attachment; filename="{name}"',
        },
    )


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": code, "message": message})


def default_routes() -> dict[str, Handler]:
    tender = contract_example("/tenders/{id}")
    report = contract_example("/tenders/{id}/report")
    report["tender_id"] = tender["id"]
    sections = {
        "published=today": fixture("fe_section_today.json"),
        "watch=active": fixture("fe_section_watchlist.json"),
        "decided=true": fixture("fe_section_decisions.json"),
    }

    def frontend_list(request: httpx.Request) -> httpx.Response:
        key = request.url.query.decode()
        if key not in sections:
            return error(
                422, "validation_error", "Indicare uno solo tra published, watch e decided."
            )
        return httpx.Response(200, json=sections[key])

    return {
        "/tenders": lambda r: httpx.Response(200, json=contract_example("/tenders")),
        f"/tenders/{tender['id']}": lambda r: httpx.Response(200, json=tender),
        f"/tenders/{tender['id']}/report": lambda r: httpx.Response(200, json=report),
        "/deadlines": lambda r: httpx.Response(200, json=contract_example("/deadlines")),
        "/stats": lambda r: httpx.Response(200, json=contract_example("/stats")),
        "/api/monitoring/status": lambda r: httpx.Response(
            200, json=fixture("fe_monitoring_status.json")
        ),
        f"/api/tenders/{tender['id']}": lambda r: httpx.Response(
            200, json=fixture("fe_tender_102.json")
        ),
        "/api/tenders": frontend_list,
        f"/tenders/{tender['id']}/documents/download": lambda r: httpx.Response(
            200, json=download_example("not_available", tender["id"])
        ),
        f"/tenders/{tender['id']}/documents/22/file": lambda r: document_file(),
    }


class FakeBackend:
    def __init__(self, routes: dict[str, Handler] | None = None) -> None:
        self.routes = default_routes()
        if routes:
            self.routes.update(routes)
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        handler = self.routes.get(request.url.path)
        if handler is None:
            if request.url.path.endswith("/report"):
                return error(404, "report_not_found", "La gara non ha ancora un report.")
            return error(404, "tender_not_found", "La gara non esiste.")
        return handler(request)

    def client(self, **kwargs: Any) -> BackendClient:
        settings = kwargs.pop("settings", None) or Settings(backend_url=BASE_URL)
        return BackendClient(settings, transport=httpx.MockTransport(self.handle), **kwargs)
