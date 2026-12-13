"""Offline tests for the registration topic guard."""

import pytest

from app.api.models import ProcedureClassification, ProceduralRequest
from app.services.procedural_service import ProceduralService
from procedural.classifier import ProcedureClassifier
from procedural.generator import (
    ProcedureGenerator,
    _MIGRATION_TERMS,
    is_migration_registration_query,
)


POSITIVE_QUERIES = [
    "¿Cómo hago el registro migratorio?",
    "registro migratorio estudiante extranjero",
    "enregistrement migratoire etudiant etranger",
    "MIGRACIÓN",
    "\u043c\u0438\u0433\u0440\u0430\u0446\u0438\u044f",
]

NEGATIVE_QUERIES = [
    "¿Cómo registro mi coche en Rusia?",
    "¿Cómo registro un matrimonio en Rusia?",
    "¿Cómo registro mi empresa en Rusia?",
    "registration of a trademark in Russia",
    "registration of a car in Russia",
    "enregistrement d'une entreprise en Russie",
    "¿Cómo me registro en la biblioteca de la universidad?",
    "¿Cómo registro mi tarjeta SIM?",
    "Anmeldung eines Fahrzeugs in Russland",
    "¿Cómo me inscribo en un curso de ruso?",
    "registro de nacimiento de mi hijo en Rusia",
    "¿Cómo registro mi coche siendo extranjero?",
    "registration of a foreign company in Russia",
    "registro de estudiante en la universidad",
    "¿Cómo me registro en el albergue de la universidad?",
]

FAIL_CLOSED_QUERIES = [
    "registration of a foreign student",
    "Anmeldung auslaendischer Student",
    "¿Cómo me registro como estudiante extranjero?",
    "¿Cómo registro mi coche siendo estudiante extranjero?",
    "¿Cómo registro mi empresa como estudiante extranjero?",
    "registration of a car for a foreign student",
    "¿Cómo registro mi tarjeta SIM como estudiante extranjero?",
    "¿Dónde me registro como estudiante extranjero al llegar?",
    "¿Dónde me registro al llegar a Rusia?",
]

CHUNK = {
    "id": "КубГУ (иностранные студенты)::0",
    "source": "synthetic",
    "source_url": "https://example.test/registration",
    "title": "Регистрация иностранных студентов",
    "content": (
        "ПРОЦЕСС:\n1. Подать документы\n"
        "ДОКУМЕНТЫ:\n- Паспорт\n"
        "СРОКИ: В течение 7 рабочих дней\n"
        "КУДА ОБРАЩАТЬСЯ: Паспортный отдел"
    ),
}
NOT_PASSED = object()


def generator():
    return ProcedureGenerator({
        CHUNK["id"]: {
            "title": CHUNK["title"],
            "source_url": CHUNK["source_url"],
            "procedure_type": "registration",
            "source_trust": 0.9,
            "rationale": "Synthetic review",
            "reviewed": True,
            "reviewed_by": "test",
            "reviewed_date": "2026-01-01",
        }
    })


def test_topic_terms_match_unicode_escapes():
    assert _MIGRATION_TERMS == ("migrat", "migraci", "\u043c\u0438\u0433\u0440\u0430\u0446")


@pytest.mark.parametrize("query", POSITIVE_QUERIES)
def test_migration_topics_are_recognized(query):
    assert is_migration_registration_query(query)


@pytest.mark.parametrize("term", _MIGRATION_TERMS)
def test_each_migration_term_is_sufficient(term):
    assert is_migration_registration_query(term)


@pytest.mark.parametrize("query", NEGATIVE_QUERIES + FAIL_CLOSED_QUERIES)
def test_unrelated_topics_are_rejected(query):
    assert not is_migration_registration_query(query)
    result = generator().generate_steps("registration", [CHUNK], query=query)
    assert result.status != "complete"
    assert not any(CHUNK["id"] in step.evidence_chunk_ids for step in result.steps)


def test_same_script_keeps_lexical_admission():
    query = "регистрация"
    assert not is_migration_registration_query(query)
    assessment = generator().assess_chunk(CHUNK, "registration", query)
    assert assessment["relevance_basis"] == "lexical"
    assert assessment["admissible"]


def test_cross_script_visa_also_requires_topic_guard():
    query = "¿Cómo prorrogo mi visa de estudiante?"
    assert ProcedureClassifier().classify(query).procedure_type == "visa"
    instance = generator()
    instance.evidence_map[CHUNK["id"]]["procedure_type"] = "visa"
    assessment = instance.assess_chunk(CHUNK, "visa", query)
    assert assessment["relevance_basis"] == "cross_script_type_match"
    assert assessment["admissible"] is False


class ClassicRAG:
    def __init__(self):
        self.calls = []

    def retrieve_evidence(self, query, *, correlation_id=None, retrieval_query=NOT_PASSED):
        self.calls.append((query, None, retrieval_query))
        return {
            "search_mode": "keyword",
            "evidence_assessment": {"sufficient": True},
            "results": [CHUNK],
        }


class AdaptiveRAG(ClassicRAG):
    def retrieve_evidence_adaptive(
        self, query, language, *, correlation_id=None, retrieval_query=NOT_PASSED
    ):
        self.calls.append((query, language, retrieval_query))
        return {
            "search_mode": "adaptive_weighted_rrf",
            "evidence_assessment": {"sufficient": True},
            "results": [CHUNK],
        }


@pytest.mark.parametrize("rag_type", [ClassicRAG, AdaptiveRAG])
@pytest.mark.parametrize("query", NEGATIVE_QUERIES + FAIL_CLOSED_QUERIES)
def test_unrelated_registration_neither_expands_nor_admits_cross_script(
    query, rag_type, monkeypatch
):
    rag = rag_type()
    service = ProceduralService(rag, None, translator=None)
    service.generator = generator()
    decision = ProcedureClassification(
        procedure_type="registration", detected_language="fr", confidence=0.9
    )
    monkeypatch.setattr(service.classifier, "classify", lambda *args, **kwargs: decision)

    result = service.recommend(
        ProceduralRequest(
            query=query,
            profile={"country": "synthetic", "visa_type": "student"},
        ),
        correlation_id="synthetic-topic-guard",
    )

    assert rag.calls == [(query, "fr" if rag_type is AdaptiveRAG else None, NOT_PASSED)]
    assert result.status != "complete"
    assert not any(CHUNK["id"] in step.evidence_chunk_ids for step in result.steps)
