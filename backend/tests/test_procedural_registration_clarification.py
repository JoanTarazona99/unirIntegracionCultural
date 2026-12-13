"""Offline tests for clarification of non-migration registration requests."""

import pytest

from app.api.models import ProcedureClassification, ProceduralRequest
from app.services.procedural_service import ProceduralService
from procedural.generator import is_migration_registration_query
from tests.test_procedural_localization import (
    ORIGINAL_WARNING,
    TRANSLATED_WARNING,
    make_service,
    recommend,
)


QUESTIONS = {
    "es": (
        "Por ahora solo puedo orientarte sobre el registro migratorio de estudiantes "
        "extranjeros en Rusia. ¿Es eso lo que necesitas? Si es así, vuelve a preguntar "
        "incluyendo «registro migratorio»."
    ),
    "en": (
        "For now I can only guide you on migration registration for international "
        "students in Russia. Is that what you need? If so, please ask again including "
        "“migration registration”."
    ),
    "fr": (
        "Pour l'instant, je ne peux vous orienter que sur l'enregistrement migratoire "
        "des étudiants étrangers en Russie. Est-ce bien ce dont vous avez besoin ? "
        "Si oui, posez à nouveau votre question en incluant « enregistrement migratoire »."
    ),
    "de": (
        "Derzeit kann ich nur zur Migrationsregistrierung für ausländische Studierende "
        "in Russland beraten. Ist es das, was Sie brauchen? Falls ja, stellen Sie die "
        "Frage bitte erneut mit dem Begriff „Migrationsregistrierung“."
    ),
    "ru": (
        "Сейчас я могу помочь только с миграционным учётом иностранных студентов в "
        "России. Это то, что вам нужно? Если да, задайте вопрос ещё раз, указав "
        "«миграционный учёт»."
    ),
}

NON_MIGRATION_QUERIES = [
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
    "¿Cómo registro mi coche siendo estudiante extranjero?",
    "¿Cómo registro mi empresa como estudiante extranjero?",
    "registration of a car for a foreign student",
    "¿Cómo registro mi tarjeta SIM como estudiante extranjero?",
    "¿Dónde me registro como estudiante extranjero al llegar?",
    "¿Dónde me registro al llegar a Rusia?",
]

PROFILE = {"country": "synthetic", "visa_type": "student", "russian_level": "A1"}
SOURCE_TEXT = "SYNTHETIC_SOURCE_TEXT_NOT_FOR_CLARIFICATION"


class ClassicRAG:
    def __init__(self):
        self.calls = []

    def retrieve_evidence(self, query, *, correlation_id=None, retrieval_query=None):
        self.calls.append((query, None, retrieval_query))
        return {
            "search_mode": "keyword",
            "evidence_assessment": {"sufficient": False},
            "results": [{"id": "synthetic::0", "content": SOURCE_TEXT}],
        }


class AdaptiveRAG(ClassicRAG):
    def retrieve_evidence_adaptive(
        self, query, language, *, correlation_id=None, retrieval_query=None
    ):
        self.calls.append((query, language, retrieval_query))
        return {
            "search_mode": "adaptive_weighted_rrf",
            "evidence_assessment": {"sufficient": False},
            "results": [{"id": "synthetic::0", "content": SOURCE_TEXT}],
        }


@pytest.mark.parametrize("rag_type", [ClassicRAG, AdaptiveRAG])
@pytest.mark.parametrize("query", NON_MIGRATION_QUERIES)
def test_non_migration_requests_clarify_without_retrieval(query, rag_type):
    rag = rag_type()
    result = ProceduralService(rag, None).recommend(
        ProceduralRequest(query=query, profile=PROFILE), correlation_id="synthetic-clarify"
    )
    assert result.status == "needs_clarification"
    assert result.steps == []
    assert rag.calls == []
    assert result.clarification_questions
    assert SOURCE_TEXT not in result.model_dump_json()


@pytest.mark.parametrize("language", ["es", "en", "fr", "de", "ru", "pt"])
def test_question_language_and_migration_term(language, monkeypatch):
    rag = ClassicRAG()
    service = ProceduralService(rag, None)
    decision = ProcedureClassification(
        procedure_type="registration", detected_language=language, confidence=0.9
    )
    monkeypatch.setattr(service.classifier, "classify", lambda *args, **kwargs: decision)

    result = service.recommend(
        ProceduralRequest(query="registro", profile=PROFILE), correlation_id="synthetic-language"
    )
    expected_language = language if language in QUESTIONS else "es"
    assert result.language == expected_language
    assert result.detected_language == language
    assert result.clarification_questions == [QUESTIONS[expected_language]]
    assert is_migration_registration_query(result.clarification_questions[0])
    assert rag.calls == []


