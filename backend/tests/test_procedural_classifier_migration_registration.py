"""Tests for multilingual migration-registration phrases."""

import pytest

from procedural.classifier import ProcedureClassifier
from tests.test_procedural_topic_guard import FAIL_CLOSED_QUERIES, NEGATIVE_QUERIES


FIXED_QUERIES = [
    "¿Cómo hago el registro migratorio?",
    "registro migratorio estudiante extranjero",
    "enregistrement migratoire etudiant etranger",
    "migration registration of a foreign student",
    "Migrationsregistrierung auslaendischer Student",
    "enregistrement migratoire",
    "registro migratorio",
    "миграционный учет иностранных студентов",
    "¿Cómo puedo hacer el registro migratorio?",
    "Necesito hacer el registro migratorio",
    "¿Cuántos días tengo para el registro migratorio al llegar?",
    "¿Dónde hago el registro migratorio en la universidad?",
    "¿Qué documentos necesito para el registro migratorio?",
    "registro migratorio documentos",
    "registro migratorio plazo",
    "¿Cómo hago el registro migratorio de un estudiante extranjero en el albergue?",
    "Me acabo de mudar a Krasnodar y necesito el registro migratorio",
    "registro migratorio coche",
    "¿Cómo hago el registro migratorio de mi empresa?",
    "migration registration of a car",
    "миграционный учет",
    "постановка на миграционный учет",
    "регистрация иностранных студентов",
    "как поставить на миграционный учет студента",
    "Migrationsregistrierung auslaendischer Student",
    "Anmeldung Registrierung auslaendischer Student Migration",
    "migration registration",
    "enregistrement migratoire",
    *NEGATIVE_QUERIES,
    *FAIL_CLOSED_QUERIES[3:],
    "tarjeta migratoria",
    "миграционная карта",
    "migration card",
    "enregistrement de la carte migratoire",
    "prórroga de visa",
    "visa extension",
    "¿Cómo registro mi coche?",
]


@pytest.mark.parametrize(
    "query",
    [
        "миграционный учет",
        "миграционный учёт",
        "enregistrement migratoire",
        "registre migratoire",
        "Migrationsregistrierung",
    ],
)
def test_migration_registration_phrases_classify_as_registration(query):
    decision = ProcedureClassifier().classify(
        query, {"country": "synthetic", "visa_type": "student"}
    )
    assert decision.procedure_type == "registration"
    assert decision.confidence >= 0.6


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("миграционная карта", "migration"),
        ("migration card", "migration"),
        ("visa extension", "visa"),
        ("постановка на учет", "other"),
        ("¿Cómo registro mi coche?", "registration"),
    ],
)
def test_unrelated_classifications_are_unchanged(query, expected):
    assert ProcedureClassifier().classify(query).procedure_type == expected


@pytest.mark.parametrize("query", FIXED_QUERIES)
def test_fixed_queries_only_change_for_new_phrases(query, monkeypatch):
    classifier = ProcedureClassifier()
    profile = {"country": "synthetic", "visa_type": "student", "russian_level": "A1"}
    new_phrases = classifier._PHRASES
    old_phrases = {
        **new_phrases,
        "registration": (
            "registro migratorio", "migration registration", "миграционн регистрац",
            "registro en el lugar", "place of stay registration",
        ),
    }
    before = None
    with monkeypatch.context() as patch:
        patch.setattr(ProcedureClassifier, "_PHRASES", old_phrases)
        decision = classifier.classify(query, profile)
        before = (decision.procedure_type, decision.confidence, decision.detected_language)

    decision = classifier.classify(query, profile)
    after = (decision.procedure_type, decision.confidence, decision.detected_language)
    added = (
        "миграционный учет", "enregistrement migratoire", "registre migratoire",
        "migrationsregistrierung",
    )
    if not any(classifier._normalize(phrase) in classifier._normalize(query) for phrase in added):
        assert after == before
