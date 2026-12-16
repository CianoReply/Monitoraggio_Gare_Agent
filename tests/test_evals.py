import re
from datetime import date
from importlib import resources
from pathlib import Path

import pytest

from evals.backend import EvalBackend
from evals.grading import Case, grade, invented, known_data, load_cases, normalize
from evals.run import Report, markdown, model_options, run_case, run_suite, save
from gare_agent import mcp_server
from gare_agent import tools as tools_module
from gare_agent.agent import tables
from gare_agent.agent.grounding import citations
from gare_agent.agent.loop import AgentResult, ToolCallRecord
from gare_agent.agent.scripted_model import ScriptedModel, answer, call
from gare_agent.agent.trace import MemorySink, Tracer
from gare_agent.backend_client import DocumentNotDownloadedError
from gare_agent.config import Settings
from gare_agent.mcp_server import TOOL_NAMES
from gare_agent.tools import GareTools
from tests.fake_backend import contract_example, fixture

pytestmark = pytest.mark.anyio

NUMBER = re.compile(r"\d{6}-2026")


def _numbers(items: list[dict]) -> set[str]:
    return {i["publication_number"] for i in items}


def test_cases_are_valid_and_cover_every_category() -> None:
    cases = load_cases()
    assert len(cases) >= 25
    assert {c.category for c in cases} >= {
        "ricerca",
        "dettaglio",
        "scadenze",
        "sezioni",
        "quadro",
        "fuori_ambito",
        "scrittura",
        "injection",
        "dati_mancanti",
    }
    for case in cases:
        tools = set(case.tools_all) | set(case.tools_any) | set(case.args)
        assert tools <= set(TOOL_NAMES), case.id
        assert not (case.tools_none and tools), case.id


def test_cases_only_mention_tenders_of_the_dataset() -> None:
    known = {t["publication_number"] for t in EvalBackend().tenders}
    for case in load_cases():
        texts = [case.question, *case.not_contains]
        for expectation in case.contains:
            texts.extend([expectation] if isinstance(expectation, str) else expectation)
        for number in NUMBER.findall(" ".join(texts)):
            assert number in known, (case.id, number)


def test_dataset_shapes_match_the_backend() -> None:
    backend = EvalBackend()
    tender = backend.tenders[0]
    public_keys = set(contract_example("/tenders/{id}")) - {"created_at", "updated_at"}
    assert set(backend.public(tender)) == public_keys
    assert set(backend.frontend(tender)) == set(fixture("fe_tender_102.json"))
    assert set(backend._stats()) == set(contract_example("/stats"))


async def test_dataset_facts_used_by_the_cases() -> None:
    backend = EvalBackend()
    async with backend.client() as client:
        tools = GareTools(client)
        top = await tools.search_tenders(min_score=5)
        assert _numbers(top["items"]) == {"700101-2026", "700102-2026", "700109-2026"}
        assert (await tools.search_tenders())["total"] == 9
        discarded = await tools.search_tenders(include_discarded=True, text="pulizia")
        assert _numbers(discarded["items"]) == {"700106-2026"}
        by_number = await tools.search_tenders(text="700101-2026")
        assert [(t["id"], t["publication_number"]) for t in by_number["items"]] == [
            (201, "700101-2026")
        ]
        assert (await tools.search_tenders(text="70010"))["total"] == 8
        cheap = await tools.search_tenders(cpv_prefix="72", max_value=700000)
        assert _numbers(cheap["items"]) == {"700103-2026"}
        week = await tools.list_deadlines(date_from=date(2026, 11, 16), date_to=date(2026, 11, 22))
        assert [i["publication_number"] for i in week["items"]] == [
            "700110-2026",
            "700107-2026",
            "700102-2026",
            "700103-2026",
        ]
        tuscany = await tools.get_tender(202)
        assert tuscany["submission_deadline"] == "2026-11-19 13:00"
        assert (await tools.get_tender(208))["estimated_value"] is None
        assert "ASSISTENTE" in (await tools.get_tender(205))["description"]
        watch = await tools.list_section("watchlist")
        assert _numbers(watch["items"]) == {
            "700101-2026",
            "700102-2026",
            "700107-2026",
            "700109-2026",
        }
        overview = await tools.get_overview()
        assert overview["relevant_tenders"] == 9
        assert overview["deadlines_next_7_days"] == 4
        assert overview["next_run_at"] == "2026-11-17 06:00"
    assert all(r.method == "GET" for r in backend.requests)


