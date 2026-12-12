"""Offline tests for curated evidence and adaptive retrieval integration."""

import copy

import pytest

from enhanced_rag import EnhancedRAGModule, OfficialDocumentLibrary
from app.api.models import ProcedureStep
from procedural.generator import ProcedureGenerator
from retrieval.chunks import build_chunks_from_library
from retrieval.fusion import weighted_reciprocal_rank_fusion
from retrieval.sparse import BM25Retriever


@pytest.fixture(scope="module")
def corpus():
    library = OfficialDocumentLibrary.__new__(OfficialDocumentLibrary)
    library.documents = {}
    library._initialize_documents()
    library._flatten_documents()
    return build_chunks_from_library(library)


def _rendered_hits(corpus, query):
    retriever = BM25Retriever(use_query_expansion=False, rrf_k=60)
    retriever.index(corpus)
    results = retriever.search(query, top_k=5)
    fused = weighted_reciprocal_rank_fusion(
        {"bm25_original": results}, {"bm25_original": 0.8}, k=60, top_k=5
    )
    return EnhancedRAGModule.render_adaptive_results(fused)


def _test_review(chunk, procedure_type):
    return {
        chunk["id"]: {
            "title": chunk["title"],
            "source_url": chunk["source_url"],
            "procedure_type": procedure_type,
            "source_trust": 0.9,
            "rationale": "Synthetic test review; not a human source review",
            "reviewed": True,
            "reviewed_by": "test",
            "reviewed_date": "2026-01-01",
        }
    }


def test_draft_map_covers_builtin_corpus_without_approvals(corpus):
    evidence_map = ProcedureGenerator().evidence_map
    assert set(evidence_map) == {chunk.id for chunk in corpus}
    reviewed_id = "КубГУ (иностранные студенты)::0"
    assert {chunk_id for chunk_id, entry in evidence_map.items() if entry["reviewed"]} == {reviewed_id}
    for chunk in corpus:
        entry = evidence_map[chunk.id]
        assert entry["title"] == chunk.title
        assert entry["source_url"] == chunk.source_url
        if chunk.id == reviewed_id:
            assert entry["reviewed"] is True
            assert entry["reviewed_by"] == "Joan Tarazona"
            assert entry["reviewed_date"] == "2026-12-12"
            assert entry["source_trust"] == 0.7
            assert entry["procedure_type"] == "registration"
            assert entry["source_url"] == "https://www.kubsu.ru/ru/education/education_of_foreign_citizens"
        else:
            assert entry["reviewed"] is False
            assert entry["reviewed_by"] is None
            assert entry["reviewed_date"] is None
            assert entry["source_trust"] == 0.0
        assert 0 <= entry["source_trust"] <= 1
        assert entry["rationale"]


def test_real_bm25_render_filter_and_generator_ignore_rrf_scale(corpus):
    query = "visa estudiante"
    hits = _rendered_hits(corpus, query)
    chunk = next(item for item in hits if item["id"] == "ГУВМ МВД::1")
    assert 0.015 < chunk["relevance"] < 0.017
    generator = ProcedureGenerator(_test_review(chunk, "visa"))

    admitted = generator.filter_admissible_chunks(hits, "visa", query)
    assert [item["id"] for item in admitted] == [chunk["id"]]
    result = generator.generate_steps("visa", admitted, query=query)
    assert result.status == "complete"
    assert result.steps
    assert result.steps[0].source_trust == 0.9
    assert result.steps[0].query_relevance >= 0.5
    assert result.steps[0].evidence_confidence == min(
        result.steps[0].source_trust, result.steps[0].query_relevance
    )

    unrelated = generator.assess_chunk(chunk, "visa", "completely unrelated topic")
    assert unrelated["query_relevance"] == 0
    assert unrelated["admissible"] is False
    spoofed = dict(chunk, relevance=999, score=999, evidence_confidence=1.0)
    assert generator.assess_chunk(spoofed, "visa", query) == generator.assess_chunk(
        chunk, "visa", query
    )


@pytest.mark.parametrize("procedure_type", ["registration", "migration"])
def test_reviewed_bank_chunk_never_admitted_for_migration(corpus, procedure_type):
    bank = next(chunk for chunk in corpus if chunk.id == "Банк::0")
    payload = bank.to_result_dict(1 / 63, "adaptive_weighted_rrf")
    generator = ProcedureGenerator(_test_review(payload, "other"))
    assert not generator.filter_admissible_chunks([payload], procedure_type, "cuenta bancaria")
    result = generator.generate_steps(procedure_type, [payload], query="cuenta bancaria")
    assert result.status == "abstained"
    assert result.steps == []
    assert result.abstention_reason == "no_admissible_evidence_for_procedure_type"


