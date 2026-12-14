"""Tests for the cross-script registration sufficiency exception."""

import pytest

from app.api.models import ProceduralRecommendation, ProceduralRequest, ProcedureStep
from app.services.procedural_service import ProceduralService


class ClassicRAG:
    def retrieve_evidence(self, query, *, correlation_id=None, retrieval_query=None):
        return {
            "search_mode": "keyword",
            "evidence_assessment": {
                "sufficient": False,
                "reasons": ["query_relevance_below_threshold"],
            },
            "results": [],
        }


class AdaptiveRAG(ClassicRAG):
    def retrieve_evidence_adaptive(
        self, query, language, *, correlation_id=None, retrieval_query=None
    ):
        return self.retrieve_evidence(
            query, correlation_id=correlation_id, retrieval_query=retrieval_query
        )


def step(basis, confidence=0.7):
    return ProcedureStep(
        step_number=1,
        title="Synthetic action",
        description="Synthetic action",
        required_documents=["Synthetic document"],
        deadline_text="7 days",
        responsible_entity="Synthetic office",
        source_url="https://example.test/source",
        source_title="Synthetic source",
        evidence_confidence=confidence,
        evidence_chunk_ids=["synthetic::0"],
        relevance_basis=basis,
    )


@pytest.mark.parametrize("rag_type", [ClassicRAG, AdaptiveRAG])
@pytest.mark.parametrize(
    ("query", "bases", "expected_status", "expected_reason"),
    [
        ("registro migratorio", ["cross_script_type_match"], "complete", None),
        ("registro migratorio", ["lexical"], "abstained", "query_relevance_below_threshold"),
        (
            "registro migratorio",
            ["cross_script_type_match", "lexical"],
            "abstained",
            "query_relevance_below_threshold",
        ),
        ("registro migratorio", [], "abstained", "no_admissible_evidence_for_procedure_type"),
        ("visa de estudiante", ["cross_script_type_match"], "abstained", "query_relevance_below_threshold"),
    ],
)
def test_sufficiency_exception_only_applies_to_cross_script_registration(
    rag_type, query, bases, expected_status, expected_reason, monkeypatch
):
    service = ProceduralService(rag_type(), None)

    def generate(procedure_type, *args, **kwargs):
        steps = [step(basis) for basis in bases]
        return ProceduralRecommendation(
            status="complete" if steps else "abstained",
            procedure_type=procedure_type,
            classification_confidence=1.0,
            steps=steps,
            evidence_sufficient=bool(steps),
            abstention_reason=None if steps else "no_admissible_evidence_for_procedure_type",
            retrieval_mode="synthetic",
            correlation_id="synthetic-cross-script",
        )

    monkeypatch.setattr(service.generator, "generate_steps", generate)
    result = service.recommend(
        ProceduralRequest(
            query=query, profile={"country": "synthetic", "visa_type": "student"}
        ),
        correlation_id="synthetic-cross-script",
    )
    assert result.status == expected_status
    assert result.abstention_reason == expected_reason


@pytest.mark.parametrize("rag_type", [ClassicRAG, AdaptiveRAG])
def test_evaluator_still_rejects_low_confidence(rag_type, monkeypatch):
    service = ProceduralService(rag_type(), None)
    recommendation = ProceduralRecommendation(
        status="complete",
        procedure_type="registration",
        classification_confidence=1.0,
        steps=[step("cross_script_type_match", confidence=0.5)],
        evidence_sufficient=True,
        retrieval_mode="synthetic",
        correlation_id="synthetic-low-evidence",
    )
    monkeypatch.setattr(service.generator, "generate_steps", lambda *args, **kwargs: recommendation)
    result = service.recommend(
        ProceduralRequest(
            query="registro migratorio",
            profile={"country": "synthetic", "visa_type": "student"},
        ),
        correlation_id="synthetic-low-evidence",
    )
    assert result.status == "abstained"
    assert result.abstention_reason == "insufficient_step_evidence"