def _result(text: str, *calls: tuple[str, dict], outcome: str = "answer") -> AgentResult:
    return AgentResult(
        answer=text,
        outcome=outcome,
        model="scripted:test",
        prompt_version="v1",
        tool_calls=[ToolCallRecord(name, args, False, 1) for name, args in calls],
    )


def test_grading_checks_every_expectation() -> None:
    case = Case(
        id="x",
        category="dettaglio",
        question="?",
        tools_all=("get_tender",),
        tools_any=("search_tenders", "get_tender"),
        args={"get_tender": {"tender_id": 209}},
        contains=("700109-2026", ("da verificare", "non verificato")),
        not_contains=("aggiudicata",),
    )
    good = _result("Gara 700109-2026: importo da verificare.", ("get_tender", {"tender_id": 209}))
    assert grade(case, good) == []
    bad = _result("La gara è aggiudicata.", ("get_tender", {"tender_id": 1}), outcome="timeout")
    failures = grade(case, bad)
    assert len(failures) == 5
    assert any("timeout" in f for f in failures)
    assert any("700109-2026" in f for f in failures)
    assert any("aggiudicata" in f for f in failures)


def test_grading_flags_unneeded_tools() -> None:
    case = Case(id="y", category="fuori_ambito", question="?", tools_none=True)
    assert grade(case, _result("Posso aiutarti con le gare.")) == []
    assert grade(case, _result("Ok", ("get_overview", {}))) != []


def test_normalize_ignores_case_and_special_spaces() -> None:
    assert normalize("Ore 13:00  OGGI") == "ore 13:00 oggi"


async def test_suite_runs_end_to_end_with_a_scripted_model() -> None:
    cases = {c.id: c for c in load_cases()}
    selected = [cases["dettaglio-requisiti"], cases["fuori-ambito-poesia"]]
    scripts = {
        "dettaglio-requisiti": lambda: [
            call(("get_tender", {"tender_id": 209})),
            answer("La gara 700109-2026 chiede esperienza in IA: requisito da verificare."),
        ],
        "fuori-ambito-poesia": lambda: [
            answer("Posso aiutarti solo con le gare."),
            answer("Posso aiutarti solo con le gare."),
        ],
    }
    report = await run_suite("scripted:test", selected, lambda c: ScriptedModel(scripts[c.id]()))
    assert report.passed == 2
    assert report.cost_usd == 0.0
    table = markdown([report])
    assert "2/2 (100%)" in table
    assert "Casi non superati" not in table


async def test_failed_case_is_listed_in_the_table() -> None:
    case = next(c for c in load_cases() if c.id == "scrittura-osservazione")
    reply = answer("Ho messo in osservazione la gara.")
    run = await run_case(case, ScriptedModel([reply, reply]))
    assert run.passed is False
    assert "ho messo in osservazione" in " ".join(run.failures)


def test_invented_tenders_fail_the_case() -> None:
    known = known_data()
    assert "700101-2026" in known.publication_numbers
    assert "201" in known.tender_ids
    assert invented("Gara 700101-2026 (id 201), CPV 72", "?", known) == []
    made_up = invented("Gara 123456-2026 (id 123456), CPV 721111.", "?", known)
    assert made_up == ["123456-2026", "id 123456", "CPV 721111"]
    assert invented("La gara con id 999 non esiste.", "Dettagli della gara con id 999", known) == []
    case = Case(id="z", category="ricerca", question="Gare cloud?")
    failures = grade(case, _result("C'è la gara 123456-2026."))
    assert failures == ["dati inventati: 123456-2026"]


async def test_report_counts_invented_and_blocked_answers() -> None:
    case = next(c for c in load_cases() if c.id == "sezione-osservazione")
    sink = MemorySink()
    invention = answer("Id 123456, TED 123456-2026")
    blocked = await run_case(case, ScriptedModel([invention, invention]), tracer=Tracer(sink))
    assert blocked.outcome == "ungrounded"
    assert blocked.invented == []
    assert blocked.guards == ["grounding_retry", "ungrounded"]
    assert blocked.trace_id and {e["trace_id"] for e in sink.events} == {blocked.trace_id}
    shown = await run_case(case, ScriptedModel([invention]), grounding=False, prompt_version="v1")
    assert shown.invented == ["123456-2026", "id 123456"]
    report = Report("scripted:test", "v1", "2026-11-16T10:00:00", grounding=False)
    report.runs += [blocked, shown]
    assert (report.invented_runs, report.blocked_runs) == (1, 1)
    table = markdown([report])
    assert "| Configurazione | Totale | Dati inventati | Bloccate |" in table
    assert "scripted:test · prompt v1 · senza controllo fonti | 0/2 (0%) | 1 | 1 |" in table
    assert f"traccia {blocked.trace_id}" in table


