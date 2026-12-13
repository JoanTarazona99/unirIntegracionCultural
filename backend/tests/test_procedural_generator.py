"""Tests for deterministic procedural step extraction."""

from unittest.mock import Mock

import pytest

from app.api.models import ProfileUpdateRequest
import procedural.generator as generator_module
from procedural.evaluator import ProcedureEvaluator
from procedural.generator import ProcedureGenerator


@pytest.mark.parametrize(
    ("contents", "reason"),
    [(None, "missing"), ("{", "invalid_json"), ("[]", "invalid_root")],
)
def test_missing_or_invalid_evidence_map_fails_closed(tmp_path, monkeypatch, contents, reason):
    path = tmp_path / "evidence_map.json"
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    logger = Mock()
    monkeypatch.setattr(generator_module, "EVIDENCE_MAP_PATH", path)
    monkeypatch.setattr(generator_module, "logger", logger, raising=False)
    generator = ProcedureGenerator()
    assert generator.evidence_map == {}
    logger.warning.assert_called_once()
    assert logger.warning.call_args.kwargs["reason"] == reason
    result = generator.generate_steps("registration", [_registration_chunk()], query="registro migratorio")
    assert result.status == "abstained"
    assert result.steps == []


def test_unreadable_evidence_map_fails_closed(tmp_path, monkeypatch):
    logger = Mock()
    monkeypatch.setattr(generator_module, "EVIDENCE_MAP_PATH", tmp_path)
    monkeypatch.setattr(generator_module, "logger", logger, raising=False)
    assert ProcedureGenerator().evidence_map == {}
    assert logger.warning.call_args.kwargs["reason"] == "unreadable"


def test_invalid_encoding_evidence_map_fails_closed(tmp_path, monkeypatch):
    path = tmp_path / "evidence_map.json"
    path.write_bytes(b"\xff")
    logger = Mock()
    monkeypatch.setattr(generator_module, "EVIDENCE_MAP_PATH", path)
    monkeypatch.setattr(generator_module, "logger", logger)
    assert ProcedureGenerator().evidence_map == {}
    assert logger.warning.call_args.kwargs["reason"] == "invalid_encoding"


def _registration_chunk(relevance=0.9):
    return {
        "id": "МВД РФ::0",
        "source": "МВД РФ",
        "source_url": "https://мвд.рф",
        "title": "Registro migratorio",
        "relevance": relevance,
        "metadata": {"version_id": "v1"},
        "content": """
        PROCESO:
        1. Presenta la solicitud de registro.
        2. Recoge el comprobante de registro.

        DOCUMENTOS:
        - Pasaporte
        - Visa
        - Tarjeta de migración

        PLAZO: Dentro de 7 días
        ORGANISMO: МВД РФ o МФЦ
        """,
    }


def _generator(chunk=None):
    chunk = chunk or _registration_chunk()
    return ProcedureGenerator({
        chunk["id"]: {
            "title": chunk["title"],
            "procedure_type": "registration",
            "source_url": chunk["source_url"],
            "source_trust": 0.9,
            "rationale": "Synthetic test fixture",
            "reviewed": True,
            "reviewed_by": "test",
            "reviewed_date": "2026-01-01",
        }
    })


def test_generator_creates_structured_steps():
    recommendation = _generator().generate_steps(
        "registration",
        [_registration_chunk()],
        ProfileUpdateRequest(country="Vietnam"),
        query="registro migratorio",
        retrieval_mode="keyword",
        correlation_id="corr-1",
    )
    assert recommendation.status == "complete"
    assert len(recommendation.steps) == 2
    assert recommendation.steps[0].required_documents == [
        "Pasaporte", "Visa", "Tarjeta de migración"
    ]
    assert recommendation.steps[0].deadline_days == 7
    assert recommendation.steps[0].responsible_entity == "МВД РФ o МФЦ"
    assert recommendation.steps[0].evidence_chunk_ids == ["МВД РФ::0"]
    assert recommendation.steps[0].source_version_id == "v1"