def test_unreviewed_unknown_or_invalid_review_is_fail_closed(corpus):
    chunk = _rendered_hits(corpus, "visa estudiante")[0]
    entry = _test_review(chunk, "visa")
    generator = ProcedureGenerator({})
    assert not generator.assess_chunk(chunk, "visa", "visa estudiante")["admissible"]
    entry[chunk["id"]]["reviewed"] = False
    generator = ProcedureGenerator(entry)
    assert generator.assess_chunk(chunk, "visa", "visa estudiante")["source_trust"] is None
    entry[chunk["id"]]["reviewed"] = True
    entry[chunk["id"]]["reviewed_by"] = ""
    assert not generator.assess_chunk(chunk, "visa", "visa estudiante")["admissible"]
    entry[chunk["id"]]["reviewed_by"] = "test"
    entry[chunk["id"]]["source_trust"] = float("nan")
    assert not generator.assess_chunk(chunk, "visa", "visa estudiante")["admissible"]
    entry[chunk["id"]]["source_trust"] = 0.49
    assert not generator.assess_chunk(chunk, "visa", "visa estudiante")["admissible"]
    entry[chunk["id"]]["source_trust"] = 0.9
    altered = copy.deepcopy(chunk)
    altered["source_url"] = "https://different.example"
    assert not generator.assess_chunk(altered, "visa", "visa estudiante")["admissible"]
    entry[chunk["id"]]["source_url"] = "https://["
    altered["source_url"] = "https://["
    assert not generator.assess_chunk(altered, "visa", "visa estudiante")["admissible"]


def test_old_step_payload_remains_valid():
    step = ProcedureStep(
        step_number=1, title="Example", description="Example action",
        source_url="https://example.test", source_title="Example",
        evidence_confidence=0.8, evidence_chunk_ids=["test::1"],
    )
    assert step.source_trust is None
    assert step.query_relevance is None
    assert step.relevance_basis is None


def test_real_reviewed_registration_russian_controls(corpus):
    chunk = next(chunk for chunk in corpus if chunk.id == "КубГУ (иностранные студенты)::0")
    generator = ProcedureGenerator()
    control = "регистрация иностранных студентов на миграционный учет документы"
    natural = "Как оформить регистрацию иностранного студента в общежитии КубГУ"

    assessment = generator.assess_chunk(chunk, "registration", control)
    assert assessment["query_relevance"] == pytest.approx(0.833333, abs=1e-6)
    assert assessment["relevance_basis"] == "lexical"
    result = generator.generate_steps("registration", [chunk], query=control)
    assert result.status == "complete"
    assert result.steps[0].relevance_basis == "lexical"
    assert result.steps[0].evidence_confidence == 0.7

    assessment = generator.assess_chunk(chunk, "registration", natural)
    assert assessment["query_relevance"] == pytest.approx(0.333333, abs=1e-6)
    assert assessment["relevance_basis"] == "lexical"
    assert generator.generate_steps("registration", [chunk], query=natural).status == "abstained"

    result = generator.generate_steps(
        "registration", [chunk], query="registro migratorio estudiante extranjero"
    )
    assert result.status == "complete"
    assert result.steps[0].relevance_basis == "cross_script_type_match"
    assert result.steps[0].evidence_confidence == 0.7
    assert result.steps[0].responsible_entity == (
        "Департамент по международным связям КубГУ, паспортно-визовый сектор "
        "(общежитие №5, кабинеты 114 и 115)."
    )


def test_relevance_requires_terms_and_matching_explicit_entities(corpus):
    chunk = _rendered_hits(corpus, "visa estudiante")[0]
    generator = ProcedureGenerator(_test_review(chunk, "visa"))
    relevance = generator.assess_chunk(chunk, "visa", "visa estudiante")["query_relevance"]
    missing_entity = generator.assess_chunk(
        chunk, "visa", "visa estudiante ABC-999"
    )["query_relevance"]
    assert relevance > missing_entity


def test_required_slots_contribute_to_relevance(corpus):
    chunk = _rendered_hits(corpus, "visa estudiante")[0]
    generator = ProcedureGenerator(_test_review(chunk, "visa"))
    complete = dict(chunk, content=(
        "PROCESO:\n1. Solicitar visa estudiante.\nDOCUMENTOS:\n- Pasaporte\n"
        "PLAZO: 7 dias\nORGANISMO: Universidad"
    ))
    partial = dict(chunk, content="Solicitar visa estudiante.")
    assert generator.assess_chunk(complete, "visa", "visa estudiante")["query_relevance"] > (
        generator.assess_chunk(partial, "visa", "visa estudiante")["query_relevance"]
    )