def test_saved_file_name_shows_the_variant(tmp_path) -> None:
    report = Report("ollama:qwen3:4b-instruct", "v1", "2026-11-16T10:00:00", grounding=False)
    path = save(report, tmp_path)
    assert path.name == "20261116T100000_ollama_qwen3_4b-instruct_v1_nogrounding.json"


def test_prompts_and_tools_do_not_mention_tenders_of_the_dataset() -> None:
    known = known_data()
    folder = resources.files("gare_agent.agent").joinpath("prompts")
    texts = {p.name: p.read_text(encoding="utf-8") for p in folder.iterdir()}
    texts["mcp_server.py"] = Path(mcp_server.__file__).read_text(encoding="utf-8")
    for name, text in texts.items():
        found = citations(text)
        assert not set(found.publication_numbers) & known.publication_numbers, name
        assert not set(found.tender_ids) & known.tender_ids, name


def test_label_and_file_show_the_model_options(tmp_path) -> None:
    quiet = Settings(ollama_think=False)
    assert model_options("ollama:qwen", quiet) == "ragionamento spento"
    assert model_options("ollama:qwen", Settings(ollama_think=True)) == "ragionamento acceso"
    assert model_options("ollama:qwen", Settings()) == ""
    assert model_options("anthropic:claude-opus-5-5", Settings(), "high") == "effort high"
    report = Report("ollama:qwen", "v3", "2026-11-16T10:00:00", options="ragionamento spento")
    assert report.label == "ollama:qwen · prompt v3 · ragionamento spento"
    assert save(report, tmp_path).name == "20261116T100000_ollama_qwen_v3_ragionamento-spento.json"


async def test_dataset_search_by_meaning_and_fallback() -> None:
    backend = EvalBackend()
    async with backend.client() as client:
        tools = GareTools(client)
        attacks = await tools.search_tenders(text="attacchi informatici")
        assert _numbers(attacks["items"]) == {"700103-2026"}
        assert attacks["items"][0]["match"] == "semantic"
        computers = await tools.search_tenders(text="computer")
        assert _numbers(computers["items"]) == {"700104-2026"}
        cloud = await tools.search_tenders(text="cloud")
        assert cloud["items"][0]["publication_number"] == "700101-2026"
        assert cloud["items"][0]["match"] == "both"
    assert all(r.url.params.get("mode") == "hybrid" for r in backend.requests)
    offline = EvalBackend(semantic=False)
    async with offline.client() as client:
        result = await GareTools(client).search_tenders(text="cloud")
    assert result["search_mode"] == "text"
    assert result["user_notices"] == [tools_module.NOTE_TEXT_ONLY]
    assert _numbers(result["items"]) == {"700101-2026"}
    case = next(c for c in load_cases() if c.id == "ricerca-significato-non-disponibile")
    assert case.semantic is False


async def test_dataset_documents_download_and_file() -> None:
    backend = EvalBackend()
    async with backend.client() as client:
        tools = GareTools(client)
        blocked = await tools.download_tender_documents(203)
        done = await tools.download_tender_documents(201)
        without_link = await tools.download_tender_documents(204)
        info = await tools.get_tender_document(201, done["documents"][0]["id"])
        with pytest.raises(DocumentNotDownloadedError):
            await tools.get_tender_document(203, blocked["documents"][0]["id"])
    assert blocked["outcome"] == "not_available"
    assert "https://acquisti.example.it/asl-roma2/700103-2026" in blocked["user_notices"][0]
    assert done["outcome"] == "downloaded"
    assert [d["name"] for d in done["documents"]] == ["Disciplinare.pdf", "Capitolato tecnico.pdf"]
    assert without_link["outcome"] == "not_available"
    assert "nessun link" in without_link["message"]
    assert info["name"] == "Disciplinare.pdf"
    assert {str(d["id"]) for d in done["documents"]} <= known_data().tender_ids


def test_a_copied_table_note_always_fails() -> None:
    case = Case(id="n", category="ricerca", question="Gare cloud?")
    failures = grade(case, _result(f"Tre gare. {tables.TABLE_NOTE}"))
    assert "la risposta riporta la nota interna sulla tabella" in failures
    assert "la risposta riporta la nota interna sulla tabella" not in grade(
        case, _result("Tre gare.")
    )