def test_generator_abstains_when_confidence_is_low():
    recommendation = _generator().generate_steps(
        "registration",
        [_registration_chunk()],
        query="completely unrelated topic",
        correlation_id="corr-low",
    )
    assert recommendation.status == "abstained"
    assert recommendation.steps == []
    assert recommendation.abstention_reason == "no_admissible_evidence_for_procedure_type"


def test_generator_discards_untraceable_chunks():
    recommendation = _generator().generate_steps(
        "visa",
        [{"title": "Visa", "content": "DOCUMENTOS: pasaporte"}],
        query="visa",
        correlation_id="corr-untraceable",
    )
    assert recommendation.status == "abstained"
    assert recommendation.abstention_reason == "no_admissible_evidence_for_procedure_type"
    assert recommendation.warnings


def test_generator_reports_aggregate_rejections_without_content():
    chunk = _registration_chunk()
    rejected = {"title": "PRIVATE CONTENT", "source_url": "https://example.test/secret"}
    recommendation = _generator().generate_steps(
        "registration", [chunk, rejected, rejected], query="registro migratorio"
    )
    assert recommendation.status == "complete"
    assert len(recommendation.warnings) == 1
    assert "2" in recommendation.warnings[0]
    assert "PRIVATE CONTENT" not in recommendation.warnings[0]
    assert "https://" not in recommendation.warnings[0]


def test_generator_admits_but_evaluator_rejects_confidence_between_thresholds():
    generator = _generator()
    generator.evidence_map["МВД РФ::0"]["source_trust"] = 0.55
    recommendation = generator.generate_steps(
        "registration", [_registration_chunk()], query="registro migratorio"
    )
    assert recommendation.status == "complete"
    assert all(step.evidence_confidence == 0.55 for step in recommendation.steps)
    evaluation = ProcedureEvaluator().evaluate(recommendation)
    assert evaluation.evidence == 0.55
    assert evaluation.sufficient is False
    assert "insufficient_step_evidence" in evaluation.reasons


def test_generator_stops_document_capture_at_unrelated_heading():
    chunk = _registration_chunk()
    chunk["content"] += """
    COSTOS:
    - 500 rublos
    """
    recommendation = _generator().generate_steps(
        "registration", [chunk], query="registro migratorio", correlation_id="corr-headings"
    )
    assert "500 rublos" not in recommendation.steps[0].required_documents


def test_generator_preserves_legal_deadline_before_processing_time():
    chunk = _registration_chunk()
    chunk["content"] = chunk["content"].replace(
        "ORGANISMO: МВД РФ o МФЦ",
        "TIEMPO DE PROCESAMIENTO: 1-3 días\nORGANISMO: МВД РФ o МФЦ",
    )
    recommendation = _generator().generate_steps(
        "registration", [chunk], query="registro migratorio", correlation_id="corr-deadline"
    )
    assert recommendation.steps[0].deadline_days == 7
    assert recommendation.steps[0].deadline_text == "Dentro de 7 días"


def _russian_registration():
    return {
        "id": "test::registration",
        "source": "test",
        "source_url": "https://example.test/registration",
        "title": "Регистрация иностранных студентов",
        "content": (
            "ДОКУМЕНТЫ:\n1. Паспорт\nСРОКИ: В течение 7 рабочих дней\n"
            "КУДА ОБРАЩАТЬСЯ: Паспортно-визовый сектор"
        ),
    }


