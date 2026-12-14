"""Application service for personalized, evidence-checked procedures."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Dict, Iterable, Optional

from pydantic import ValidationError as PydanticValidationError

from app.api.models import (
    ProcedureClassification,
    ProceduralFeedback,
    ProceduralFeedbackGroupSummary,
    ProceduralFeedbackStored,
    ProceduralFeedbackSummary,
    ProceduralMetricStats,
    ProceduralRecommendation,
    ProceduralRequest,
)
from app.config.logging_config import get_logger
from app.domain.exceptions import AppError
from atomic_json import atomic_write_json
from procedural import ProcedureClassifier, ProcedureEvaluator, ProcedureGenerator
from procedural.applicable_notes import localize_note
from procedural.generator import has_unrelated_procedure_object, is_migration_registration_query
from procedural.language import ProcedureLanguageRouter

logger = get_logger(__name__)

_DEFAULT_FEEDBACK_DIR = (
    Path(__file__).resolve().parents[3] / "data" / "procedural" / "feedback"
)
_FEEDBACK_WRITE_LOCK = threading.Lock()

_REGISTRATION_RETRIEVAL_TERMS = (
    "регистрация миграционный учет иностранный студент"
)
_REGISTRATION_CLARIFICATION_QUESTIONS = {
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


def _retrieval_query_and_language(
    query: str, classification: Optional[ProcedureClassification]
) -> tuple[str, Optional[str]]:
    if classification is None:
        return query, None
    language = classification.detected_language
    if (
        classification.procedure_type != "registration"
        or not is_migration_registration_query(query)
    ):
        return query, language
    if query != _REGISTRATION_RETRIEVAL_TERMS and not query.endswith(
        " " + _REGISTRATION_RETRIEVAL_TERMS
    ):
        query = f"{query} {_REGISTRATION_RETRIEVAL_TERMS}"
    return query, language if language in {"es", "en", "ru"} else "ru"


class DuplicateFeedbackError(AppError):
    """Raised when feedback for a correlation_id has already been recorded."""

    def __init__(self, correlation_id: str):
        super().__init__(
            message="Feedback already exists for this correlation_id",
            error_code="DUPLICATE_FEEDBACK",
            context={"correlation_id": correlation_id},
        )


class ProceduralService:
    """Orchestrate profile resolution, retrieval, generation, and fail-closed checks."""

    def __init__(
        self,
        rag_service,
        profile_service,
        translator=None,
        feedback_dir: Optional[Path] = None,
    ):
        self.rag_service = rag_service
        self.profile_service = profile_service
        self.translator = translator
        self.feedback_dir = Path(feedback_dir) if feedback_dir else _DEFAULT_FEEDBACK_DIR
        self.classifier = ProcedureClassifier()
        self.generator = ProcedureGenerator()
        self.evaluator = ProcedureEvaluator()
        self.language_router = ProcedureLanguageRouter()

    @staticmethod
    def _stored_profile(payload: Dict) -> Dict:
        if not payload or not payload.get("exists"):
            return {}
        profile = payload.get("profile") or {}
        if isinstance(profile.get("profile"), dict):
            return dict(profile["profile"])
        return dict(profile) if isinstance(profile, dict) else {}

    def _resolve_profile(self, request: ProceduralRequest) -> Dict:
        profile: Dict = {}
        if request.user_id:
            profile = self._stored_profile(
                self.profile_service.get_profile(request.user_id)
            )
        if request.profile is not None:
            profile.update(request.profile.model_dump(exclude_none=True))
        profile.update({key: value for key, value in request.context.items() if value})
        return profile

    @staticmethod
    def _clarification_response(
        classification,
        profile: Dict,
        retrieval_mode: str,
        correlation_id: str,
        *,
        response_language: str,
        evidence_language: str,
        clarification_questions: Optional[Iterable[str]] = None,
    ) -> ProceduralRecommendation:
        return ProceduralRecommendation(
            status="needs_clarification",
            procedure_type=classification.procedure_type,
            language=response_language,
            detected_language=classification.detected_language,
            evidence_language=evidence_language,
            classification_confidence=classification.confidence,
            user_profile_context=profile,
            steps=[],
            warnings=[],
            missing_information=list(classification.missing_profile_fields),
            clarification_questions=list(
                clarification_questions or classification.clarification_questions
            ),
            evidence_sufficient=False,
            abstention_reason=None,
            retrieval_mode=retrieval_mode,
            correlation_id=correlation_id,
        )

    @staticmethod
    def _abstention_response(
        classification,
        profile: Dict,
        retrieval_mode: str,
        correlation_id: str,
        *,
        response_language: str,
        evidence_language: str,
        reasons: Iterable[str],
        translation_applied: bool = False,
        warnings: Optional[Iterable[str]] = None,
    ) -> ProceduralRecommendation:
        reason_list = list(reasons)
        return ProceduralRecommendation(
            status="abstained",
            procedure_type=classification.procedure_type,
            language=response_language,
            detected_language=classification.detected_language,
            evidence_language=evidence_language,
            translation_applied=translation_applied,
            classification_confidence=classification.confidence,
            user_profile_context=profile,
            steps=[],
            warnings=list(warnings or []),
            missing_information=reason_list,
            clarification_questions=[],
            evidence_sufficient=False,
            abstention_reason=";".join(reason_list),
            retrieval_mode=retrieval_mode,
            correlation_id=correlation_id,
        )

    def _translate_strings(
        self,
        values: Iterable[str],
        *,
        source_language: str,
        target_language: str,
    ) -> Optional[list[str]]:
        translated_values = []
        for value in values:
            translated, _ = self.language_router.translate_checked(
                value,
                source_language=source_language,
                target_language=target_language,
                translator=self.translator,
            )
            if translated is None:
                return None
            if not self.validate_translation_integrity(value, translated):
                logger.warning(
                    "procedural_translation_integrity_failed",
                    original_critical=sorted(self.language_router.critical_tokens(value)),
                    translated_critical=sorted(self.language_router.critical_tokens(translated)),
                )
                return None
            translated_values.append(translated)
        return translated_values

    @classmethod
    def validate_translation_integrity(
        cls,
        original_response: str,
        translated_response: str,
    ) -> bool:
        """Require exact preservation of numbers, URLs, emails, and institutions."""
        router = ProcedureLanguageRouter()
        return router.critical_tokens(original_response) == router.critical_tokens(
            translated_response
        )

    def _localize_recommendation(
        self,
        recommendation: ProceduralRecommendation,
        target_language: str,
    ) -> None:
        translated_russian = False
        untranslated_russian = False
        translated_other = False
        untranslated_other = False
        for step in recommendation.steps:
            for note in step.applicable_notes or []:
                localize_note(note, target_language)
            fields = [step.title, step.description]
            has_deadline = bool(step.deadline_text)
            if has_deadline:
                fields.append(step.deadline_text)
            fields.extend(step.required_documents)
            source_languages = [self.language_router.detect(field) for field in fields]
            foreign_languages = set(source_languages) - {target_language}
            if not foreign_languages:
                continue

            step.original_title = step.title
            step.original_description = step.description
            step.original_deadline_text = step.deadline_text
            step.original_required_documents = list(step.required_documents)
            translated_fields = []
            applied_to_step = False
            for field, source_language in zip(fields, source_languages):
                try:
                    translated, applied = self.language_router.translate_checked(
                        field,
                        source_language=source_language,
                        target_language=target_language,
                        translator=self.translator,
                    )
                except Exception as error:
                    logger.warning(
                        "procedural_translation_failed", error_type=type(error).__name__
                    )
                    translated = None
                    applied = False
                if translated is None or not self.validate_translation_integrity(field, translated):
                    if translated is not None:
                        logger.warning("procedural_translation_integrity_failed")
                    break
                translated_fields.append(translated)
                applied_to_step = applied_to_step or applied
            else:
                step.title = translated_fields[0]
                step.description = translated_fields[1]
                documents_start = 2
                if has_deadline:
                    step.deadline_text = translated_fields[2]
                    documents_start = 3
                step.required_documents = translated_fields[documents_start:]
                step.translation_status = "machine_translated"
                recommendation.translation_applied |= applied_to_step
                translated_russian |= "ru" in foreign_languages
                translated_other |= bool(foreign_languages - {"ru"})
                continue
            step.translation_status = "original_only"
            untranslated_russian |= "ru" in foreign_languages
            untranslated_other |= bool(foreign_languages - {"ru"})

        if translated_russian:
            warning = "Texto traducido automáticamente del ruso; el original en ruso es la referencia."
            if warning not in recommendation.warnings:
                recommendation.warnings.append(warning)
        if untranslated_russian:
            warning = "No fue posible traducir de forma segura; se muestra el texto original en ruso."
            if warning not in recommendation.warnings:
                recommendation.warnings.append(warning)
        if translated_other:
            warning = "Texto traducido automáticamente; el original es la referencia."
            if warning not in recommendation.warnings:
                recommendation.warnings.append(warning)
        if untranslated_other:
            warning = "No fue posible traducir de forma segura; se muestra el texto original."
            if warning not in recommendation.warnings:
                recommendation.warnings.append(warning)

    def recommend(
        self,
        request: ProceduralRequest,
        *,
        correlation_id: str,
    ) -> ProceduralRecommendation:
        profile = self._resolve_profile(request)
        initial_classification = self.classifier.classify(request.query, profile)
        detected_language = initial_classification.detected_language
        response_language = request.language or detected_language
        triage = self.rag_service.triage_service.classify_procedure_type(
            request.query,
            detected_language,
        ) if hasattr(self.rag_service, "triage_service") else None
        evidence_language = (
            triage["primary_target"]
            if triage is not None
            else self.language_router.evidence_language(detected_language)
        )

        if (
            not initial_classification.missing_profile_fields
            and initial_classification.procedure_type == "registration"
            and not is_migration_registration_query(request.query)
        ):
            clarification_language = (
                response_language
                if response_language in _REGISTRATION_CLARIFICATION_QUESTIONS
                else "es"
            )
            return self._clarification_response(
                initial_classification,
                profile,
                "not_run",
                correlation_id,
                response_language=clarification_language,
                evidence_language=evidence_language,
                clarification_questions=[
                    _REGISTRATION_CLARIFICATION_QUESTIONS[clarification_language]
                ],
            )

        if initial_classification.confidence < 0.6 or initial_classification.missing_profile_fields:
            questions = initial_classification.clarification_questions
            if response_language != "es":
                questions = self._translate_strings(
                    questions,
                    source_language="es",
                    target_language=response_language,
                )
                if questions is None:
                    return self._abstention_response(
                        initial_classification,
                        profile,
                        "not_run",
                        correlation_id,
                        response_language=response_language,
                        evidence_language=evidence_language,
                        reasons=["clarification_translation_unavailable_or_unsafe"],
                    )
            return self._clarification_response(
                initial_classification,
                profile,
                "not_run",
                correlation_id,
                response_language=response_language,
                evidence_language=evidence_language,
                clarification_questions=questions,
            )

        if (
            initial_classification.procedure_type == "registration"
            and is_migration_registration_query(request.query)
            and has_unrelated_procedure_object(request.query)
        ):
            return self._abstention_response(
                initial_classification,
                profile,
                "not_run",
                correlation_id,
                response_language=response_language,
                evidence_language=evidence_language,
                reasons=["unsupported_procedure_object"],
            )

        retrieval_query, retrieval_language = _retrieval_query_and_language(
            request.query, initial_classification
        )
        retrieval_options = {"correlation_id": correlation_id}
        if (
            initial_classification.procedure_type == "registration"
            and is_migration_registration_query(request.query)
        ):
            retrieval_options["retrieval_query"] = retrieval_query

        if hasattr(self.rag_service, "retrieve_evidence_adaptive"):
            evidence = self.rag_service.retrieve_evidence_adaptive(
                request.query,
                retrieval_language or detected_language,
                **retrieval_options,
            )
        else:
            evidence = self.rag_service.retrieve_evidence(
                request.query,
                **retrieval_options,
            )
        results = list(evidence.get("results") or [])
        retrieval_mode = evidence.get("search_mode") or "unknown"
        classification = self.classifier.classify(
            request.query,
            profile,
            retrieved_chunks=results,
        )
        classification.detected_language = detected_language
        adaptive_metadata = evidence.get("adaptive_retrieval") or {}
        query_translation_applied = bool(
            adaptive_metadata.get("translated_targets")
        )

        if classification.confidence < 0.6 or classification.missing_profile_fields:
            return self._clarification_response(
                classification,
                profile,
                retrieval_mode,
                correlation_id,
                response_language=response_language,
                evidence_language=evidence_language,
            )

        recommendation = self.generator.generate_steps(
            classification.procedure_type,
            results,
            profile,
            query=request.query,
            retrieval_mode=retrieval_mode,
            correlation_id=correlation_id,
        )
        recommendation.classification_confidence = classification.confidence
        recommendation.language = response_language
        recommendation.detected_language = detected_language
        recommendation.evidence_language = evidence_language
        recommendation.translation_applied = query_translation_applied
        if not recommendation.evidence_sufficient:
            return recommendation

        assessment = dict(evidence.get("evidence_assessment") or {})
        cross_script_registration = (
            classification.procedure_type == "registration"
            and bool(recommendation.steps)
            and all(
                step.relevance_basis == "cross_script_type_match"
                for step in recommendation.steps
            )
        )
        if not assessment.get("sufficient", False) and not cross_script_registration:
            reasons = list(assessment.get("reasons") or ["insufficient_evidence"])
            return self._abstention_response(
                classification,
                profile,
                retrieval_mode,
                correlation_id,
                response_language=response_language,
                evidence_language=evidence_language,
                reasons=reasons,
                translation_applied=query_translation_applied,
                warnings=recommendation.warnings,
            )

        evaluation = self.evaluator.evaluate(recommendation)
        if not evaluation.sufficient:
            recommendation.status = "abstained"
            recommendation.steps = []
            recommendation.total_estimated_days = None
            recommendation.evidence_sufficient = False
            recommendation.missing_information = list(evaluation.reasons)
            recommendation.abstention_reason = ";".join(evaluation.reasons)
        else:
            self._localize_recommendation(recommendation, response_language)
        logger.info(
            "procedural_recommendation_completed",
            correlation_id=correlation_id,
            procedure_type=recommendation.procedure_type,
            status=recommendation.status,
            step_count=len(recommendation.steps),
        )
        return recommendation

    def save_feedback(self, feedback: ProceduralFeedback) -> ProceduralFeedbackStored:
        """Persist one procedural feedback item atomically, rejecting duplicates.

        Concurrency guarantee:
        1. An in-process ``threading.Lock`` serializes concurrent worker threads.
        2. An exclusive lockfile (``os.open(..., O_CREAT | O_EXCL)``) guards the
           reservation window across OS processes on the same local filesystem
           while ``atomic_write_json`` stages and publishes ``target_path``.
        """
        timestamp_utc = datetime.now(timezone.utc).isoformat()
        target_path = self.feedback_dir / f"feedback_{feedback.correlation_id}.json"
        lock_path = self.feedback_dir / f".feedback_{feedback.correlation_id}.lock"
        payload = feedback.model_dump(mode="json")
        payload["timestamp_utc"] = timestamp_utc

        with _FEEDBACK_WRITE_LOCK:
            self.feedback_dir.mkdir(parents=True, exist_ok=True)
            if target_path.exists():
                logger.warning(
                    "procedural_feedback_duplicate_rejected",
                    correlation_id=feedback.correlation_id,
                )
                raise DuplicateFeedbackError(feedback.correlation_id)

            lock_fd = None
            try:
                lock_fd = os.open(
                    str(lock_path),
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                )
            except FileExistsError as error:
                logger.warning(
                    "procedural_feedback_duplicate_rejected",
                    correlation_id=feedback.correlation_id,
                )
                raise DuplicateFeedbackError(feedback.correlation_id) from error

            try:
                if target_path.exists():
                    logger.warning(
                        "procedural_feedback_duplicate_rejected",
                        correlation_id=feedback.correlation_id,
                    )
                    raise DuplicateFeedbackError(feedback.correlation_id)
                atomic_write_json(target_path, payload)
            finally:
                if lock_fd is not None:
                    try:
                        os.close(lock_fd)
                    except OSError:
                        pass
                try:
                    lock_path.unlink(missing_ok=True)
                except OSError:
                    pass

        logger.info(
            "procedural_feedback_saved",
            correlation_id=feedback.correlation_id,
            procedure_type=feedback.procedure_type,
            language=feedback.language,
        )
        return ProceduralFeedbackStored(**payload)

    @staticmethod
    def _compute_metric_averages(records: list[dict]) -> ProceduralMetricStats:
        if not records:
            return ProceduralMetricStats(
                precision=0.0,
                completeness=0.0,
                usefulness=0.0,
                clarity=0.0,
            )
        count = len(records)
        return ProceduralMetricStats(
            precision=round(
                sum(float(item["precision_score"]) for item in records) / count, 3
            ),
            completeness=round(
                sum(float(item["completeness_score"]) for item in records) / count, 3
            ),
            usefulness=round(
                sum(float(item["usefulness_score"]) for item in records) / count, 3
            ),
            clarity=round(
                sum(float(item["clarity_score"]) for item in records) / count, 3
            ),
        )

    def get_feedback_summary(self) -> ProceduralFeedbackSummary:
        """Load stored feedback files and compute aggregate and grouped averages."""
        records: list[dict] = []
        invalid_files_skipped = 0
        if self.feedback_dir.exists():
            for path in sorted(self.feedback_dir.glob("feedback_*.json")):
                if not path.is_file():
                    continue
                try:
                    raw_text = path.read_text(encoding="utf-8")
                except OSError as error:
                    logger.error(
                        "procedural_feedback_io_read_failed",
                        filename=path.name,
                        error_type=type(error).__name__,
                    )
                    raise

                try:
                    raw = json.loads(raw_text)
                    if not isinstance(raw, dict):
                        raise ValueError("Feedback JSON root must be an object")
                    validated = ProceduralFeedbackStored.model_validate(raw)
                    if path.name != f"feedback_{validated.correlation_id}.json":
                        raise ValueError("Feedback filename does not match correlation_id")
                    records.append(validated.model_dump(mode="json"))
                except (
                    json.JSONDecodeError,
                    PydanticValidationError,
                    ValueError,
                    TypeError,
                    KeyError,
                ) as error:
                    invalid_files_skipped += 1
                    logger.warning(
                        "procedural_feedback_file_skipped",
                        filename=path.name,
                        reason=type(error).__name__,
                    )

        by_procedure: Dict[str, list[dict]] = {}
        by_language: Dict[str, list[dict]] = {}
        for item in records:
            by_procedure.setdefault(item["procedure_type"], []).append(item)
            by_language.setdefault(item["language"], []).append(item)

        return ProceduralFeedbackSummary(
            total_feedbacks=len(records),
            invalid_files_skipped=invalid_files_skipped,
            averages=self._compute_metric_averages(records),
            by_procedure_type={
                proc_type: ProceduralFeedbackGroupSummary(
                    count=len(group),
                    averages=self._compute_metric_averages(group),
                )
                for proc_type, group in sorted(by_procedure.items())
            },
            by_language={
                lang: ProceduralFeedbackGroupSummary(
                    count=len(group),
                    averages=self._compute_metric_averages(group),
                )
                for lang, group in sorted(by_language.items())
            },
        )