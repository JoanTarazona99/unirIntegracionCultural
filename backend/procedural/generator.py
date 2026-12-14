"""Generate structured procedures from retrieved, traceable evidence."""

from __future__ import annotations

from collections import Counter
from datetime import date
import json
import math
from pathlib import Path
import re
from typing import Dict, Iterable, List, Mapping, Optional, Tuple
import unicodedata
from urllib.parse import urlsplit

from app.api.models import ProcedureStep, ProceduralRecommendation
from app.config.logging_config import get_logger
from procedural.applicable_notes import select_applicable_notes
from procedural.classifier import ProcedureClassifier
from trust.hallucination import assess_evidence_sufficiency


# Uncalibrated hypotheses, not probabilities or evidence of source reliability.
# These are per-chunk admission thresholds; ProcedureEvaluator separately requires
# mean step evidence >= 0.6, so admitting a chunk does not guarantee completion.
MIN_SOURCE_TRUST = 0.5
MIN_QUERY_RELEVANCE = 0.5
EVIDENCE_MAP_PATH = Path(__file__).with_name("evidence_map.json")
logger = get_logger(__name__)

_MIGRATION_TERMS = ("migrat", "migraci", "миграц")
_UNRELATED_LATIN_OBJECTS = frozenset(
    (
        "coche", "coches", "auto", "autos", "automovil", "vehiculo", "carro", "moto",
        "empresa", "negocio", "sociedad", "marca", "matrimonio", "boda", "nacimiento",
        "perro", "gato", "mascota", "car", "cars", "vehicle", "company", "business",
        "trademark", "marriage", "wedding", "birth", "dog", "cat", "pet", "voiture",
        "vehicule", "entreprise", "societe", "marque", "mariage", "naissance", "chien",
        "chat", "fahrzeug", "firma", "unternehmen", "marke", "ehe", "hochzeit",
        "geburt", "hund", "katze",
    )
)
_UNRELATED_RUSSIAN_ROOTS = (
    "машин", "автомобил", "компани", "фирм", "предприяти", "брак", "свадьб",
    "рожден", "собак", "кошк",
)


def _normalize_topic_text(text: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFKD", text.lower())
        if not unicodedata.category(char).startswith("M")
    )


def is_migration_registration_query(query: str) -> bool:
    normalized = _normalize_topic_text(query)
    return any(_normalize_topic_text(term) in normalized for term in _MIGRATION_TERMS)


def has_unrelated_procedure_object(query: str) -> bool:
    """Apply a curated exclusion list; unknown objects are not covered."""
    tokens = re.findall(r"[^\W_]+", _normalize_topic_text(query))
    return any(
        token in _UNRELATED_LATIN_OBJECTS or token.startswith(_UNRELATED_RUSSIAN_ROOTS)
        for token in tokens
    )


def _dominant_script(text: str) -> Optional[str]:
    counts: Counter = Counter()
    for char in text:
        if not char.isalpha():
            continue
        name = unicodedata.name(char, "")
        if name.startswith(("CJK", "HIRAGANA", "KATAKANA", "HANGUL", "BOPOMOFO")):
            script = "cjk"
        elif name.startswith(("LATIN", "CYRILLIC", "ARABIC", "ARMENIAN")):
            script = name.split(" ", 1)[0].lower()
        else:
            script = "other"
        counts[script] += 1
    if not counts:
        return None
    script, count = counts.most_common(1)[0]
    return script if count * 5 >= sum(counts.values()) * 4 else None


