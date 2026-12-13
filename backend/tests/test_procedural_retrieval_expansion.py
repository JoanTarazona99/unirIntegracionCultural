"""Offline tests for procedural retrieval query expansion."""

import pytest

from app.api.models import ProcedureClassification, ProceduralRequest
from app.services import rag_service as rag_service_module
from app.services.procedural_service import (
    ProceduralService,
    _REGISTRATION_RETRIEVAL_TERMS,
    _retrieval_query_and_language,
)
from app.services.rag_service import RAGService
from procedural.generator import ProcedureGenerator
from trust import assess_evidence_sufficiency


TERMS = (
    "\u0440\u0435\u0433\u0438\u0441\u0442\u0440\u0430\u0446\u0438\u044f "
    "\u043c\u0438\u0433\u0440\u0430\u0446\u0438\u043e\u043d\u043d\u044b\u0439 "
    "\u0443\u0447\u0435\u0442 "
    "\u0438\u043d\u043e\u0441\u0442\u0440\u0430\u043d\u043d\u044b\u0439 "
    "\u0441\u0442\u0443\u0434\u0435\u043d\u0442"
)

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


def classification(procedure_type, language):
    return ProcedureClassification(
        procedure_type=procedure_type, detected_language=language, confidence=0.9
    )


@pytest.mark.parametrize(
    ("language", "expected"),
    [("es", "es"), ("en", "en"), ("ru", "ru"), ("fr", "ru"), ("de", "ru")],
)
def test_registration_expansion_is_idempotent(language, expected):
    assert _REGISTRATION_RETRIEVAL_TERMS == TERMS
    decision = classification("registration", language)
    query = "registro migratorio"
    expanded, retrieval_language = _retrieval_query_and_language(query, decision)
    assert expanded == query + " " + TERMS
    assert retrieval_language == expected
    assert _retrieval_query_and_language(expanded, decision) == (expanded, expected)


@pytest.mark.parametrize("procedure_type", ["visa", "other"])
def test_other_types_and_missing_classification_are_unchanged(procedure_type):
    assert _retrieval_query_and_language(
        "registro migratorio", classification(procedure_type, "fr")
    ) == ("registro migratorio", "fr")
    assert _retrieval_query_and_language("query", None) == ("query", None)


class ClassicRAG:
    def __init__(self):
        self.calls = []

    def retrieve_evidence(self, query, *, correlation_id=None, retrieval_query=None):
        self.calls.append((query, None, retrieval_query))
        return {
            "search_mode": "keyword",
            "evidence_assessment": {"sufficient": True},
            "results": [CHUNK],
        }


class AdaptiveRAG(ClassicRAG):
    def retrieve_evidence_adaptive(
        self, query, language, *, correlation_id=None, retrieval_query=None
    ):
        self.calls.append((query, language, retrieval_query))
        return {
            "search_mode": "adaptive_weighted_rrf",
            "evidence_assessment": {"sufficient": True},
            "results": [CHUNK],
        }


@pytest.mark.parametrize("rag_type", [ClassicRAG, AdaptiveRAG])
@pytest.mark.parametrize(
    ("query", "language", "expanded"),
    [
        ("registro migratorio", "es", True),
        ("enregistrement migratoire etudiant etranger", "ru", True),
        ("visa de estudiante", "es", False),
    ],
)
def test_service_passes_expansion_only_to_retrieval(
    rag_type, query, language, expanded, monkeypatch
):
    rag = rag_type()
    service = ProceduralService(rag, None)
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
    generated_queries = []
    generate = service.generator.generate_steps

    def capture_generate(*args, **kwargs):
        generated_queries.append(kwargs["query"])
        return generate(*args, **kwargs)

    monkeypatch.setattr(service.generator, "generate_steps", capture_generate)
    result = service.recommend(
        ProceduralRequest(
            query=query, profile={"country": "synthetic", "visa_type": "student"}
        ),
        correlation_id="synthetic-expansion",
    )
    expected_retrieval_query = query + " " + TERMS if expanded else None
    assert rag.calls == [(
        query, language if rag_type is AdaptiveRAG else None, expected_retrieval_query
    )]
    assert generated_queries == [query]
    assert query + " " + TERMS not in result.model_dump_json()


