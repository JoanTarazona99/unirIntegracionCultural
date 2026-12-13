"""Offline tests for retaining original procedural evidence."""

import hashlib
import json
from pathlib import Path

import pytest

from app.api.models import ProceduralRecommendation, ProceduralRequest
from app.services.procedural_service import ProceduralService
from procedural.generator import ProcedureGenerator


CHUNK = {
    "id": "synthetic::registration",
    "source": "synthetic",
    "source_url": "https://example.test/registration",
    "title": "Регистрация иностранных студентов",
    "content": (
        "ДОКУМЕНТЫ:\n- Паспорт\n"
        "СРОКИ: В течение 7 рабочих дней\n"
        "КУДА ОБРАЩАТЬСЯ: Паспортный отдел"
    ),
}
TRANSLATED_WARNING = (
    "Texto traducido automáticamente del ruso; el original en ruso es la referencia."
)
ORIGINAL_WARNING = (
    "No fue posible traducir de forma segura; se muestra el texto original en ruso."
)


class FakeRAG:
    def retrieve_evidence(self, query, *, correlation_id=None, retrieval_query=None):
        self.last_retrieval_query = retrieval_query
        return {
            "search_mode": "keyword",
            "evidence_assessment": {"sufficient": True},
            "results": [CHUNK],
        }


class FakeTranslator:
    def __init__(self, *, drop_number=False):
        self.drop_number = drop_number

    def translate_text(self, text, target_language="es", source_language="ru"):
        if self.drop_number and "7" in text:
            return "translated without the number"
        return f"[{target_language}] {text}"


def make_service(translator=None):
    service = ProceduralService(FakeRAG(), None, translator=translator)
    service.generator = ProcedureGenerator({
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
    return service


def recommend(service, query):
    return service.recommend(
        ProceduralRequest(
            query=query,
            profile={"country": "synthetic", "visa_type": "student"},
        ),
        correlation_id="synthetic-localization",
    )


def test_translation_retains_originals_and_provenance():
    result = recommend(make_service(FakeTranslator()), "registro migratorio")
    assert result.status == "complete"
    step = result.steps[0]
    assert step.translation_status == "machine_translated"
    assert step.original_title == CHUNK["title"]
    assert step.original_description == CHUNK["title"]
    assert step.original_deadline_text == "В течение 7 рабочих дней"
    assert step.original_required_documents == ["Паспорт"]
    assert step.title == f"[es] {step.original_title}"
    assert step.description == f"[es] {step.original_description}"
    assert step.deadline_text == f"[es] {step.original_deadline_text}"
    assert step.required_documents == ["[es] Паспорт"]
    assert step.responsible_entity == "Паспортный отдел"
    assert step.source_title == CHUNK["title"]
    assert step.source_url == CHUNK["source_url"]
    assert result.warnings.count(TRANSLATED_WARNING) == 1
    assert ORIGINAL_WARNING not in result.warnings


@pytest.mark.parametrize("translator", [None, FakeTranslator(drop_number=True)])
def test_unavailable_or_unsafe_translation_shows_only_original(translator):
    result = recommend(make_service(translator), "registro migratorio")
    assert result.status == "complete"
    step = result.steps[0]
    assert step.translation_status == "original_only"
    assert step.title == step.original_title == CHUNK["title"]
    assert step.description == step.original_description == CHUNK["title"]
    assert step.deadline_text == step.original_deadline_text == "В течение 7 рабочих дней"
    assert step.required_documents == step.original_required_documents == ["Паспорт"]
    assert "translated without the number" not in result.model_dump_json()
    assert result.warnings.count(ORIGINAL_WARNING) == 1
    assert TRANSLATED_WARNING not in result.warnings


def test_same_language_has_no_original_fields_or_localization_warning():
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


def test_translation_warning_is_emitted_once_for_multiple_steps():
    service = make_service(FakeTranslator())
    result = service.generator.generate_steps(
        "registration", [CHUNK, CHUNK], query="registro migratorio"
    )
    service._localize_recommendation(result, "es")
    assert len(result.steps) == 2
    assert all(step.translation_status == "machine_translated" for step in result.steps)
    assert result.warnings.count(TRANSLATED_WARNING) == 1


def test_translator_exception_keeps_original():
    class BrokenTranslator:
        def translate_text(self, *args, **kwargs):
            raise RuntimeError("unavailable")

    result = recommend(make_service(BrokenTranslator()), "registro migratorio")
    assert result.status == "complete"
    assert result.steps[0].translation_status == "original_only"
    assert result.steps[0].title == result.steps[0].original_title == CHUNK["title"]
    assert ORIGINAL_WARNING in result.warnings


def test_canonical_example_hashes_and_legacy_serialization():
    directory = Path(__file__).resolve().parents[2] / "data" / "procedural" / "examples"
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    for entry in manifest["examples"]:
        payload = json.loads((directory / entry["path"]).read_text(encoding="utf-8"))
        recommendation = ProceduralRecommendation(**payload["recommendation"])
        excluded_fields = {"source_trust", "query_relevance", "relevance_basis"}
        payload["recommendation"] = recommendation.model_dump(
            mode="json", exclude={"steps": {"__all__": excluded_fields}}
        )
        canonical = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        assert hashlib.sha256(canonical).hexdigest() == entry["sha256"]