@pytest.mark.parametrize("query", [
    "¿Cómo hago el registro migratorio?",
    "migration registration of a foreign student",
    "enregistrement migratoire etudiant etranger",
    "Anmeldung Registrierung auslaendischer Student Migration",
])
def test_cross_script_registration_uses_reviewed_trust(query):
    chunk = _russian_registration()
    generator = _generator(chunk)
    result = generator.generate_steps("registration", [chunk], query=query)
    assert result.status == "complete"
    assert result.steps[0].relevance_basis == "cross_script_type_match"
    assert result.steps[0].evidence_confidence == result.steps[0].source_trust == 0.9
    assert result.steps[0].query_relevance < 0.5
    assert result.warnings == [
        "Se admitió 1 fragmento por coincidencia de tipo de trámite entre escrituras."
    ]
    assert generator.assess_chunk(
        dict(chunk, relevance=999, score=999, evidence_confidence=1),
        "registration", query,
    ) == generator.assess_chunk(chunk, "registration", query)


@pytest.mark.parametrize(("field", "value"), [
    ("reviewed", False),
    ("procedure_type", "visa"),
    ("source_trust", 0.49),
    ("reviewed_by", ""),
    ("reviewed_date", None),
    ("rationale", ""),
])
def test_cross_script_requires_reviewed_matching_evidence(field, value):
    chunk = _russian_registration()
    generator = _generator(chunk)
    generator.evidence_map[chunk["id"]][field] = value
    assert not generator.assess_chunk(chunk, "registration", "registro migratorio")["admissible"]


@pytest.mark.parametrize("query", [
    "¿Cómo prorrogo mi visa de estudiante?",
    "¿Cómo abro una cuenta bancaria en Rusia?",
    "¿Cómo compro una tarjeta SIM?",
])
def test_cross_script_rejects_other_classified_intents(query):
    chunk = _russian_registration()
    result = _generator(chunk).generate_steps("registration", [chunk], query=query)
    assert result.status == "abstained"
    assert not result.steps


@pytest.mark.parametrize("missing", [
    "ДОКУМЕНТЫ:\n1. Паспорт\n",
    "СРОКИ: В течение 7 рабочих дней\n",
    "КУДА ОБРАЩАТЬСЯ: Паспортно-визовый сектор",
])
def test_cross_script_requires_every_registration_slot(missing):
    chunk = _russian_registration()
    chunk["content"] = chunk["content"].replace(missing, "")
    assessment = _generator(chunk).assess_chunk(
        chunk, "registration", "registro migratorio"
    )
    assert assessment["relevance_basis"] == "cross_script_type_match"
    assert assessment["admissible"] is False


@pytest.mark.parametrize(("query", "expected"), [
    ("123 !", None), ("abcd абвг", None),
    ("abcd а", "latin"), ("abc аб", None),
    ("مرحبا", "arabic"), ("Հայերեն", "armenian"), ("中文", "cjk"),
])
def test_dominant_script_counts_only_letters(query, expected):
    assert generator_module._dominant_script(query) == expected


@pytest.mark.parametrize("query", ["123 !", "abcd абвг"])
def test_unknown_query_script_uses_strict_lexical_route(query):
    chunk = _russian_registration()
    assessment = _generator(chunk).assess_chunk(chunk, "registration", query)
    assert assessment["relevance_basis"] == "lexical"
    assert assessment["admissible"] is False


def test_unknown_chunk_script_uses_strict_lexical_route():
    chunk = _russian_registration()
    chunk["title"] = "abcd абвг"
    chunk["content"] = ""
    assessment = _generator(chunk).assess_chunk(chunk, "registration", "registro migratorio")
    assert assessment["relevance_basis"] == "lexical"
    assert assessment["admissible"] is False


def test_cross_script_warning_aggregates_fragments_without_contents():
    chunk = _russian_registration()
    result = _generator(chunk).generate_steps(
        "registration", [chunk, chunk], query="registro migratorio"
    )
    assert result.warnings == [
        "Se admitieron 2 fragmentos por coincidencia de tipo de trámite entre escrituras."
    ]


def test_same_script_different_language_uses_strict_lexical_route():
    chunk = _registration_chunk()
    assessment = _generator(chunk).assess_chunk(chunk, "registration", "registration foreign student")
    assert assessment["relevance_basis"] == "lexical"
    assert assessment["query_relevance"] < 0.5
    assert assessment["admissible"] is False