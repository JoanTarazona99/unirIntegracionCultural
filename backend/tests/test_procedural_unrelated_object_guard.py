"""Offline tests for curated unrelated procedure objects."""

import pytest

from app.api.models import ProcedureClassification, ProceduralRequest
from app.services.procedural_service import ProceduralService
from procedural.generator import has_unrelated_procedure_object
from tests.test_procedural_registration_clarification import (
    AdaptiveRAG,
    ClassicRAG,
    PROFILE,
    QUESTIONS,
    SOURCE_TEXT,
)
from tests.test_procedural_topic_guard import CHUNK, generator


ADVERSARIAL = [
    "registro migratorio de mi coche",
    "registro migratorio de mi empresa",
    "migration registration of my company",
    "enregistrement migratoire de ma voiture",
    "Migrationsregistrierung meines Autos",
    "миграционный учет моей машины",
    "registro migratorio de mi perro",
    "registro migratorio y matrimonio",
    "registro migratorio coche",
    "¿Cómo hago el registro migratorio de mi empresa?",
    "migration registration of a car",
]
POSITIVE = [
    "¿Cómo puedo hacer el registro migratorio?",
    "Necesito hacer el registro migratorio",
    "¿Cuántos días tengo para el registro migratorio al llegar?",
    "¿Dónde hago el registro migratorio en la universidad?",
    "¿Qué documentos necesito para el registro migratorio?",
    "registro migratorio documentos",
    "registro migratorio plazo",
    "¿Cómo hago el registro migratorio de un estudiante extranjero en el albergue?",
    "Me acabo de mudar a Krasnodar y necesito el registro migratorio",
    "registro migratorio",
    "migration registration",
    "enregistrement migratoire",
    "Migrationsregistrierung",
    "миграционный учёт",
]


@pytest.mark.parametrize("rag_type", [ClassicRAG, AdaptiveRAG])
@pytest.mark.parametrize("query", ADVERSARIAL)
def test_unrelated_objects_abstain_without_retrieval(query, rag_type):
    rag = rag_type()
    result = ProceduralService(rag, None).recommend(
        ProceduralRequest(query=query, profile=PROFILE), correlation_id="synthetic-object"
    )
    assert result.status == "abstained"
    assert result.abstention_reason == "unsupported_procedure_object"
    assert result.steps == []
    assert result.clarification_questions == []
    assert rag.calls == []
    assert SOURCE_TEXT not in result.model_dump_json()


@pytest.mark.parametrize("query", POSITIVE)
def test_supported_queries_do_not_match_curated_exclusions(query):
    assert not has_unrelated_procedure_object(query)


@pytest.mark.parametrize(
    "word",
    (
        "coche coches auto autos automóvil vehículo carro moto empresa negocio sociedad "
        "marca matrimonio boda nacimiento perro gato mascota car cars vehicle company "
        "business trademark marriage wedding birth dog cat pet voiture véhicule entreprise "
        "société marque mariage naissance chien chat fahrzeug firma unternehmen marke ehe "
        "hochzeit geburt hund katze машины автомобилей компании фирмы предприятия брака "
        "свадьбы рождения собак кошки"
    ).split(),
)
def test_curated_objects_match_normalized_tokens_and_russian_roots(word):
    assert has_unrelated_procedure_object(f"({word.upper()})")


@pytest.mark.parametrize("query", ["cargo", "education", "carpeta", "mascotas", "not_chatty"])
def test_latin_terms_match_whole_alphanumeric_tokens_only(query):
    assert not has_unrelated_procedure_object(query)


def test_cross_script_generator_independently_rejects_unrelated_object():
    instance = generator()
    assert instance.assess_chunk(CHUNK, "registration", "registro migratorio")["admissible"]
    result = instance.assess_chunk(CHUNK, "registration", "registro migratorio coche")
    assert result["relevance_basis"] == "cross_script_type_match"
    assert not result["admissible"]


@pytest.mark.parametrize("rag_type", [ClassicRAG, AdaptiveRAG])
def test_non_migration_car_still_gets_topic_clarification(rag_type):
    rag = rag_type()
    result = ProceduralService(rag, None).recommend(
        ProceduralRequest(query="¿Cómo registro mi coche?", profile=PROFILE),
        correlation_id="synthetic-clarification",
    )
    assert result.status == "needs_clarification"
    assert result.clarification_questions == [QUESTIONS["es"]]
    assert rag.calls == []


@pytest.mark.parametrize("rag_type", [ClassicRAG, AdaptiveRAG])
@pytest.mark.parametrize("procedure_type", ["visa", "other"])
def test_other_types_keep_previous_routing(rag_type, procedure_type, monkeypatch):
    rag = rag_type()
    service = ProceduralService(rag, None)
    decision = ProcedureClassification(
        procedure_type=procedure_type, detected_language="es", confidence=0.9
    )
    monkeypatch.setattr(service.classifier, "classify", lambda *args, **kwargs: decision)
    request = ProceduralRequest(query="migracion coche", profile=PROFILE)
    with monkeypatch.context() as patch:
        patch.setattr("app.services.procedural_service.has_unrelated_procedure_object", lambda _: False)
        before = service.recommend(request, correlation_id="synthetic-other")
    calls_before = len(rag.calls)
    rag.calls.clear()
    after = service.recommend(request, correlation_id="synthetic-other")
    assert after.model_dump() == before.model_dump()
    assert len(rag.calls) == calls_before == 1


def test_missing_profile_takes_precedence_over_unrelated_object():
    rag = ClassicRAG()
    result = ProceduralService(rag, None).recommend(
        ProceduralRequest(query="registro migratorio coche"), correlation_id="synthetic-profile"
    )
    assert result.status == "needs_clarification"
    assert set(result.missing_information) == {"country", "visa_type"}
    assert rag.calls == []
