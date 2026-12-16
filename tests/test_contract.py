import re
from datetime import date

import pytest

from gare_agent.tools import GareTools
from tests.fake_backend import FakeBackend, contract

pytestmark = pytest.mark.anyio

FRONTEND_ENDPOINTS = {
    "/api/monitoring/status": set(),
    "/api/tenders": {"published", "watch", "decided"},
    "/api/tenders/{id}": set(),
}


def _template(path: str) -> str:
    path = re.sub(
        r"^/tenders/\d+/documents/\d+/file$", "/tenders/{id}/documents/{document_id}/file", path
    )
    return re.sub(r"/\d+(?=/|$)", "/{id}", path)


def _contract_parameters(path: str) -> set[str]:
    operation = contract()["paths"][path]["get"]
    names = set()
    for parameter in operation.get("parameters", []):
        if "$ref" in parameter:
            name = parameter["$ref"].rsplit("/", 1)[-1]
            parameter = contract()["components"]["parameters"][name]
        if parameter["in"] == "query":
            names.add(parameter["name"])
    return names


async def _exercise_all_tools(backend: FakeBackend) -> None:
    async with backend.client() as client:
        tools = GareTools(client)
        await tools.search_tenders(
            text="cloud",
            min_score=3,
            cpv_prefix="72",
            deadline_from=date(2026, 1, 1),
            deadline_to=date(2026, 2, 1),
            min_value=1,
            max_value=2,
            report_status="none",
            include_discarded=True,
            sort="published",
            page=2,
        )
        await tools.get_tender(102)
        await tools.list_deadlines(date_from=date(2026, 1, 1), date_to=date(2026, 1, 31))
        for section in ("today", "watchlist", "decisions"):
            await tools.list_section(section)  # type: ignore[arg-type]
        await tools.get_overview()
        await tools.download_tender_documents(102)
        await tools.get_tender_document(102, 22)


async def test_every_request_matches_the_backend_contract(backend: FakeBackend) -> None:
    await _exercise_all_tools(backend)
    public_paths = contract()["paths"]
    checked = set()
    for request in backend.requests:
        template = _template(request.url.path)
        if request.method == "POST":
            assert template == "/tenders/{id}/documents/download", template
            assert "post" in public_paths[template]
            assert not request.url.params
            assert request.content == b""
            checked.add(template)
            continue
        assert request.method == "GET"
        params = set(request.url.params.keys())
        if template.startswith("/api/"):
            assert template in FRONTEND_ENDPOINTS, template
            assert params <= FRONTEND_ENDPOINTS[template], (template, params)
        else:
            assert template in public_paths, template
            assert "get" in public_paths[template], template
            assert params <= _contract_parameters(template), (template, params)
        checked.add(template)
    assert checked == {
        "/tenders",
        "/tenders/{id}",
        "/tenders/{id}/report",
        "/deadlines",
        "/stats",
        "/api/tenders",
        "/api/tenders/{id}",
        "/api/monitoring/status",
        "/tenders/{id}/documents/download",
        "/tenders/{id}/documents/{document_id}/file",
    }


def test_search_filters_cover_the_contract_parameters() -> None:
    assert _contract_parameters("/tenders") == {
        "min_score",
        "cpv",
        "deadline_from",
        "deadline_to",
        "min_value",
        "max_value",
        "report_status",
        "q",
        "mode",
        "min_similarity",
        "include_discarded",
        "sort",
        "page",
        "page_size",
    }
