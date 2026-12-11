import json

from gare_agent.agent.grounding import check_answer, citations
from gare_agent.agent.types import (
    Feedback,
    ModelTurn,
    ToolCall,
    ToolResult,
    ToolResults,
    UserMessage,
)

TENDER = {
    "id": 201,
    "publication_number": "700101-2026",
    "cpv_codes": ["72200000", "72500000"],
    "estimated_value": 1250000.0,
}
SEARCH = {"total": 1, "items": [{"id": 202, "publication_number": "700102-2026"}]}


def _entries(question: str = "Parlami delle gare", *, with_results: bool = True) -> list:
    entries: list = [UserMessage(question)]
    if with_results:
        entries += [
            ModelTurn(
                "",
                (
                    ToolCall("c1", "get_tender", {"tender_id": 201}),
                    ToolCall("c2", "search_tenders", {"cpv_prefix": "72"}),
                ),
                "tool_calls",
            ),
            ToolResults(
                (
                    ToolResult("c1", "get_tender", json.dumps(TENDER)),
                    ToolResult("c2", "search_tenders", json.dumps(SEARCH)),
                )
            ),
        ]
    return entries


def test_citations_finds_numbers_ids_and_cpv() -> None:
    text = (
        "La gara 700101-2026 (id 201) e la **Id:** 202, ID gara n. 203.\n"
        "CPV principale: 72200000-7. Scade il 2026-11-17.\n"
        "| Id | Numero | Titolo |\n|---|---|---|\n| 204 | 700104-2026 | Cloud |\n"
    )
    found = citations(text)
    assert found.publication_numbers == ("700101-2026", "700104-2026")
    assert found.tender_ids == ("201", "202", "203", "204")
    assert found.cpv_codes == ("72200000",)


def test_dates_amounts_and_short_cpv_are_not_identifiers() -> None:
    found = citations("Scade il 17/11/2026 alle 13:00, vale 1.250.000 €, CPV 72, ore 2026-11-17.")
    assert not found


def test_answer_built_on_tool_results_passes() -> None:
    report = check_answer(
        "Gara 700101-2026 (id 201), CPV 72200000, e gara 700102-2026 (id 202).", _entries()
    )
    assert report.ok
    assert report.used_tools


def test_invented_identifiers_are_reported() -> None:
    report = check_answer("Ecco la gara 123456-2026 (id 123456) con CPV 721111.", _entries())
    assert not report.ok
    assert report.unknown.publication_numbers == ("123456-2026",)
    assert report.unknown.tender_ids == ("123456",)
    assert report.unknown.cpv_codes == ("721111",)
    feedback = report.feedback()
    assert "123456-2026" in feedback
    assert "id 123456" in feedback
    assert "721111" in feedback


def test_numbers_from_the_question_or_the_arguments_are_allowed() -> None:
    entries = _entries("La gara 999999-2026 con id 999 esiste?")
    report = check_answer("La gara 999999-2026 (id 999) non esiste.", entries)
    assert report.ok


def test_cpv_prefix_of_a_known_code_is_allowed() -> None:
    assert check_answer("Rientra nel CPV 72500.", _entries()).ok


def test_answer_without_tools_and_without_identifiers() -> None:
    report = check_answer("Posso aiutarti solo con le gare.", _entries(with_results=False))
    assert report.ok
    assert not report.used_tools


def test_answer_without_tools_that_cites_tenders_fails() -> None:
    report = check_answer("C'è la gara 700101-2026.", _entries(with_results=False))
    assert not report.ok


def test_feedback_entries_do_not_count_as_sources() -> None:
    entries = [*_entries(with_results=False), Feedback("Hai citato 555555-2026")]
    assert not check_answer("Gara 555555-2026.", entries).ok


def test_ids_inside_tool_values_are_not_sources() -> None:
    entries = _entries()
    assert not check_answer("La gara con id 1250000.", entries).ok