def test_explicit_supported_language_is_respected(monkeypatch):
    service = ProceduralService(ClassicRAG(), None)
    decision = ProcedureClassification(
        procedure_type="registration", detected_language="es", confidence=0.9
    )
    monkeypatch.setattr(service.classifier, "classify", lambda *args, **kwargs: decision)
    result = service.recommend(
        ProceduralRequest(query="registro", language="de", profile=PROFILE),
        correlation_id="synthetic-language-override",
    )
    assert result.language == "de"
    assert result.clarification_questions == [QUESTIONS["de"]]


def test_explicit_language_overrides_unsupported_detected_language(monkeypatch):
    rag = ClassicRAG()
    service = ProceduralService(rag, None)
    decision = ProcedureClassification(
        procedure_type="registration", detected_language="pt", confidence=0.9
    )
    monkeypatch.setattr(service.classifier, "classify", lambda *args, **kwargs: decision)

    for language, expected in [("de", "de"), (None, "es")]:
        result = service.recommend(
            ProceduralRequest(query="registro", language=language, profile=PROFILE),
            correlation_id="synthetic-language-override",
        )
        assert result.language == expected
        assert result.detected_language == "pt"
        assert result.clarification_questions == [QUESTIONS[expected]]
    assert rag.calls == []


def test_low_confidence_registration_still_uses_localized_topic_question(monkeypatch):
    rag = ClassicRAG()
    service = ProceduralService(rag, None)
    decision = ProcedureClassification(
        procedure_type="registration",
        detected_language="fr",
        confidence=0.59,
        clarification_questions=["Pregunta anterior"],
    )
    monkeypatch.setattr(service.classifier, "classify", lambda *args, **kwargs: decision)
    result = service.recommend(
        ProceduralRequest(query="enregistrement", profile=PROFILE),
        correlation_id="synthetic-low-confidence",
    )
    assert result.status == "needs_clarification"
    assert result.clarification_questions == [QUESTIONS["fr"]]
    assert rag.calls == []


@pytest.mark.parametrize("rag_type", [ClassicRAG, AdaptiveRAG])
def test_migration_registration_still_retrieves(rag_type):
    rag = rag_type()
    query = "registro migratorio"
    ProceduralService(rag, None).recommend(
        ProceduralRequest(query=query, profile=PROFILE), correlation_id="synthetic-migration"
    )
    assert len(rag.calls) == 1
    assert rag.calls[0][0] == query
    assert rag.calls[0][2].startswith(query + " ")


@pytest.mark.parametrize("rag_type", [ClassicRAG, AdaptiveRAG])
@pytest.mark.parametrize(
    ("query", "expected_status", "expected_calls"),
    [
        ("¿Cómo prorrogo mi visa de estudiante?", "abstained", 1),
        ("Necesito ayuda", "needs_clarification", 0),
    ],
)
def test_other_procedure_types_keep_existing_routing(
    rag_type, query, expected_status, expected_calls
):
    rag = rag_type()
    result = ProceduralService(rag, None).recommend(
        ProceduralRequest(query=query, profile=PROFILE), correlation_id="synthetic-other"
    )
    assert result.status == expected_status
    assert len(rag.calls) == expected_calls


def test_missing_profile_takes_precedence_over_topic_question():
    rag = ClassicRAG()
    result = ProceduralService(rag, None).recommend(
        ProceduralRequest(query="¿Cómo registro mi coche en Rusia?"),
        correlation_id="synthetic-missing-profile",
    )
    assert result.status == "needs_clarification"
    assert set(result.missing_information) == {"country", "visa_type"}
    assert result.clarification_questions != [QUESTIONS["es"]]
    assert rag.calls == []


def test_same_language_migration_evidence_needs_no_localization():
    result = recommend(
        make_service(), "миграционн регистрация иностранных студентов"
    )
    assert result.status == "complete"
    step = result.steps[0]
    assert step.translation_status is None
    assert step.original_title is None
    assert step.original_description is None
    assert step.original_deadline_text is None
    assert step.original_required_documents is None
    assert TRANSLATED_WARNING not in result.warnings
    assert ORIGINAL_WARNING not in result.warnings