class KeywordModule:
    _retrieval_config = {
        "top_k": 5,
        "query_relevance_threshold": 0.5,
        "query_entity_coverage_threshold": 1.0,
    }

    def __init__(self):
        self.queries = []
        self.results = [{
            "source": "synthetic",
            "title": "registro регистрация миграционный учет",
            "content": "",
            "relevance": 1.0,
        }]

    def retrieve_evidence(self, query):
        self.queries.append(query)
        assessment = assess_evidence_sufficiency(
            query, self.results, retrieval_top_k=5, retrieval_mode="keyword"
        )
        return {
            "results": self.results,
            "search_mode": "keyword",
            "evidence_assessment": {
                "sufficient": assessment.sufficient,
                "query_relevance": assessment.query_relevance,
                "reasons": assessment.reasons,
            },
        }


class CaptureLogger:
    def __init__(self):
        self.events = []

    def info(self, event, **fields):
        self.events.append((event, fields))

    def error(self, event, **fields):
        self.events.append((event, fields))

    def warning(self, event, **fields):
        self.events.append((event, fields))


def test_keyword_reassesses_original_and_never_logs_expansion(monkeypatch):
    module = KeywordModule()
    logger = CaptureLogger()
    monkeypatch.setattr(rag_service_module, "logger", logger)
    monkeypatch.setattr(rag_service_module, "_raw_query_logging_enabled", lambda: True)
    service = RAGService(module)
    original = "¿Cómo hago el registro migratorio?"
    expanded = original + " " + TERMS

    baseline = service.retrieve_evidence(original)
    no_expansion = service.retrieve_evidence(original, retrieval_query=None)
    assert baseline == no_expansion
    assert "retrieval_query_expanded" not in no_expansion
    result = service.retrieve_evidence(original, retrieval_query=expanded)
    assert module.queries == [original, original, expanded]
    assert result["retrieval_query_expanded"] is True
    assert result["evidence_assessment"]["query_relevance"] == pytest.approx(1 / 3)
    assert result["evidence_assessment"]["sufficient"] is False
    assert result["evidence_assessment"]["reasons"] == ["query_relevance_below_threshold"]
    assert assess_evidence_sufficiency(
        expanded, module.results, retrieval_mode="keyword"
    ).sufficient is True
    assert all(expanded not in repr(event) for event in logger.events)
    assert logger.events[-1][1]["query"] == original


class AdaptiveModule(KeywordModule):
    def __init__(self):
        super().__init__()
        self.assessment_queries = []

    def retrieve_adaptive_channels(
        self, query, language, *, translated_queries=None
    ):
        self.queries.append(query)
        return {
            "channels": {"bm25_original": self.results},
            "dense_available": False,
            "bm25_available": True,
        }

    def fuse_adaptive_channels(self, channels, *, weights, top_k):
        return channels["bm25_original"]

    def evaluate_adaptive_evidence(self, queries, results):
        self.assessment_queries.append(list(queries))
        assessment = assess_evidence_sufficiency(
            queries[0], results, retrieval_mode="adaptive_weighted_rrf"
        )
        return {
            "sufficient": assessment.sufficient,
            "query_relevance": assessment.query_relevance,
            "reasons": assessment.reasons,
            "assessment_query": queries[0],
        }

    def render_adaptive_results(self, results):
        return results


def test_adaptive_assesses_only_original_and_keeps_expansion_out_of_payload(monkeypatch):
    module = AdaptiveModule()
    logger = CaptureLogger()
    monkeypatch.setattr(rag_service_module, "logger", logger)
    service = RAGService(module)
    original = "¿Cómo hago el registro migratorio?"
    expanded = original + " " + TERMS

    baseline = service.retrieve_evidence_adaptive(original, "es")
    without_expansion = service.retrieve_evidence_adaptive(
        original, "es", retrieval_query=None
    )
    baseline["adaptive_retrieval"].pop("latency_ms")
    without_expansion["adaptive_retrieval"].pop("latency_ms")
    assert baseline == without_expansion

    module.queries.clear()
    module.assessment_queries.clear()
    result = service.retrieve_evidence_adaptive(
        original, "es", retrieval_query=expanded
    )
    assert module.queries == [expanded]
    assert module.assessment_queries == [[original]]
    assert result["evidence_assessment"]["query_relevance"] == pytest.approx(1 / 3)
    assert result["evidence_assessment"]["sufficient"] is False
    assert result["retrieval_query_expanded"] is True
    assert expanded not in repr(result)
    assert all(expanded not in repr(event) for event in logger.events)