class ProcedureGenerator:
    """Deterministic extractor; templates provide structure, never facts."""

    def __init__(self, evidence_map: Optional[Mapping[str, Dict]] = None):
        if evidence_map is None:
            try:
                with EVIDENCE_MAP_PATH.open(encoding="utf-8") as file:
                    evidence_map = json.load(file)
            except FileNotFoundError as error:
                logger.warning(
                    "procedural_evidence_map_unavailable",
                    reason="missing", error_type=type(error).__name__,
                )
                evidence_map = {}
            except OSError as error:
                logger.warning(
                    "procedural_evidence_map_unavailable",
                    reason="unreadable", error_type=type(error).__name__,
                )
                evidence_map = {}
            except UnicodeError as error:
                logger.warning(
                    "procedural_evidence_map_unavailable",
                    reason="invalid_encoding", error_type=type(error).__name__,
                )
                evidence_map = {}
            except (ValueError, RecursionError) as error:
                logger.warning(
                    "procedural_evidence_map_unavailable",
                    reason="invalid_json", error_type=type(error).__name__,
                )
                evidence_map = {}
        if not isinstance(evidence_map, Mapping):
            logger.warning("procedural_evidence_map_unavailable", reason="invalid_root")
            evidence_map = {}
        self.evidence_map = evidence_map

    _NUMBERED_RE = re.compile(r"^\s*(\d+)[.)]\s+(.+?)\s*$")
    _BULLET_RE = re.compile(r"^\s*[-*•]\s+(.+?)\s*$")
    _DAY_RANGE_RE = re.compile(
        r"(\d+)\s*[-–]\s*(\d+)\s*"
        r"(?:business\s+|working\s+|рабоч\w*\s+)?(?:days?|d[ií]as?|дн\w*)",
        re.IGNORECASE,
    )
    _DAY_RE = re.compile(
        r"(?:within\s+|dentro\s+de\s+|за\s+|в\s+течение\s+)?"
        r"(\d+)\s*(?:business\s+|working\s+)?(?:days?|d[ií]as?|дн\w*)",
        re.IGNORECASE,
    )
    _MONTH_RE = re.compile(
        r"(\d+)\s*(?:months?|mes(?:es)?|месяц\w*)",
        re.IGNORECASE,
    )
    _HEADINGS = {
        "process": (
            "proceso", "procedimiento", "process", "procedure", "процесс",
            "процедура", "как", "продление визы", "visa extension",
            "extension de visa", "extensión de visado",
        ),
        "documents": ("documentos", "documents", "документы", "требования", "requirements"),
        "deadline": (
            "plazo", "plazos", "deadline", "processing time", "срок", "сроки",
            "calendario financiero",
            "tiempo de procesamiento", "время обработки",
        ),
        "entity": (
            "organismo", "responsable", "responsible", "place", "lugar",
            "место", "где", "куда обращаться",
        ),
        "obligation": ("обязанность",),
        "exceptions": ("исключения",),
    }
    _ENTITY_BY_SOURCE = {
        "МВД РФ": "Ministerio del Interior de la Federación Rusa (МВД РФ)",
        "ГУВМ МВД": "Dirección General de Migración del МВД (ГУВМ МВД)",
        "МФЦ": "Centro Multifuncional (МФЦ)",
        "Госуслуги": "Portal Госуслуги / organismo seleccionado",
        "КубГУ": "Universidad Estatal de Kubán (КубГУ)",
        "FAQ": "Universidad Estatal de Kubán (КубГУ)",
        "Документы": "Universidad y autoridad documental competente",
    }

    @staticmethod
    def _as_dict(chunk) -> Dict:
        if isinstance(chunk, dict):
            return dict(chunk)
        metadata = dict(getattr(chunk, "metadata", {}) or {})
        return {
            "id": getattr(chunk, "id", ""),
            "source": getattr(chunk, "source", ""),
            "title": getattr(chunk, "title", ""),
            "content": getattr(chunk, "content", ""),
            "source_url": getattr(chunk, "source_url", None),
            "metadata": metadata,
        }

    @staticmethod
    def _profile_dict(user_profile) -> Dict:
        if user_profile is None:
            return {}
        if hasattr(user_profile, "model_dump"):
            return user_profile.model_dump(exclude_none=True)
        if isinstance(user_profile, dict):
            nested = user_profile.get("profile")
            return dict(nested if isinstance(nested, dict) else user_profile)
        return {}

    @classmethod
    def _heading_type(cls, line: str) -> Optional[str]:
        normalized = line.casefold().strip().rstrip(":")
        for heading_type, markers in cls._HEADINGS.items():
            if any(normalized.startswith(marker) for marker in markers):
                return heading_type
        return None

    @classmethod
    def _deadline_days(cls, deadline_text: Optional[str]) -> Optional[int]:
        if not deadline_text:
            return None
        match = cls._DAY_RANGE_RE.search(deadline_text)
        if match:
            return int(match.group(2))
        match = cls._DAY_RE.search(deadline_text)
        if match:
            return int(match.group(1))
        match = cls._MONTH_RE.search(deadline_text)
        if match:
            return int(match.group(1)) * 30
        return None

    @classmethod
    def _extract_chunk(cls, chunk: Dict) -> Tuple[List[str], List[str], Optional[str], Optional[str]]:
        actions: List[str] = []
        documents: List[str] = []
        deadline_text = None
        responsible_entity = None
        section = None

        for raw_line in str(chunk.get("content") or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            inline_heading = cls._heading_type(line)
            if inline_heading:
                section = inline_heading
                if ":" in line:
                    value = line.split(":", 1)[1].strip()
                    if inline_heading == "deadline" and value and deadline_text is None:
                        deadline_text = value
                    elif inline_heading == "entity" and value:
                        responsible_entity = value
                continue
            if ":" in line:
                heading_candidate = line.split(":", 1)[0]
                letters = [char for char in heading_candidate if char.isalpha()]
                uppercase_ratio = (
                    sum(char.isupper() for char in letters) / len(letters)
                    if letters else 0.0
                )
                if uppercase_ratio >= 0.7:
                    section = None
                    continue

            numbered = cls._NUMBERED_RE.match(line)
            bullet = cls._BULLET_RE.match(line)
            item = numbered.group(2) if numbered else bullet.group(1) if bullet else None
            if item is not None:
                if section in ("obligation", "exceptions"):
                    continue
                item_heading = cls._heading_type(item)
                if item_heading and ":" in item:
                    value = item.split(":", 1)[1].strip()
                    if item_heading == "deadline" and value and deadline_text is None:
                        deadline_text = value
                    elif item_heading == "entity" and value:
                        responsible_entity = value
                    continue
                if section == "documents":
                    documents.append(item)
                elif section == "deadline" and deadline_text is None:
                    deadline_text = item
                elif section == "process" or numbered:
                    actions.append(item)
                    deadline_markers = (
                        "before", "within", "dentro", "antes", "days", "dias", "días",
                        "months", "mes", "дней", "дня", "месяц", "до истеч",
                    )
                    if deadline_text is None and any(
                        marker in item.casefold() for marker in deadline_markers
                    ):
                        deadline_text = item
                continue

            if section == "deadline" and deadline_text is None:
                deadline_text = line
            elif section == "entity" and responsible_entity is None:
                responsible_entity = line

        return actions, documents, deadline_text, responsible_entity

    @classmethod
    def _note_sections(cls, chunk: Dict) -> Dict[str, str]:
        sections: Dict[str, str] = {}
        duplicates = set()
        for raw_line in str(chunk.get("content") or "").splitlines():
            line = raw_line.strip()
            heading = cls._heading_type(line)
            if heading not in ("obligation", "exceptions") or ":" not in line:
                continue
            if heading in sections:
                duplicates.add(heading)
            else:
                sections[heading] = line.split(":", 1)[1].strip()
        for heading in duplicates:
            sections.pop(heading, None)
        return sections

    @classmethod
    def _query_relevance(cls, query: str, chunk: Dict, procedure_type: str) -> float:
        if not query.strip():
            return 0.0
        # Exclude retrieval scores: RRF is a ranking signal, not confidence.
        text_only = {key: chunk.get(key, "") for key in ("title", "content", "source")}
        assessment = assess_evidence_sufficiency(query, [text_only], retrieval_top_k=1)
        _, documents, deadline, entity = cls._extract_chunk(chunk)
        slots = (documents, deadline, entity) if procedure_type != "other" else ()
        slot_coverage = sum(bool(slot) for slot in slots) / len(slots) if slots else 0.0
        return assessment.query_term_coverage * (
            0.5 + 0.25 * assessment.query_entity_coverage + 0.25 * slot_coverage
        )

    def assess_chunk(self, chunk, procedure_type: str, query: str) -> Dict:
        """Assess one chunk independently of retrieval ranking and caller-supplied scores."""
        chunk = self._as_dict(chunk)
        chunk_id = str(chunk.get("id") or chunk.get("chunk_id") or "").strip()
        title = str(chunk.get("title") or "").strip()
        url = chunk.get("source_url") or chunk.get("url")
        relevance = self._query_relevance(query, chunk, procedure_type)
        query_script = _dominant_script(query)
        chunk_script = _dominant_script(f"{title} {chunk.get('content') or ''}")
        cross_script = bool(query_script and chunk_script and query_script != chunk_script)
        basis = "cross_script_type_match" if cross_script else "lexical"
        result = {
            "admissible": False, "source_trust": None,
            "query_relevance": relevance, "relevance_basis": basis,
        }
        entry = self.evidence_map.get(chunk_id)
        if not isinstance(entry, dict) or entry.get("reviewed") is not True:
            return result
        if not isinstance(url, str):
            return result
        try:
            parsed = urlsplit(url)
            valid_url = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
        except ValueError:
            valid_url = False
        if not valid_url:
            return result
        if (
            not chunk_id or not title or entry.get("title") != title
            or entry.get("source_url") != url
            or entry.get("procedure_type") != procedure_type
            or not isinstance(entry.get("reviewed_by"), str)
            or not entry["reviewed_by"].strip()
            or not isinstance(entry.get("rationale"), str)
            or not entry["rationale"].strip()
        ):
            return result
        try:
            date.fromisoformat(entry.get("reviewed_date", ""))
        except (TypeError, ValueError):
            return result
        trust = entry.get("source_trust")
        if isinstance(trust, bool) or not isinstance(trust, (int, float)):
            return result
        if not math.isfinite(trust) or not 0.0 <= trust <= 1.0:
            return result
        result["source_trust"] = float(trust)
        if cross_script:
            _, documents, deadline, entity = self._extract_chunk(chunk)
            relevant = (
                is_migration_registration_query(query)
                and not has_unrelated_procedure_object(query)
                and ProcedureClassifier().classify(query).procedure_type == procedure_type
                and bool(documents and deadline and entity)
            )
        else:
            relevant = relevance >= MIN_QUERY_RELEVANCE
        result["admissible"] = trust >= MIN_SOURCE_TRUST and relevant
        return result

    def filter_admissible_chunks(self, chunks: Iterable, procedure_type: str, query: str) -> List[Dict]:
        admitted = []
        for item in chunks:
            chunk = self._as_dict(item)
            assessment = self.assess_chunk(chunk, procedure_type, query)
            if assessment["admissible"]:
                chunk["source_trust"] = assessment["source_trust"]
                chunk["query_relevance"] = assessment["query_relevance"]
                chunk["relevance_basis"] = assessment["relevance_basis"]
                admitted.append(chunk)
        return admitted

    def generate_steps(
        self,
        procedure_type: str,
        retrieved_chunks: Iterable,
        user_profile=None,
        *,
        query: str = "",
        retrieval_mode: str = "unknown",
        correlation_id: str = "",
    ) -> ProceduralRecommendation:
        retrieved_chunks = list(retrieved_chunks)
        chunks = self.filter_admissible_chunks(retrieved_chunks, procedure_type, query)
        steps: List[ProcedureStep] = []
        warnings: List[str] = []
        rejected_count = len(retrieved_chunks) - len(chunks)
        if rejected_count:
            warnings.append(
                f"Se descartaron {rejected_count} fragmentos por no cumplir los criterios de admisibilidad."
            )
        cross_script_count = sum(
            chunk["relevance_basis"] == "cross_script_type_match" for chunk in chunks
        )
        if cross_script_count:
            admission = "Se admitió 1 fragmento" if cross_script_count == 1 else (
                f"Se admitieron {cross_script_count} fragmentos"
            )
            warnings.append(
                f"{admission} por coincidencia de tipo de trámite entre escrituras."
            )

        for chunk in chunks:
            source_url = chunk.get("source_url") or chunk.get("url")
            source_title = str(chunk.get("title") or "").strip()
            chunk_id = str(chunk.get("id") or chunk.get("chunk_id") or "").strip()
            if not source_url or not source_title or not chunk_id:
                warnings.append("Se descartó evidencia sin URL, título o chunk_id trazable.")
                continue

            actions, documents, deadline_text, explicit_entity = self._extract_chunk(chunk)
            entity = explicit_entity or self._ENTITY_BY_SOURCE.get(chunk.get("source"))
            if not actions:
                actions = [source_title]

            metadata = dict(chunk.get("metadata") or {})
            version_id = metadata.get("version_id") or chunk.get("version_id")
            source_trust = chunk["source_trust"]
            query_relevance = chunk["query_relevance"]
            # Cross-script trust as evidence confidence is an uncalibrated hypothesis.
            confidence = (
                source_trust if chunk["relevance_basis"] == "cross_script_type_match"
                else min(source_trust, query_relevance)
            )
            for action_index, action in enumerate(actions):
                step_documents = documents if action_index == 0 else []
                notes = None
                if not steps:
                    notes = select_applicable_notes(
                        self._note_sections(chunk), self._profile_dict(user_profile)
                    )
                steps.append(
                    ProcedureStep(
                        step_number=len(steps) + 1,
                        title=action[:160],
                        description=action,
                        required_documents=step_documents,
                        deadline_days=self._deadline_days(deadline_text),
                        deadline_text=deadline_text,
                        responsible_entity=entity,
                        source_url=source_url,
                        source_title=source_title,
                        evidence_confidence=confidence,
                        source_trust=source_trust,
                        query_relevance=query_relevance,
                        relevance_basis=chunk["relevance_basis"],
                        evidence_chunk_ids=[chunk_id],
                        source_version_id=version_id,
                        applicable_notes=notes,
                    )
                )

        evidence_sufficient = bool(steps) and all(
            step.evidence_confidence >= 0.5 and step.evidence_chunk_ids
            for step in steps
        )
        return ProceduralRecommendation(
            status="complete" if evidence_sufficient else "abstained",
            procedure_type=procedure_type,
            classification_confidence=1.0,
            user_profile_context=self._profile_dict(user_profile),
            steps=steps if evidence_sufficient else [],
            total_estimated_days=None,
            warnings=warnings,
            missing_information=[] if evidence_sufficient else ["no_admissible_evidence_for_procedure_type"],
            clarification_questions=[],
            evidence_sufficient=evidence_sufficient,
            abstention_reason=None if evidence_sufficient else "no_admissible_evidence_for_procedure_type",
            retrieval_mode=retrieval_mode,
            correlation_id=correlation_id,
        )