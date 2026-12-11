"""
Módulo RAG Mejorado - Documentos Oficiales de KubGU
Integración con fuentes oficiales: КубГУ, МВД РФ, МФЦ, Госуслуги

Features:
- Semantic search using sentence-transformers (paraphrase-multilingual-MiniLM-L12-v2)
- LLM integration with Ollama (llama3, qwen2, mistral)
- Keyword fallback if embeddings/LLM fail
- Cosine similarity for semantic matching
- Conversation history per session
"""

import hashlib
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime
import numpy as np
from pathlib import Path
from typing import List, Dict, Optional, Tuple, Generator, AsyncGenerator
from urllib.parse import urlparse


logger = logging.getLogger(__name__)


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _environment_flag(name: str, configured: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return configured
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _development_environment() -> bool:
    configured = getattr(globals().get("_settings"), "environment", "development")
    return os.environ.get("ENVIRONMENT", configured).strip().lower() == "development"


def _raw_query_logging_enabled() -> bool:
    configured = getattr(globals().get("_settings"), "log_raw_queries", False)
    return _development_environment() and _environment_flag("LOG_RAW_QUERIES", configured)


def _raw_rag_payload_logging_enabled() -> bool:
    configured = getattr(globals().get("_settings"), "log_raw_rag_payloads", False)
    return _raw_query_logging_enabled() and _environment_flag(
        "LOG_RAW_RAG_PAYLOADS", configured
    )


def _sanitized_url_metadata(value: object) -> Dict[str, str]:
    if not isinstance(value, str) or not value:
        return {}
    parsed = urlparse(value)
    return {
        "url_hostname": parsed.hostname or "",
        "url_path": parsed.path or "/",
        "url_sha256": _sha256_text(value),
    }


def _log_rag_debug_payload(query: str, response: str, results: List[Dict]) -> None:
    if not _environment_flag("RAG_DEBUG"):
        return

    raw_query_logged = _raw_query_logging_enabled()
    raw_payload_logged = _raw_rag_payload_logging_enabled()
    event = {
        "query_sha256": _sha256_text(query),
        "query_length": len(query),
        "response_sha256": _sha256_text(response or ""),
        "response_length": len(response or ""),
        "result_count": len(results),
        "chunk_count": len(results),
        "source_count": len(results),
        "source_id": (
            results[0].get("source_id") or results[0].get("source")
            if results and isinstance(results[0], dict)
            else None
        ),
        "raw_payload_logged": raw_payload_logged,
        "privacy_mode": (
            "development_raw"
            if raw_payload_logged
            else "development_raw_query"
            if raw_query_logged
            else "redacted"
        ),
    }
    if results and isinstance(results[0], dict):
        source_url = results[0].get("source_url") or results[0].get("url")
        event.update(_sanitized_url_metadata(source_url))
    if raw_query_logged:
        event["query"] = query
    if raw_payload_logged:
        event["response"] = response
        event["chunks"] = [
            result.get("content", "")
            for result in results
            if isinstance(result, dict)
        ]
    logger.debug("rag_debug_payload", extra={"rag_event": event})

# Try to import LLM module
LLM_AVAILABLE = False
try:
    from llm_module import get_llm_instance, LLMModule
    LLM_AVAILABLE = True
    print("[RAG] LLM module available - Natural language generation enabled")
except ImportError:
    print("[RAG] LLM module not available - Using template responses")

# Try to import translator for content translation
TRANSLATOR_AVAILABLE = False
try:
    from translator import MultiLanguageTranslator
    _translator_instance = None

    def get_translator():
        global _translator_instance
        if _translator_instance is None:
            _translator_instance = MultiLanguageTranslator()
        return _translator_instance

    TRANSLATOR_AVAILABLE = True
    print("[RAG] Translator available - Content translation enabled")
except ImportError:
    print("[RAG] Translator not available - Content will remain in original language")

    def get_translator():
        return None

# Try to import sentence-transformers for semantic search
# NOTE: Disabled by default due to CPU compatibility issues on some systems.
# Controlled via settings.enable_semantic_search (env: ENABLE_SEMANTIC_SEARCH=1).
SEMANTIC_SEARCH_AVAILABLE = False

# Resolve the flag from centralized settings, falling back to the env var
# so the module still works when imported outside the app context.
try:
    from app.config.settings import settings as _settings
    _semantic_search_enabled = _settings.enable_semantic_search
except Exception:
    _semantic_search_enabled = os.environ.get('ENABLE_SEMANTIC_SEARCH', '0') == '1'

if _semantic_search_enabled:
    try:
        from sentence_transformers import SentenceTransformer
        SEMANTIC_SEARCH_AVAILABLE = True
        print("[RAG] sentence-transformers loaded successfully - Semantic search enabled")
    except ImportError:
        print("[RAG] sentence-transformers not available - Using keyword fallback")
else:
    print("[RAG] Semantic search disabled (keyword fallback active). Set ENABLE_SEMANTIC_SEARCH=1 to enable.")


class SemanticSearchEngine:
    """Motor de búsqueda semántica usando sentence-transformers"""

    def __init__(self, model_name: str = 'paraphrase-multilingual-MiniLM-L12-v2'):
        self.model = None
        self.embeddings = None
        self.documents = []
        self.model_name = model_name
        self._initialized = False

        if SEMANTIC_SEARCH_AVAILABLE:
            try:
                print(f"[RAG] Loading model: {model_name}")
                import warnings
                warnings.filterwarnings('ignore')
                self.model = SentenceTransformer(model_name)
                self._initialized = True
                print("[RAG] Semantic search engine initialized successfully")
            except Exception as e:
                print(f"[RAG] Error loading model: {e}")
                self._initialized = False
            except SystemError as e:
                print(f"[RAG] System error in model loading (likely CPU compatibility): {e}")
                self._initialized = False
            except BaseException as e:
                print(f"[RAG] Unexpected error loading model: {type(e).__name__}: {e}")
                self._initialized = False

    def build_index(self, documents: List[Dict]) -> bool:
        """Build vector index from documents"""
        if not self._initialized or not self.model:
            return False

        try:
            self.documents = []
            texts = []

            for doc in documents:
                # Combine title and content for embedding
                aliases = " ".join(doc.get('aliases', []) or [])
                text = f"{aliases} {doc.get('title', '')} {doc.get('content', '')}"
                texts.append(text)
                self.documents.append(doc)

            print(f"[RAG] Building embeddings for {len(texts)} documents...")
            self.embeddings = self.model.encode(texts, convert_to_numpy=True, show_progress_bar=False)
            print(f"[RAG] Embeddings built: shape {self.embeddings.shape}")
            return True
        except Exception as e:
            print(f"[RAG] Error building index: {e}")
            return False

    def search(self, query: str, top_k: int = 5) -> List[Tuple[Dict, float]]:
        """Search using cosine similarity"""
        if not self._initialized or self.embeddings is None:
            return []

        try:
            # Encode query
            query_embedding = self.model.encode([query], convert_to_numpy=True, show_progress_bar=False)[0]

            # Compute cosine similarity
            similarities = np.dot(self.embeddings, query_embedding) / (
                np.linalg.norm(self.embeddings, axis=1) * np.linalg.norm(query_embedding)
            )

            # Get top-k indices
            top_indices = np.argsort(similarities)[::-1][:top_k]

            results = []
            for idx in top_indices:
                if similarities[idx] > 0.3:  # Similarity threshold
                    results.append((self.documents[idx], float(similarities[idx])))

            return results
        except Exception as e:
            print(f"[RAG] Error in semantic search: {e}")
            return []


class OfficialDocumentLibrary:
    """Biblioteca de documentos oficiales para RAG"""

    def __init__(self, project_root: Optional[Path] = None):
        self.project_root = Path(project_root or Path(__file__).resolve().parent.parent)
        self.state_data_dir = self.project_root / "data"
        self.rehydration_events: List[Dict] = []
        self.documents = {}
        self.flat_documents = []  # Flattened for embedding
        self.semantic_engine = None
        self._use_semantic = False
        self._initialize_documents()
        self._rehydrate_active_sources()
        self._flatten_documents()
        self._initialize_semantic_search()

    def _record_rehydration_event(
        self,
        event: str,
        *,
        source_id: Optional[str] = None,
        version_id: Optional[str] = None,
        reason: str,
        correlation_id: Optional[str] = None,
    ) -> None:
        entry = {
            "event": event,
            "source_id": source_id,
            "version_id": version_id,
            "reason": reason,
            "correlation_id": correlation_id,
        }
        self.rehydration_events.append(entry)
        log_method = logger.info if event == "source_rehydrated" else logger.warning
        log_method("rag_source_rehydration", extra={"rag_event": entry})

    @staticmethod
    def _valid_state_identifier(value: object) -> bool:
        return (
            isinstance(value, str)
            and bool(value.strip())
            and value not in {".", ".."}
            and Path(value).name == value
        )

    @staticmethod
    def _valid_http_url(value: object) -> bool:
        if not isinstance(value, str):
            return False
        parsed = urlparse(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.netloc)

    @staticmethod
    def _source_aliases(source: Dict) -> List[str]:
        """Return configured aliases plus stable source identity variants."""
        raw_aliases = source.get("aliases", [])
        if not isinstance(raw_aliases, list):
            raw_aliases = []
        parsed = urlparse(str(source.get("url") or ""))
        hostname_alias = parsed.netloc.lower().removeprefix("www.").split(".")[0]
        candidates = [
            *raw_aliases,
            source.get("target_source"),
            source.get("source_id"),
            hostname_alias,
        ]
        aliases: List[str] = []
        seen = set()
        for candidate in candidates:
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            normalized = candidate.strip()
            key = normalized.casefold()
            if key not in seen:
                aliases.append(normalized)
                seen.add(key)
        return aliases

    def _rehydrate_active_sources(self) -> None:
        """Load active persisted versions without mutating the state repository."""
        registry_path = self.state_data_dir / "source_registry.json"
        versions_root = self.state_data_dir / "kb_versions"
        if not registry_path.exists():
            self._record_rehydration_event(
                "source_rehydration_skipped",
                reason="registry_missing",
            )
            return

        try:
            registry = json.loads(registry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._record_rehydration_event(
                "source_rehydration_skipped",
                reason="invalid_registry_json",
            )
            return

        if not isinstance(registry, list):
            self._record_rehydration_event(
                "source_rehydration_skipped",
                reason="invalid_registry_structure",
            )
            return

        seen_source_ids = set()
        for source in registry:
            if not isinstance(source, dict) or source.get("status") != "active":
                continue

            source_id = source.get("source_id")
            version_id = source.get("active_version")
            correlation_id = source.get("correlation_id")
            if not self._valid_state_identifier(source_id):
                self._record_rehydration_event(
                    "source_rehydration_skipped",
                    source_id=source_id if isinstance(source_id, str) else None,
                    version_id=version_id if isinstance(version_id, str) else None,
                    reason="invalid_source_id",
                    correlation_id=correlation_id,
                )
                continue
            if source_id in seen_source_ids:
                self._record_rehydration_event(
                    "source_rehydration_skipped",
                    source_id=source_id,
                    version_id=version_id if isinstance(version_id, str) else None,
                    reason="duplicate_registry_source",
                    correlation_id=correlation_id,
                )
                continue
            seen_source_ids.add(source_id)

            if not self._valid_state_identifier(version_id):
                self._record_rehydration_event(
                    "source_rehydration_skipped",
                    source_id=source_id,
                    version_id=version_id if isinstance(version_id, str) else None,
                    reason="active_version_missing_or_invalid",
                    correlation_id=correlation_id,
                )
                continue

            version_path = versions_root / source_id / f"{version_id}.json"
            if not version_path.is_file():
                self._record_rehydration_event(
                    "source_rehydration_skipped",
                    source_id=source_id,
                    version_id=version_id,
                    reason="version_file_missing",
                    correlation_id=correlation_id,
                )
                continue

            try:
                version = json.loads(version_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._record_rehydration_event(
                    "source_rehydration_skipped",
                    source_id=source_id,
                    version_id=version_id,
                    reason="invalid_version_json",
                    correlation_id=correlation_id,
                )
                continue

            required_strings = ("source_id", "version_id", "url", "fingerprint", "content")
            if not isinstance(version, dict) or any(
                not isinstance(version.get(field), str) or not version[field].strip()
                for field in required_strings
            ):
                self._record_rehydration_event(
                    "source_rehydration_skipped",
                    source_id=source_id,
                    version_id=version_id,
                    reason="invalid_version_structure",
                    correlation_id=correlation_id,
                )
                continue
            if version["source_id"] != source_id or version["version_id"] != version_id:
                self._record_rehydration_event(
                    "source_rehydration_skipped",
                    source_id=source_id,
                    version_id=version_id,
                    reason="version_identity_mismatch",
                    correlation_id=correlation_id,
                )
                continue

            source_url = source.get("url")
            if (
                not self._valid_http_url(source_url)
                or not self._valid_http_url(version["url"])
                or version["url"] != source_url
            ):
                self._record_rehydration_event(
                    "source_rehydration_skipped",
                    source_id=source_id,
                    version_id=version_id,
                    reason="invalid_or_mismatched_url",
                    correlation_id=correlation_id,
                )
                continue

            computed_fingerprint = hashlib.sha256(version["content"].encode("utf-8")).hexdigest()
            if (
                version["fingerprint"] != computed_fingerprint
                or source.get("hash_current") != computed_fingerprint
            ):
                self._record_rehydration_event(
                    "source_rehydration_skipped",
                    source_id=source_id,
                    version_id=version_id,
                    reason="fingerprint_mismatch",
                    correlation_id=correlation_id,
                )
                continue

            try:
                self.upsert_refreshed_section(
                    source_key=source.get("target_source") or source_id,
                    section_title=source.get("target_section_title") or "Actualizacion periodica",
                    section_content=version["content"],
                    refresh_section_id=source_id,
                    version_id=version_id,
                    source_url=source_url,
                    aliases=self._source_aliases(source),
                    rebuild_flat_documents=False,
                )
            except Exception as exc:
                self._record_rehydration_event(
                    "source_rehydration_skipped",
                    source_id=source_id,
                    version_id=version_id,
                    reason=f"apply_failed:{type(exc).__name__}",
                    correlation_id=correlation_id,
                )
                continue

            self._record_rehydration_event(
                "source_rehydrated",
                source_id=source_id,
                version_id=version_id,
                reason="active_version_loaded",
                correlation_id=correlation_id,
            )

    def _initialize_semantic_search(self):
        """Initialize semantic search if available"""
        if not SEMANTIC_SEARCH_AVAILABLE:
            print("[RAG] Using keyword search mode")
            return

        try:
            print("[RAG] Initializing semantic search engine...")
            self.semantic_engine = SemanticSearchEngine()
            if self.semantic_engine._initialized:
                try:
                    # Flatten documents for embedding
                    self._flatten_documents()
                    # Build the index
                    if self.semantic_engine.build_index(self.flat_documents):
                        self._use_semantic = True
                        print("[RAG] Semantic search mode activated")
                except Exception as e:
                    print(f"[RAG] Error building semantic index: {e}")
                    self._use_semantic = False
            else:
                print("[RAG] Semantic engine not initialized, using keyword fallback")
                self._use_semantic = False
        except Exception as e:
            print(f"[RAG] Error during semantic initialization: {e}")
            self._use_semantic = False
        except BaseException as e:
            print(f"[RAG] Unexpected error during semantic initialization: {type(e).__name__}: {e}")
            self._use_semantic = False

    def _flatten_documents(self):
        """Flatten nested document structure for embedding"""
        self.flat_documents = []
        for source_name, doc in self.documents.items():
            for section in doc.get('sections', []):
                if section.get('is_active') is False:
                    continue
                self.flat_documents.append({
                    'source': source_name,
                    'source_url': doc.get('url'),
                    'aliases': list(doc.get('aliases', []) or []),
                    'title': section.get('title'),
                    'content': section.get('content', '').strip(),
                    'chunk_id': section.get('chunk_id'),
                    'version_id': section.get('version_id'),
                })
        print(f"[RAG] Flattened {len(self.flat_documents)} document sections")

    def _initialize_documents(self):
        """Inicializar biblioteca de documentos oficiales"""

        # КубГУ - Información institucional
        self.documents['КубГУ'] = {
            'name': 'Кубанский государственный университет',
            'url': 'https://kubsu.ru',
            'sections': [
                {
                    'title': 'Приём иностранных студентов',
                    'content': '''
                    Кубанский государственный университет приветствует студентов со всего мира.

                    ПРОЦЕДУРА ПРИЁМА:
                    1. Подайте документы через портал вузов (https://cabinet.rt.asurso.ru)
                    2. Получите письмо-приглашение
                    3. Подготовьте документы для визы
                    4. Зарегистрируйтесь в МФЦ или МВД

                    ПОЛЕЗНАЯ ИНФОРМАЦИЯ:
                    - Учебный год: сентябрь - май
                    - Общежитие: доступно для иностранных студентов
                    - Стипендия: возможна для отличников
                    - Медицинское страхование: обязательно
                    '''
                },
                {
                    'title': 'Общежитие и проживание',
                    'content': '''
                    УСЛОВИЯ ПРОЖИВАНИЯ В ОБЩЕЖИТИИ:

                    Комнаты: 2-3 человека на комнату
                    Условия: Кровать, шкаф, письменный стол, стул
                    Коммунальные услуги: Включены в цену
                    Комендантский час: 23:00-6:00 (выходные: 24:00-8:00)

                    СТОИМОСТЬ:
                    - Стандартная комната: ~200-300 рублей/месяц
                    - Общежитие рядом с кампусом: 15 минут в автобусе

                    КОНТАКТ:
                    Администрация общежития: +7-918-XXXXXXX
                    email: dormitory@kubsu.ru
                    '''
                },
                {
                    'title': 'Академическая информация',
                    'content': '''
                    СТРУКТУРА КУРSOS:
                    - Бакалавриат: 4 года
                    - Магистратура: 2 года
                    - Аспирантура: 3 года

                    ЯЗЫК ОБУЧЕНИЯ: Русский
                    ТРЕБОВАНИЯ: ТРКИ B1 для бакалавриата, B2 для магистратуры

                    ЭКЗАМЕНЫ И ОЦЕНКИ:
                    - Экзаменационная сессия: май-июнь
                    - Шкала оценок: 5 (отлично), 4 (хорошо), 3 (удовлетворительно)
                    - Минимальная оценка для прохождения: 3
                    '''
                },
                {
                    'title': 'Расположение и контактная информация КубГУ',
                    'content': '''
                    КУБАНСКИЙ ГОСУДАРСТВЕННЫЙ УНИВЕРСИТЕТ

                    📍 ОСНОВНОЙ КАМПУС:
                    Город: Краснодар
                    Регион: Краснодарский край, Россия
                    Адрес: ул. Ставропольская, 149, Краснодар, 350040
                    Телефон: +7-861-219-91-01
                    Email: info@kubsu.ru
                    Веб-сайт: https://kubsu.ru

                    📍 ФИЛИАЛЫ:
                    - Армавир (Филиал КубГУ в Армавире)
                    - Геленджик (Черноморское побережье)
                    - Сочи (Филиал КубГУ в Сочи)

                    🚀 КАК ДОБРАТЬСЯ:
                    Аэропорт Краснодара: 25 км от основного кампуса
                    Время в пути: 30-40 минут на такси
                    Общественный транспорт: автобусы 1, 15, 23, 43
                    Железнодорожный вокзал: 5 км от кампуса

                    ⏰ ВРЕМЯ РАБОТЫ:
                    - Понедельник-пятница: 08:00-20:00
                    - Суббота: 09:00-15:00
                    - Воскресенье: Закрыто

                    📞 КОНТАКТЫ ДЛЯ ИНОСТРАНЦЕВ:
                    Отдел международного сотрудничества: +7-861-XXX-XXXX
                    Email иностранных студентов: international@kubsu.ru
                    Офис приема: Главное здание, 3 этаж
                    '''
                },
                {
                    'title': 'Matrícula y costos académicos',
                    'content': '''
                    COSTOS DE MATRÍCULA EN KUBGU

                    MATRÍCULA ANUAL PARA ESTUDIANTES INTERNACIONALES:

                    PROGRAMAS EN RUSO (MÁS ECONÓMICOS):
                    - Baccalaureate: 120,000-180,000 RUB/año (~$1,400-$2,200 USD)
                    - Magister: 140,000-200,000 RUB/año (~$1,700-$2,400 USD)
                    - PhD/Aspirantura: 180,000-250,000 RUB/año (~$2,200-$3,000 USD)

                    PROGRAMAS EN INGLÉS (OPCIONALES):
                    - English-taught programs: 180,000-250,000 RUB/año (~$2,200-$3,000 USD)

                    COSTOS ADICIONALES:
                    - Cuota de registro: 5,000 RUB (única vez)
                    - Seguro médico: 6,000-8,000 RUB/año (obligatorio)
                    - Documentos de visa: 0-3,000 RUB (variable)
                    - Alojamiento en residencia: 200-400 RUB/mes (~$2.50-5 USD)

                    DESCUENTOS DISPONIBLES:
                    - Excelencia académica: hasta 50% de descuento
                    - Becas parciales: 25-75% según mérito
                    - Becas del gobierno ruso: para países específicos

                    PROGRAMAS DE PAGO:
                    - Pago semestral: disponible
                    - Pago completo por anticipado: 10% de descuento
                    - Planes de pago flexibles: consultar con admisiones

                    CALENDARIO FINANCIERO:
                    - Plazo de pago: antes del 1 de septiembre
                    - Reembolso por cancelación: 50% si se cancela 30 días antes
                    - Prórroga: disponible pagando arancel administrativo

                    CONTACTO FINANCIERO:
                    Departamento de finanzas: +7-861-219-91-03
                    Email: payments@kubsu.ru
                    Horario: Lun-Vie 9:00-17:00
                    '''
                }
            ]
        }

        # МВД РФ - Информация миграционная
        self.documents['МВД РФ'] = {
            'name': 'Министерство внутренних дел Российской Федерации',
            'url': 'https://мвд.рф',
            'sections': [
                {
                    'title': 'Регистрация по месту пребывания',
                    'content': '''
                    РЕГИСТРАЦИЯ ДЛЯ ИНОСТРАНЦЕВ:

                    ОБЯЗАННОСТЬ: Уведомление о прибытии подает принимающая сторона (лицо, предоставившее жилье).

                    СРОКИ: В течение 7 рабочих дней со дня прибытия в место пребывания

                    ДОКУМЕНТЫ:
                    1. Паспорт
                    2. Виза (при наличии)
                    3. Миграционная карта (выдана при входе)
                    4. Договор найма или справка о проживании от общежития

                    МЕСТА РЕГИСТРАЦИИ:
                    - Подразделение МВД по вопросам миграции
                    - Многофункциональный центр (МФЦ)
                    '''
                },
                {
                    'title': 'Типы виз',
                    'content': '''
                    ВИЗА СТУДЕНТА:
                    - Срок действия: 1 год (с возможностью продления)
                    - Причина: Обучение в образовательном учреждении
                    - Назначение: D (долгосрочная виза)

                    ТРЕБОВАНИЯ:
                    - Письмо-приглашение от вуза
                    - Медицинская справка (HIV, туберкулёз)
                    - Финансовые гарантии
                    - Страховка (медицинская или туристическая)

                    ПРОДЛЕНИЕ ВИЗЫ:
                    - Подайте документы за 1 месяц до истечения
                    - Место: МФЦ или УФМС
                    - Время обработки: 5-7 дней
                    '''
                },
                {
                    'title': 'Права и обязанности',
                    'content': '''
                    ПРАВА ИНОСТРАННОГО СТУДЕНТА:
                    - Работа до 20 часов в неделю во время учёбы
                    - Полный рабочий день в период каникул
                    - Соцстраховка при формальной работе

                    ОБЯЗАННОСТИ:
                    - Сохранять регистрацию (актуальность)
                    - Иметь медицинскую страховку
                    - Не нарушать визовый режим
                    - Придерживаться законов РФ
                    '''
                }
            ]
        }

        # МФЦ - Услуги административные
        self.documents['МФЦ'] = {
            'name': 'Многофункциональный центр предоставления государственных услуг',
            'url': 'https://mfc.krasnodar.ru',
            'sections': [
                {
                    'title': 'Регистрация иностранцев',
                    'content': '''
                    УСЛУГА: Постановка иностранного гражданина на миграционный учёт

                    ДОКУМЕНТЫ:
                    - Паспорт (оригинал и копия)
                    - Виза (копия)
                    - Миграционная карта
                    - Справка о месте проживания (от хозяина жилья или вуза)

                    СРОКИ: 3-5 рабочих дней
                    СТОИМОСТЬ: Бесплатно (для студентов)
                    ВРЕМЯ РАБОТЫ: Пн-Пт 8:00-20:00, Сб 8:00-13:00

                    АДРЕС В КРАСНОДАРЕ:
                    ул. Красная, 1
                    Тел: +7-861-XXXXXXX
                    '''
                },
                {
                    'title': 'Полиса ОМС (медицинское страхование)',
                    'content': '''
                    УСЛУГА: Получение полиса обязательного медицинского страхования

                    ДОКУМЕНТЫ:
                    - Паспорт (копия)
                    - СНИЛС (если есть)
                    - Справка о регистрации

                    СРОКИ: 1 день
                    СТОИМОСТЬ: Бесплатно

                    ПОЛЕЗНАЯ ИНФОРМАЦИЯ:
                    - С полисом ОМС получаете доступ ко всем медицинским услугам
                    - Действителен по всей России
                    - Рекомендуется оформить в первую неделю
                    '''
                },
                {
                    'title': 'Справки и свидетельства',
                    'content': '''
                    ДОСТУПНЫЕ СПРАВКИ:
                    - О месте жительства / пребывания
                    - О составе семьи
                    - Справка о судимости (для личного дела)
                    - Выписки из реестра

                    ВРЕМЯ ОБРАБОТКИ: 1-5 рабочих дней
                    СТОИМОСТЬ: Различная (обычно 100-500 руб.)
                    '''
                }
            ]
        }

        # Госуслуги - Электронные услуги
        self.documents['Госуслуги'] = {
            'name': 'Портал государственных услуг Российской Федерации',
            'url': 'https://www.gosuslugi.ru',
            'sections': [
                {
                    'title': 'Регистрация на портале для иностранцев',
                    'content': '''
                    ЛИЧНЫЙ КАБИНЕТ:
                    Иностранные граждане могут зарегистрироваться и получить доступ к услугам

                    УСЛУГИ ДЛЯ ИНОСТРАНЦЕВ:
                    - Запись на приём в органы миграции
                    - Проверка статуса документов
                    - Получение справок в электронном виде

                    ТРЕБОВАНИЯ ДЛЯ РЕГИСТРАЦИИ:
                    - Email или номер телефона
                    - ФИО и дата рождения
                    - Корректная информация о проживании
                    '''
                },
                {
                    'title': 'Электронная запись на приём',
                    'content': '''
                    ЗАПИСЬ К СПЕЦИАЛИСТАМ:
                    - МВД (миграционная служба)
                    - МФЦ (государственные услуги)
                    - Медицинские учреждения

                    ПРЕИМУЩЕСТВА:
                    - Экономия времени в очереди
                    - Указанный день и время
                    - Отсутствие волнений о доступности

                    КАК ЗАПИСАТЬСЯ:
                    1. Войдите на портал Госуслуги
                    2. Найдите нужную услугу
                    3. Нажмите "Записаться"
                    4. Выберите удобное время
                    5. Подтвердите запись
                    '''
                },
                {
                    'title': 'Тип визы Student visa Тип студенческой визы',
                    'content': '''
                    ВИЗА ДЛЯ СТУДЕНТА в Россию:
                    - Срок действия: зависит от программы обучения
                    - Цель: обучение в вузе
                    - Требуется приглашение от вуза
                    - Оформляется в консульстве РФ

                    ДОКУМЕНТЫ:
                    1. Паспорт (действителен мин. 18 месяцев)
                    2. Приглашение от КубГУ
                    3. Анкета визовая
                    4. Фото 3х4 см
                    5. Справка о несудимости
                    '''
                }
            ]
        }

        # FAQs - Часто задаваемые вопросы
        self.documents['FAQ'] = {
            'name': 'Часто Задаваемые Вопросы для иностранных студентов',
            'url': 'https://kubsu.ru/faq',
            'sections': [
                {
                    'title': '¿Dónde está el MFC? Где находится МФЦ?',
                    'content': '''
                    МФЦ находится в центре города Краснодара.

                    Адреса МФЦ в Краснодаре:
                    - Главный офис: ул. Красная, д. 176, корп. 1
                    - Филиал: ул. Кубанская, д. 45
                    - Филиал: пр. Карла Маркса, д. 77

                    Время работы: ПН-ПТ 08:00-19:00, СБ 09:00-13:00
                    Телефон: +7-861-262-0000
                    '''
                },
                {
                    'title': '¿Cómo me registro? Как пройти регистрацию?',
                    'content': '''
                    ПРОЦЕСС РЕГИСТРАЦИИ:
                    1. Приход в МФЦ с документами
                    2. Получение номера в электроную очередь
                    3. Ожидание вызова оператора
                    4. Подача документов оператору
                    5. Получение расписки
                    6. Ожидание результата (обычно 3-5 дней)

                    ВАЖНО: Не откладывайте регистрацию!
                    Штраф за опоздание: 5000-7000 рублей
                    '''
                },
                {
                    'title': '¿Información sobre dormitorio? Информация о общежитии',
                    'content': '''
                    ОБЩЕЖИТИЕ ДЛЯ ИНОСТРАННЫХ СТУДЕНТОВ:

                    УСЛОВИЯ:
                    - 2-3 человека на комнату
                    - Кровать, шкаф, письменный стол
                    - Общие кухня и ванная
                    - Интернет включен

                    СТОИМОСТЬ: 150-300 рублей в месяц
                    ЗАЯВКА: Отправить эл. письмо на dormitory@kubsu.ru

                    КОМЕНДАНТСКИЙ ЧАС:
                    - Будни: 23:00-07:00
                    - Выходные: 24:00-08:00
                    '''
                },
                {
                    'title': '¿Cómo conseguir póliza médica? Как получить медицинский полис?',
                    'content': '''
                    МЕДИЦИНСКОЕ СТРАХОВАНИЕ ОБЯЗАТЕЛЬНО:

                    ПРОЦЕСС:
                    1. Обратитесь в страховую компанию МФЦ
                    2. Предоставьте документы
                    3. Оплатите полис (5000-8000 руб/год)
                    4. Получите полис ОМС

                    ПОЛИС ДЕЙСТВИТЕЛЕН:
                    - В любой государственной клинике
                    - В частных учреждениях по договору
                    - Включает: консультации, анализы, лечение
                    '''
                },
                {
                    'title': '¿Qué nivel de ruso necesito? Какой уровень русского языка нужен?',
                    'content': '''
                    ТРЕБОВАНИЯ ПО РУССКОМУ ЯЗЫКУ:

                    БАКАЛАВРИАТ:
                    - Минимум: уровень B1 (сертификат ТРКИ-II)
                    - Рекомендуется: B2 для полноценного обучения

                    МАГИСТРАТУРА:
                    - Минимум: B2

                    ПОДГОТОВИТЕЛЬНЫЙ КУРС:
                    - Доступен при КубГУ
                    - Интенсив: 3-6 месяцев
                    - Стоимость: 50000-100000 руб
                    '''
                }
            ]
        }

        # ГУВМ МВД - Migración detallada (bilingüe RU/ES)
        self.documents['ГУВМ МВД'] = {
            'name': 'Главное управление по вопросам миграции МВД России',
            'url': 'https://мвд.рф/mvd/structure1/Glavnie_upravlenija/guvm',
            'sections': [
                {
                    'title': 'Миграционная карта / Tarjeta de migración',
                    'content': '''
                    МИГРАЦИОННАЯ КАРТА / TARJETA DE MIGRACIÓN

                    La tarjeta de migración (миграционная карта) se entrega gratis al cruzar
                    la frontera de Rusia. Es un documento obligatorio.

                    IMPORTANTE / ВАЖНО:
                    - Consérvala hasta salir del país / Храните до выезда
                    - Indica el motivo de entrada: "учёба" (estudios) / Цель въезда: учёба
                    - Si la pierdes, acude al ГУВМ МВД en 3 días / При потере обратитесь в течение 3 дней
                    - Es necesaria para el registro migratorio / Нужна для миграционного учёта

                    Multa por pérdida / Штраф за утерю: 2000-5000 руб.
                    '''
                },
                {
                    'title': 'Продление визы / Prórroga de la visa de estudiante',
                    'content': '''
                    PRÓRROGA DE LA VISA / ПРОДЛЕНИЕ ВИЗЫ

                    La visa de estudiante se prorroga cada año a través de la universidad.

                    PROCESO / ПРОЦЕСС:
                    1. La oficina internacional de KubGU prepara los documentos / Международный отдел готовит документы
                    2. Presenta la solicitud 20 días antes del vencimiento / Подать заявление за 20 дней до окончания
                    3. Paga la tasa estatal / Оплатить госпошлину: 1600 руб.
                    4. Espera la resolución del ГУВМ МВД / Ожидать решение: 20 дней

                    DOCUMENTOS / ДОКУМЕНТЫ:
                    - Pasaporte y visa / Паспорт и виза
                    - Carta de la universidad / Ходатайство вуза
                    - Tarjeta de migración / Миграционная карта
                    - Registro vigente / Действующая регистрация
                    '''
                },
                {
                    'title': 'Патент и разрешение на работу / Permiso de trabajo',
                    'content': '''
                    TRABAJO PARA ESTUDIANTES EXTRANJEROS / РАБОТА ДЛЯ ИНОСТРАННЫХ СТУДЕНТОВ

                    Los estudiantes de tiempo completo pueden trabajar SIN patente ni permiso
                    especial si trabajan en su universidad o durante las vacaciones.
                    Студенты-очники могут работать без патента в своём вузе или на каникулах.

                    REGLAS / ПРАВИЛА:
                    - Trabajo compatible con estudios / Работа совместимая с учёбой
                    - Contrato laboral oficial / Официальный трудовой договор
                    - Necesitas ИНН y СНИЛС / Нужны ИНН и СНИЛС
                    - Al terminar/abandonar estudios el permiso se cancela / При отчислении разрешение аннулируется
                    '''
                }
            ]
        }

        # Здравоохранение - Salud y sanidad
        self.documents['Здравоохранение'] = {
            'name': 'Система здравоохранения России / Sistema de salud',
            'url': 'https://www.rospotrebnadzor.ru',
            'sections': [
                {
                    'title': 'Медицинский осмотр / Examen médico obligatorio',
                    'content': '''
                    EXAMEN MÉDICO OBLIGATORIO / ОБЯЗАТЕЛЬНЫЙ МЕДОСМОТР

                    Los estudiantes extranjeros deben pasar un examen médico en los primeros
                    90 días. Иностранные студенты проходят медосмотр в первые 90 дней.

                    PRUEBAS / ОБСЛЕДОВАНИЯ:
                    - VIH / ВИЧ
                    - Tuberculosis (fluorografía) / Туберкулёз (флюорография)
                    - Lepra y otras enfermedades infecciosas / Проказа и инфекции
                    - Adicción a drogas / Наркозависимость

                    DÓNDE / ГДЕ: Centro médico autorizado / Уполномоченный медцентр
                    COSTO / СТОИМОСТЬ: 5000-9000 руб.
                    RESULTADO / РЕЗУЛЬТАТ: Certificado médico / Медицинское заключение
                    '''
                },
                {
                    'title': 'Поликлиника и врач / Policlínica y médico',
                    'content': '''
                    ATENCIÓN MÉDICA / МЕДИЦИНСКАЯ ПОМОЩЬ

                    Con el seguro médico (ОМС/ДМС) puedes acudir a la policlínica.
                    С полисом можно обращаться в поликлинику.

                    CÓMO / КАК:
                    1. Regístrate en la policlínica del distrito / Прикрепиться к поликлинике
                    2. Pide cita con el terapeuta / Записаться к терапевту
                    3. Lleva pasaporte y póliza / Взять паспорт и полис

                    URGENCIAS / СКОРАЯ ПОМОЩЬ: llama al 103 o 112 (gratis) / звоните 103 или 112
                    Farmacia / Аптека: аптека - medicamentos con o sin receta
                    '''
                }
            ]
        }

        # Банк - Servicios bancarios
        self.documents['Банк'] = {
            'name': 'Банковские услуги для студентов / Servicios bancarios',
            'url': 'https://www.sberbank.ru',
            'sections': [
                {
                    'title': 'Открытие счёта / Abrir una cuenta bancaria',
                    'content': '''
                    ABRIR UNA CUENTA BANCARIA / ОТКРЫТИЕ БАНКОВСКОГО СЧЁТА

                    Los estudiantes extranjeros pueden abrir cuenta y tarjeta en bancos rusos
                    (Сбербанк, Тинькофф, ВТБ, Альфа-Банк).

                    DOCUMENTOS / ДОКУМЕНТЫ:
                    - Pasaporte con traducción notarial / Паспорт с нотариальным переводом
                    - Visa y tarjeta de migración / Виза и миграционная карта
                    - Registro migratorio / Миграционная регистрация
                    - ИНН (número de contribuyente) / ИНН
                    - Certificado de estudios de KubGU / Справка из КубГУ

                    TARJETA / КАРТА: Мир (sistema nacional) recomendada para estudiantes.
                    Las tarjetas Visa/Mastercard extranjeras pueden no funcionar en Rusia.
                    Иностранные Visa/Mastercard могут не работать в России.
                    '''
                },
                {
                    'title': 'Оплата и переводы / Pagos y transferencias',
                    'content': '''
                    PAGOS Y TRANSFERENCIAS / ПЛАТЕЖИ И ПЕРЕВОДЫ

                    - Pago por SBP (Система быстрых платежей) con número de teléfono / Оплата по СБП
                    - Aplicación móvil del banco / Мобильное приложение банка
                    - Pago de la residencia y matrícula / Оплата общежития и обучения
                    - Transferencias entre tarjetas Мир / Переводы между картами Мир

                    CONSEJO / СОВЕТ: activa las notificaciones SMS / Подключите SMS-уведомления
                    '''
                }
            ]
        }

        # Документы - SNILS, INN, otros
        self.documents['Документы РФ'] = {
            'name': 'Личные документы в России / Documentos personales',
            'url': 'https://www.nalog.gov.ru',
            'sections': [
                {
                    'title': 'ИНН - número de contribuyente',
                    'content': '''
                    ИНН / NÚMERO DE IDENTIFICACIÓN FISCAL

                    El ИНН (ИНН - идентификационный номер налогоплательщика) es necesario
                    para trabajar y para operaciones bancarias.

                    DÓNDE / ГДЕ: Servicio Fiscal (ФНС) o МФЦ / Налоговая или МФЦ
                    DOCUMENTOS / ДОКУМЕНТЫ: pasaporte + traducción, registro / Паспорт + перевод, регистрация
                    COSTO / СТОИМОСТЬ: gratis / бесплатно
                    PLAZO / СРОК: 5 días hábiles / 5 рабочих дней
                    '''
                },
                {
                    'title': 'СНИЛС - seguro social',
                    'content': '''
                    СНИЛС / NÚMERO DE SEGURO SOCIAL

                    El СНИЛС es el número de la cuenta individual del seguro de pensiones.
                    Necesario para trabajar oficialmente y recibir servicios.

                    DÓNDE / ГДЕ: Фонд пенсионного и социального страхования (СФР) o МФЦ
                    DOCUMENTOS / ДОКУМЕНТЫ: pasaporte + traducción / Паспорт + перевод
                    COSTO / СТОИМОСТЬ: gratis / бесплатно
                    PLAZO / СРОК: 1-5 días / 1-5 дней
                    '''
                }
            ]
        }

        # Транспорт Краснодара - Transporte
        self.documents['Транспорт'] = {
            'name': 'Общественный транспорт Краснодара / Transporte de Krasnodar',
            'url': 'https://transport.krd.ru',
            'sections': [
                {
                    'title': 'Городской транспорт / Transporte urbano',
                    'content': '''
                    TRANSPORTE EN KRASNODAR / ТРАНСПОРТ В КРАСНОДАРЕ

                    TIPOS / ВИДЫ:
                    - Tranvía / Трамвай
                    - Trolebús / Троллейбус
                    - Autobús / Автобус
                    - Marshrutka (minibús) / Маршрутка

                    PAGO / ОПЛАТА:
                    - Tarjeta de transporte "Транспортная карта" / Транспортная карта
                    - Tarjeta bancaria Мир sin contacto / Бесконтактная карта Мир
                    - Efectivo al conductor / Наличные водителю
                    Tarifa aproximada / Стоимость проезда: 35-40 руб.

                    Cómo llegar a KubGU / Как добраться до КубГУ:
                    autobuses / автобусы 1, 15, 23, 43 hasta "ул. Ставропольская".
                    '''
                },
                {
                    'title': 'Такси и каршеринг / Taxi y coche compartido',
                    'content': '''
                    TAXI Y APLICACIONES / ТАКСИ И ПРИЛОЖЕНИЯ

                    - Яндекс Go (Yandex Go) - la más popular / самая популярная
                    - Максим (Maxim)
                    - Ситимобил

                    CONSEJO / СОВЕТ: pide taxi por la aplicación, es más barato y seguro
                    que en la calle. Заказывайте такси через приложение - дешевле и безопаснее.

                    Tren / Поезд: estación Краснодар-1 para viajes a otras ciudades (РЖД).
                    '''
                }
            ]
        }

        # Мобильная связь - SIM y comunicaciones
        self.documents['Мобильная связь'] = {
            'name': 'Мобильная связь и интернет / Telefonía móvil',
            'url': 'https://www.mts.ru',
            'sections': [
                {
                    'title': 'SIM-карта / Comprar una tarjeta SIM',
                    'content': '''
                    TARJETA SIM RUSA / РОССИЙСКАЯ SIM-КАРТА

                    Operadores principales / Основные операторы:
                    - МТС (MTS) - la mayor cobertura / крупнейшее покрытие - mts.ru
                    - МегаФон (MegaFon) - buen internet móvil / хороший мобильный интернет - megafon.ru
                    - Билайн (Beeline) - beeline.ru
                    - Tele2 - tarifas económicas / выгодные тарифы - tele2.ru
                    - Yota - datos para internet / интернет-тарифы

                    PARA COMPRAR / ДЛЯ ПОКУПКИ:
                    - Pasaporte con traducción notarial / Паспорт с нотариальным переводом
                    - Tarjeta de migración / Миграционная карта
                    - A veces registro migratorio / Иногда миграционная регистрация

                    IMPORTANTE / ВАЖНО:
                    - Registra la SIM a tu nombre en tienda oficial / Оформляйте SIM на своё имя в салоне
                    - No compres SIM en la calle sin registro / Не покупайте SIM без оформления
                    - La necesitas para el banco, Госуслуги y avisos / Нужна для банка, Госуслуг
                    Costo / Стоимость: 300-700 руб. con saldo incluido.
                    Tiendas МТС/МегаФон hay en centros comerciales / Салоны есть в ТЦ.
                    '''
                },
                {
                    'title': 'Тарифы и интернет / Tarifas e internet',
                    'content': '''
                    TARIFAS MÓVILES / МОБИЛЬНЫЕ ТАРИФЫ

                    - Tarifa de estudiante con internet + llamadas / Студенческий тариф
                    - Precio típico / Обычная цена: 400-700 руб./mes
                    - Recarga en la app, cajeros o tiendas / Пополнение в приложении, банкоматах, салонах
                    - eSIM disponible en МТС y МегаФон / eSIM доступна в МТС и МегаФон

                    CONSEJO / СОВЕТ: descarga la app del operador (МТС, МегаФон) para controlar
                    tu saldo y datos. Установите приложение оператора для контроля баланса.
                    '''
                }
            ]
        }

        # Безопасность - Emergencias y seguridad
        self.documents['Безопасность'] = {
            'name': 'Экстренные службы и безопасность / Emergencias',
            'url': 'https://мчс.рф',
            'sections': [
                {
                    'title': 'Телефоны экстренных служб / Números de emergencia',
                    'content': '''
                    NÚMEROS DE EMERGENCIA / ЭКСТРЕННЫЕ ТЕЛЕФОНЫ

                    - 112 - Emergencia general (todos los servicios) / Единый номer
                    - 101 - Bomberos / Пожарная служба
                    - 102 - Policía / Полиция
                    - 103 - Ambulancia / Скорая помощь
                    - 104 - Fuga de gas / Аварийная газовая служба

                    El 112 funciona sin saldo y sin SIM / 112 работает без денег и без SIM.
                    Puedes hablar en inglés en el 112 en muchas regiones.

                    CONSEJO / СОВЕТ: guarda estos números y la dirección de tu residencia
                    en ruso. Сохраните адрес общежития на русском языке.
                    '''
                },
                {
                    'title': 'Потеря документов / Pérdida de documentos',
                    'content': '''
                    PÉRDIDA DE DOCUMENTOS / УТЕРЯ ДОКУМЕНТОВ

                    Si pierdes el pasaporte / При утере паспорта:
                    1. Denuncia en la policía (102) / Заявить в полицию
                    2. Contacta tu consulado / Обратиться в консульство
                    3. Informa a la oficina internacional de KubGU / Сообщить в международный отдел

                    Si pierdes visa/tarjeta de migración / При утере визы или миграционной карты:
                    acude al ГУВМ МВД en 3 días / обратитесь в ГУВМ МВД в течение 3 дней.
                    '''
                }
            ]
        }

        # Стипендии - Becas y finanzas
        self.documents['Стипендии'] = {
            'name': 'Стипендии и финансовая поддержка / Becas',
            'url': 'https://kubsu.ru',
            'sections': [
                {
                    'title': 'Виды стипендий / Tipos de becas',
                    'content': '''
                    BECAS PARA ESTUDIANTES / СТИПЕНДИИ ДЛЯ СТУДЕНТОВ

                    - Beca del gobierno ruso (cuota estatal) / Стипендия по квоте Правительства РФ
                    - Beca académica por buenas notas / Академическая стипендия за успеваемость
                    - Beca social / Социальная стипендия

                    CUOTA ESTATAL / ГОСУДАРСТВЕННАЯ КВОТА (Rossotrudnichestvo):
                    - Matrícula gratuita / Бесплатное обучение
                    - Beca mensual / Ежемесячная стипендия
                    - Plaza en residencia / Место в общежитии
                    Solicitud / Заявка: education-in-russia.com (Отбор)
                    '''
                }
            ]
        }

        # Адаптация - Adaptación cultural
        self.documents['Адаптация'] = {
            'name': 'Культурная адаптация / Adaptación cultural',
            'url': 'https://kubsu.ru',
            'sections': [
                {
                    'title': 'Советы по адаптации / Consejos de adaptación',
                    'content': '''
                    ADAPTACIÓN CULTURAL / КУЛЬТУРНАЯ АДАПТАЦИЯ

                    - Aprende ruso básico cuanto antes / Учите базовый русский как можно раньше
                    - El clima de Krasnodar es templado, inviernos suaves / Климат Краснодара мягкий
                    - Horario de tiendas: normalmente 9:00-21:00 / Магазины работают 9:00-21:00
                    - Supermercados: Магнит, Пятёрочка, Лента / Супермаркеты
                    - Usa Яндекс Карты y 2ГИС para orientarte / Используйте Яндекс Карты и 2ГИС

                    ASOCIACIÓN DE ESTUDIANTES EXTRANJEROS / АССОЦИАЦИЯ ИНОСТРАННЫХ СТУДЕНТОВ:
                    KubGU tiene un club internacional que organiza eventos y apoyo.
                    В КубГУ есть международный клуб - мероприятия и поддержка.
                    Contacto / Контакт: international@kubsu.ru
                    '''
                },
                {
                    'title': 'Праздники и традиции / Fiestas y tradiciones',
                    'content': '''
                    FIESTAS PRINCIPALES / ОСНОВНЫЕ ПРАЗДНИКИ

                    - Año Nuevo (31 dic - 8 ene) - la fiesta más importante / Новый год
                    - Día del Defensor de la Patria (23 feb) / День защитника Отечества
                    - Día Internacional de la Mujer (8 mar) / Международный женский день
                    - Día de la Victoria (9 may) / День Победы
                    - Día de Rusia (12 jun) / День России

                    En estos días muchas oficinas cierran / В праздники учреждения не работают.
                    Planifica trámites con antelación / Планируйте документы заранее.
                    '''
                }
            ]
        }

        # Языковая подготовка - TRKI / idioma ruso
        self.documents['Русский язык'] = {
            'name': 'Русский язык и ТРКИ / Idioma ruso y certificación',
            'url': 'https://kubsu.ru',
            'sections': [
                {
                    'title': 'Сертификат ТРКИ / Certificado TRKI',
                    'content': '''
                    CERTIFICADO TRKI / СЕРТИФИКАТ ТРКИ

                    El ТРКИ (Тест по русскому языку как иностранному) certifica tu nivel
                    de ruso, equivalente al MCER.

                    NIVELES / УРОВНИ:
                    - ТРКИ-I = B1 (mínimo para grado / минимум для бакалавриата)
                    - ТРКИ-II = B2 (máster / магистратура)
                    - ТРКИ-III = C1

                    Preparación / Подготовка: curso preparatorio de KubGU (3-6 meses).
                    Подготовительный факультет КубГУ.
                    Costo del examen / Стоимость экзамена: aproximadamente 3000-6000 руб.
                    '''
                },
                {
                    'title': 'Exámenes de idiomas internacionales / Международные экзамены',
                    'content': '''
                    EXÁMENES DE CERTIFICACIÓN DE IDIOMAS ACEPTADOS EN KUBGU

                    PARA INGLÉS / ДЛЯ АНГЛИЙСКОГО:
                    - TOEFL iBT: Puntuación mínima 72-80 (según programa)
                    - IELTS: Puntuación mínima 5.5-6.5 (según programa)
                    - Ubicación exámenes: Cambridge English Centres en Krasnodár
                    - Costo: $200-250 USD
                    - Sitio: www.ets.org/toefl, www.ielts.org

                    PARA ESPAÑOL / ДЛЯ ИСПАНСКОГО:
                    - DELE (Diplomas de Español como Lengua Extranjera): niveles A1-C2
                    - Instituto Cervantes
                    - Costo: €150-300 EUR
                    - Sitio: www.cervantes.es/examenes

                    PARA FRANCÉS / ДЛЯ ФРАНЦУЗСКОГО:
                    - DELF / DALF: niveles A1-B2 / C1-C2
                    - Alliance Française
                    - Costo: €150-250 EUR

                    ¿DEBO PRESENTAR ESTOS EXÁMENES? / НУЖНО ЛИ СДАВАТЬ?
                    - Los programas en inglés de KubGU aceptan TOEFL o IELTS (B1 mínimo)
                    - Algunos cursos de tercer idioma requieren certificación
                    - Consulta el programa específico: admissions@kubsu.ru
                    - Para la mayoría de estudiantes hispanohablantes, el ТРКИ ruso es suficiente
                    - El ТРКИ es más importante que cualquier otro idioma
                    '''
                }
            ]
        }

        # Жильё - Vivienda (alquiler privado)
        self.documents['Жильё'] = {
            'name': 'Аренда жилья / Alquiler de vivienda',
            'url': 'https://kubsu.ru',
            'sections': [
                {
                    'title': 'Аренда квартиры / Alquilar un apartamento',
                    'content': '''
                    ALQUILER PRIVADO / АРЕНДА КВАРТИРЫ

                    Si no vives en la residencia, puedes alquilar un apartamento.
                    Если не живёте в общежитии, можно снять квартиру.

                    PLATAFORMAS / ПЛОЩАДКИ: Авито, Циан, Домклик.

                    IMPORTANTE / ВАЖНО:
                    - Firma un contrato de alquiler / Заключите договор аренды
                    - El propietario debe registrarte (миграционный учёт) / Собственник обязан оформить регистрацию
                    - Sin registro tendrás problemas legales / Без регистрации - проблемы с законом
                    - Precio en Krasnodar / Цена в Краснодаре: 15000-30000 руб./mes por 1 habitación

                    CONSEJO / СОВЕТ: desconfía de precios muy bajos / Остерегайтесь слишком низких цен.
                    '''
                }
            ]
        }

        # Питание - Comida y comedores
        self.documents['Питание'] = {
            'name': 'Питание для студентов / Alimentación',
            'url': 'https://kubsu.ru',
            'sections': [
                {
                    'title': 'Столовая и кафе / Comedor y cafeterías',
                    'content': '''
                    ALIMENTACIÓN / ПИТАНИЕ

                    - Comedor universitario (столовая) - económico / Университетская столовая - недорого
                    - Menú del día 150-250 руб. / Комплексный обед 150-250 руб.
                    - Cafeterías en el campus / Кафе на кампусе

                    COMPRAS / ПОКУПКИ:
                    - Supermercados: Магнит, Пятёрочка, Лента, Ашан
                    - Mercados locales de frutas y verduras / Рынки: фрукты и овощи

                    COMIDA HALAL / ХАЛЯЛЬ: hay tiendas y cafés halal en Krasnodar.
                    В Краснодаре есть халяльные магазины и кафе.
                    '''
                }
            ]
        }

        # Документы - Documentación oficial y traducciones
        self.documents['Документы'] = {
            'name': 'Документы и переводы / Documentos oficiales y traducciones',
            'url': 'https://мвд.рф',
            'sections': [
                {
                    'title': 'Трудовая книжка и документы / Documentos legales',
                    'content': '''
                    DOCUMENTACIÓN OFICIAL PARA ESTUDIANTES EXTRANJEROS

                    DOCUMENTOS OBLIGATORIOS / ДОКУМЕНТЫ, ТРЕБУЕМЫЕ ПРИ ПОСТУПЛЕНИИ:
                    1. Pasaporte (válido por lo menos 18 meses) / Паспорт
                    2. Diploma o certificado de educación anterior / Аттестат о среднем образовании
                    3. Expediente académico / Académicos transcripts
                    4. Carta de recomendación (opcional) / Рекомендательное письмо
                    5. Certificado médico (HIV negativo, tuberculosis negativo) / Медицинская справка

                    TRADUCCIÓN OFICIAL DE DOCUMENTOS / ПИСЬМЕННЫЙ ПЕРЕВОД:
                    - OBLIGATORIA para todos los documentos extranjeros / Обязателен для иностранных документов
                    - Debe ser certificada por traductor notarial / Должен быть нотариально заверен
                    - Costo: aproximadamente 300-500 руб. por página / Стоимость: 300-500 руб. за страницу
                    - Tiempo: 3-5 días hábiles / Время: 3-5 рабочих дня

                    APOSTILLA / АПОСТИЛЬ:
                    - Necesaria para documentos de fuera de Rusia / Требуется для зарубежных документов
                    - Certificación internacional de autenticidad / Международный сертификат подлинности
                    - Emitida por autoridades competentes del país de origen / Выдана компетентными органами
                    - Solicitarla en: Ministerio de Educación, Rectoría, u oficinas consulares
                    - Contacto en España: Ministerio de Educación, embajadas españolas
                    '''
                },
                {
                    'title': 'Lugares para traducción notarial / Dónde traducir documentos',
                    'content': '''
                    TRADUCCIÓN CERTIFICADA EN KRASNODÁR / НОТАРИУС В КРАСНОДАРЕ

                    OPCIONES / ВАРИАНТЫ:
                    1. Notaría pública (нотариус) - Krasnodár tiene muchas
                       Dirección: busca en Google "нотариус Краснодар"
                       Costo: ~300-500 руб./página
                       Tiempo: 3-5 días

                    2. Despachos de traducción especializados / Бюро переводов
                       Búsqueda: Google "бюро переводов краснодар нотариально заверенный перевод"
                       Servicios: traducción + certificación
                       Costo: 500-1000 руб./página
                       Tiempo: 1-2 días

                    3. Centro de Servicios Migratorios (МФЦ)
                       Algunos МФЦ ofrecen traducción certificada
                       Contacto: +7-861-2XX-XX-XX
                       Solicita: "нотариально заверенный перевод документов"

                    DOCUMENTOS QUE NECESITAN TRADUCCIÓN / ДОКУМЕНТЫ, ТРЕБУЮЩИЕ ПЕРЕВОДА:
                    ✓ Diploma/título académico / Диплом
                    ✓ Certificado de estudios / Аттестат
                    ✓ Expediente académico / Ведомость оценок
                    ✓ Certificado de nacimiento / Свидетельство о рождении
                    ✓ Pasaporte (solo en casos especiales) / Паспорт (при необходимости)

                    CONSEJO IMPORTANTE / ВАЖНЫЙ СОВЕТ:
                    Traduce los documentos ANTES de venir a Rusia (en tu país).
                    Привезите переводы ЖЕ с собой - это экономит время и деньги.
                    '''
                },
                {
                    'title': 'СНИЛС и ИНН / Números de identificación fiscal',
                    'content': '''
                    СНИЛС (Страховой номер индивидуального лицевого счета)
                    = Social Security Number / Número de seguro social

                    ПОЛУЧЕНИЕ / CÓMO OBTENER:
                    - Lugar: Офис ПФР (Fondo de Pensiones Ruso) o МФЦ
                    - Documentos: Паспорт + миграционная карта
                    - Costo: Gratis / Бесплатно
                    - Tiempo: 1-2 semanas / 1-2 недели

                    ИНН (Идентификационный номер налогоплательщика)
                    = Tax ID Number / Número de contribuyente

                    OBTENCIÓN / PARA QUÉ SIRVE:
                    - Necesario para trabajar legalmente / Обязателен для работы
                    - Lugar: Налоговая служба (Oficina de Impuestos) o МФЦ
                    - Documentos: Паспорт + виза + регистрация
                    - Costo: Gratis / Бесплатно
                    - Tiempo: 1-2 semanas / 1-2 недели

                    Ambos se pueden obtener en МФЦ simultáneamente / Оба можно получить в МФЦ одновременно.
                    '''
                }
            ]
        }

        self.documents['КубГУ (иностранные студенты)'] = {
            'name': 'КубГУ (иностранные студенты)',
            'url': 'https://www.kubsu.ru/ru/education/education_of_foreign_citizens',
            'sections': [
                {
                    'title': 'КубГУ: постановка иностранных студентов на миграционный учет',
                    'content': '''
                    ОБЯЗАННОСТЬ: Постановку на учет по месту пребывания выполняет принимающая сторона. Проживающих в общежитии КубГУ ставит на учет университет. Проживающих в съемном жилье ставит на учет лицо, предоставившее жилье.

                    СРОКИ: Принимающая сторона подает уведомление в МВД в течение 7 рабочих дней со дня прибытия. В КубГУ нужно обратиться в первый рабочий день после приезда.

                    КУДА ОБРАЩАТЬСЯ: Департамент по международным связям КубГУ, паспортно-визовый сектор (общежитие №5, кабинеты 114 и 115).

                    ДОКУМЕНТЫ:
                    1. Паспорт и его копия
                    2. Миграционная карта и копия
                    3. Виза (при наличии)
                    4. Медицинское обследование (для проживания в общежитии)

                    ГОСПОШЛИНА: 500 руб. за постановку на учет, 1000 руб. при продлении срока пребывания.

                    ИСКЛЮЧЕНИЯ: Граждане Украины и Беларуси освобождены от постановки на учет в течение 90 дней, Армении, Казахстана и Кыргызстана в течение 30 дней, Таджикистана в течение 15 дней с даты пересечения границы.
                    '''
                }
            ]
        }

    def load_from_json(self, filepath: str = '../data/rag_database.json') -> bool:
        """Load documents from JSON file, overriding hardcoded data"""
        import json
        import os
        
        try:
            # Get absolute path relative to current file
            current_dir = os.path.dirname(os.path.abspath(__file__))
            full_path = os.path.join(current_dir, filepath)
            
            # Check if file exists
            if not os.path.exists(full_path):
                print(f"[RAG] JSON file not found at {full_path}, using hardcoded documents")
                return False
            
            # Load JSON with UTF-8 encoding (CRITICAL for Cyrillic characters on Windows)
            with open(full_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            
            # Override documents with JSON data
            if 'documents' in data:
                print(f"[RAG_DEBUG] JSON 'documents' type: {type(data['documents'])}")
                print(f"[RAG_DEBUG] JSON 'documents' keys: {list(data['documents'].keys()) if isinstance(data['documents'], dict) else 'not a dict'}")
                self.documents = data['documents']
                print(f"[RAG] ✓ Loaded {len(self.documents)} sources from JSON")
                print(f"[RAG_DEBUG] self.documents keys after assignment: {list(self.documents.keys())}")
                # Re-flatten for semantic search
                self._flatten_documents()
                return True
            else:
                print(f"[RAG] JSON format incorrect, missing 'documents' key")
                return False
                
        except json.JSONDecodeError as e:
            print(f"[RAG] JSON parsing error: {e}")
            return False
        except Exception as e:
            print(f"[RAG] Error loading JSON: {e}")
            return False

    def search(self, query: str, source: Optional[str] = None) -> List[Dict]:
        """Search in documents - semantic or keyword based on availability"""

        # Try semantic search first
        if self._use_semantic and self.semantic_engine:
            semantic_results = self.semantic_engine.search(query, top_k=5)
            if semantic_results:
                results = []
                for doc, similarity in semantic_results:
                    results.append({
                        'source': doc['source'],
                        'source_url': doc['source_url'],
                        'title': doc['title'],
                        'content': doc['content'],
                        'relevance': similarity,
                        'search_mode': 'semantic'
                    })
                return results

        # Fallback to keyword search
        return self._keyword_search(query, source)

    def _keyword_search(self, query: str, source: Optional[str] = None) -> List[Dict]:
        """Fallback keyword-based search with synonym expansion"""
        results = []
        query_lower = query.lower()
        query_words = set(re.findall(r"\w+", query_lower, re.UNICODE))

        # Keyword mapping (Spanish/Russian synonyms)
        keyword_mapping = {
            'registro': ['регистрация', 'registro'],
            'mfc': ['мфц', 'mfc'],
            'migracion': ['миграция', 'миграционная', 'миграционной', 'migracion'],
            'visa': ['виза', 'visa'],
            'dormitorio': ['общежитие', 'dormitorio'],
            'vivienda': ['проживание', 'жилье', 'vivienda'],
            'profesor': ['преподаватель', 'profesor'],
            'clase': ['урок', 'занятие', 'clase'],
            'examen': ['экзамен', 'examen'],
            'poliza': ['полис', 'страхование', 'poliza'],
            'medico': ['медицинский', 'врач', 'medico'],
            'pasaporte': ['паспорт', 'pasaporte'],
            'documento': ['документ', 'documento'],
            'correo': ['email', 'электронная почта', 'письмо', 'contacto', 'correo', 'contact', '@'],
            'matricula': ['матриkula', 'матricula', 'приём', 'admisión', 'entrada', 'matricula', 'enrollment', 'admission'],
            'email': ['email', 'электронная', 'почта', 'корреспонденция', 'correo', '@'],
            'estudiante': ['студент', 'estudiante'],
            'rusol': ['русский', 'язык', 'русском'],
            'donde': ['направление', 'адрес', 'локация', 'местоположение', 'расположение', 'ubicacion', 'location', 'where', 'краснодар', 'krasnodar'],
            'como': ['как', 'процесс', 'procedimiento', 'como'],
            'informacion': ['информация', 'info', 'informacion'],
            'gastos': ['стоимость', 'цена', 'gastos'],
            'costo': ['стоимость', 'руб', 'costo'],
            'ubicacion': ['адрес', 'местоположение', 'расположение', 'краснодар', 'krasnodar', 'ubicacion'],
            'localización': ['адрес', 'местоположение', 'расположение', 'локация', 'localizacion'],
            'direcion': ['адрес', 'направление', 'calle', 'улица', 'direccion'],
            'address': ['адрес', 'направление', 'address', 'местоположение'],
            'location': ['местоположение', 'расположение', 'адрес', 'location'],
            'campus': ['кампус', 'campus', 'здание', 'здания'],
            'ciudad': ['город', 'краснодар', 'ciudad'],
            'city': ['город', 'краснодар', 'city'],
            'telefono': ['телефон', 'контакт', 'телефонный', 'telefono'],
            'contacto': ['контакт', 'телефон', 'email', 'contacto'],
            'contact': ['контакт', 'телефон', 'email', 'contact'],
            'kubgu': ['кубгу', 'кубанский', 'университет', 'kubgu'],
            'university': ['университет', 'вуз', 'university', 'кубгу'],
            'транспорт': ['транспорт', 'автобус', 'метро', 'такси', 'transport', 'добраться'],
            'como_llegar': ['как', 'добраться', 'маршрут', 'транспорт', 'llegada']
        }

        # Expand query words with synonyms
        expanded_words = set(query_words)
        for keyword, synonyms in keyword_mapping.items():
            if keyword in query_words:
                expanded_words.update(synonyms)

        # Detect if query is about KubGU location
        query_normalized = query_lower.replace('á', 'a').replace('é', 'e').replace('í', 'i').replace('ó', 'o').replace('ú', 'u')
        is_kubgu_location_query = ('кубгу' in query_lower or 'kubgu' in query_normalized or 'kuban' in query_normalized or 'universidad' in query_normalized) and \
                                 any(word in query_normalized for word in ['donde', 'dónde', 'где', 'ubicacion', 'localizacion', 'ciudad', 'city', 'location', 'raspolozhen', 'adres', 'dirección', 'direccion'])

        # Search in all documents
        for source_name in self.documents.keys():
            doc = self.documents[source_name]
            aliases = [
                alias.lower()
                for alias in doc.get('aliases', [])
                if isinstance(alias, str)
            ]
            alias_words = {
                word
                for alias in aliases
                for word in re.findall(r"\w+", alias, re.UNICODE)
            }

            for section in doc.get('sections', []):
                if section.get('is_active') is False:
                    continue
                title = section.get('title', '').lower()
                content = section.get('content', '').lower()

                # Calculate relevance score
                match_score = 0

                # PRIORITY BOOST: If query is about КубГУ location and section is about location/contacts
                if is_kubgu_location_query and source_name == 'КубГУ' and ('расположение' in title or 'контактная' in title or 'адрес' in title):
                    match_score = 1.0  # Maximum priority for КубГУ location sections
                elif query_words.intersection(alias_words):
                    match_score = 0.9
                elif query_lower in title:
                    match_score = 1.0
                elif query_lower in content:
                    match_score = 0.8
                else:
                    # Word matching
                    matched_words = 0
                    for word in expanded_words:
                        if len(word) > 2:
                            if word in title:
                                matched_words += 3
                            elif word in content:
                                matched_words += 1

                    if matched_words > 0:
                        match_score = min(0.9, matched_words * 0.1)

                # Boost score for КубГУ location sections when searching for КубГУ info
                if source_name == 'КубГУ' and ('расположение' in title or 'контактная' in title) and match_score > 0:
                    match_score = min(1.0, match_score * 1.3)

                if match_score > 0.3:
                    results.append({
                        'source': source_name,
                        'source_url': doc.get('url'),
                        'title': section.get('title'),
                        'content': section.get('content').strip(),
                        'relevance': match_score,
                        'search_mode': 'keyword',
                        'chunk_id': section.get('chunk_id'),
                        'version_id': section.get('version_id'),
                    })

        # Sort by relevance
        results.sort(key=lambda x: x['relevance'], reverse=True)

        # Return top results or fallback info
        if not results:
            results.append({
                'source': 'KubGU',
                'source_url': 'https://kubsu.ru',
                'title': 'Informacion General',
                'content': f'Para mas informacion sobre "{query}", visite https://kubsu.ru o contacte a la administracion',
                'relevance': 0.3,
                'search_mode': 'fallback'
            })

        return results

    def get_source(self, source_name: str) -> Optional[Dict]:
        """Get information from a specific source"""
        return self.documents.get(source_name)

    def list_sources(self) -> List[str]:
        """List all available sources"""
        return list(self.documents.keys())

    def get_all_sections(self, source: str) -> List[Dict]:
        """Get all sections from a source"""
        if source in self.documents:
            return self.documents[source].get('sections', [])
        return []

    def get_search_mode(self) -> str:
        """Return current search mode"""
        return "semantic" if self._use_semantic else "keyword"

    def upsert_refreshed_section(
        self,
        source_key: str,
        section_title: str,
        section_content: str,
        refresh_section_id: str,
        version_id: str,
        source_url: Optional[str] = None,
        aliases: Optional[List[str]] = None,
        rebuild_flat_documents: bool = True,
    ) -> List[str]:
        """Insert/update a refresh-managed section and mark previous version inactive."""
        if source_key not in self.documents:
            self.documents[source_key] = {
                'name': source_key,
                'url': source_url or '',
                'sections': [],
            }

        doc = self.documents[source_key]
        if source_url:
            doc['url'] = source_url
        if aliases is not None:
            doc['aliases'] = list(aliases)

        sections = doc.setdefault('sections', [])
        chunk_id = f"refresh:{refresh_section_id}:{version_id}"
        replacement = {
            'title': section_title,
            'content': section_content,
            'refresh_section_id': refresh_section_id,
            'version_id': version_id,
            'chunk_id': chunk_id,
            'updated_at': datetime.now().isoformat(),
            'is_active': True,
        }

        replaced = False
        for idx, section in enumerate(sections):
            if section.get('refresh_section_id') == refresh_section_id:
                section['is_active'] = False
                section['superseded_by_version'] = version_id
                sections.append(replacement)
                replaced = True
                break

        if not replaced:
            sections.append(replacement)

        if rebuild_flat_documents:
            self._flatten_documents()
        return [chunk_id]


class EnhancedRAGModule:
    """Módulo RAG mejorado con documentos reales, búsqueda semántica y LLM"""

    def __init__(self, use_llm: bool = True, project_root: Optional[Path] = None):
        self.project_root = Path(project_root or Path(__file__).resolve().parent.parent)
        self.document_library = OfficialDocumentLibrary(project_root=self.project_root)
        self.cache = {}
        self.llm = None
        self._use_llm = use_llm
        # Advanced retrieval (bm25/dense/hybrid) is built lazily and only used
        # when settings.retrieval_mode != 'keyword'. Defaults keep legacy behaviour.
        self._retriever = None
        self._adaptive_dense_retriever = None
        self._adaptive_bm25_retriever = None
        self._retrieval_config = self._load_retrieval_config()

        # Initialize LLM if available (lazy - check done on first request)
        if use_llm and LLM_AVAILABLE:
            try:
                self.llm = get_llm_instance()
                # Don't call is_available() here - use lazy initialization on first request
                print("[RAG] LLM module loaded - Will check availability on first request")
            except Exception as e:
                print(f"[RAG] LLM initialization failed: {e}")
                self.llm = None

    def _load_retrieval_config(self) -> Dict:
        """Resolve retrieval/trust settings, tolerant of missing app context."""
        config = {
            "mode": "keyword",
            "dense_model": "paraphrase-multilingual-MiniLM-L12-v2",
            "reranker_model": "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1",
            "rrf_k": 60,
            "top_k": 5,
            "citation_guard": True,  # ✅ ENABLED: Use improved grounding evaluation
            "abstention_threshold": 0.4,  # ✅ UPDATED: Use MEDIUM level as minimum for responding
            "use_improved_grounding": True,  # ✅ NEW: Use analyze_grounding_improved()
            "enable_evidence_assessment": True,
            "enable_external_search": True,
            "query_relevance_threshold": 0.5,
            "query_entity_coverage_threshold": 1.0,
        }
        try:
            from app.config.settings import settings as _settings
            config["mode"] = getattr(_settings, "retrieval_mode", "keyword")
            config["dense_model"] = getattr(_settings, "dense_model", config["dense_model"])
            config["reranker_model"] = getattr(_settings, "reranker_model", config["reranker_model"])
            config["rrf_k"] = getattr(_settings, "rrf_k", 60)
            config["top_k"] = getattr(_settings, "retrieval_top_k", 5)
            config["citation_guard"] = getattr(_settings, "enable_citation_guard", True)  # ✅ Default True
            config["abstention_threshold"] = getattr(_settings, "abstention_threshold", 0.35)
            config["enable_evidence_assessment"] = getattr(_settings, "enable_evidence_assessment", True)
            config["enable_external_search"] = getattr(_settings, "enable_external_search", True)
            config["query_relevance_threshold"] = getattr(_settings, "query_relevance_threshold", 0.5)
            config["query_entity_coverage_threshold"] = getattr(_settings, "query_entity_coverage_threshold", 1.0)
        except Exception:
            config["mode"] = os.environ.get("RETRIEVAL_MODE", "keyword")
        return config

    def _get_retriever(self):
        """Lazily build the advanced retriever for the configured mode."""
        if self._retriever is not None:
            return self._retriever
        try:
            from retrieval import build_chunks_from_library, build_retriever
            chunks = build_chunks_from_library(self.document_library)
            self._retriever = build_retriever(
                self._retrieval_config["mode"],
                chunks,
                library=self.document_library,
                dense_model=self._retrieval_config["dense_model"],
                reranker_model=self._retrieval_config["reranker_model"],
                rrf_k=self._retrieval_config["rrf_k"],
            )
        except Exception as e:
            print(f"[RAG] Advanced retriever unavailable, using keyword search: {e}")
            self._retriever = None
        return self._retriever

    def _get_adaptive_retrievers(self):
        """Build shared dense/BM25 indexes lazily for adaptive channels."""
        if (
            self._adaptive_dense_retriever is not None
            and self._adaptive_bm25_retriever is not None
        ):
            return self._adaptive_dense_retriever, self._adaptive_bm25_retriever

        from retrieval import BM25Retriever, DenseRetriever, build_chunks_from_library

        chunks = build_chunks_from_library(self.document_library)
        dense = DenseRetriever(
            model_name=self._retrieval_config["dense_model"],
            use_query_expansion=False,
            rrf_k=self._retrieval_config["rrf_k"],
        )
        bm25 = BM25Retriever(
            use_query_expansion=False,
            rrf_k=self._retrieval_config["rrf_k"],
        )
        dense.index(chunks)
        bm25.index(chunks)
        self._adaptive_dense_retriever = dense
        self._adaptive_bm25_retriever = bm25
        return dense, bm25

    def retrieve_adaptive_channels(
        self,
        query: str,
        language: str,
        *,
        translated_queries: Optional[Dict[str, str]] = None,
        top_k: Optional[int] = None,
    ) -> Dict:
        """Run original and translated channels without generation."""
        evidence_languages = {"es", "en", "ru"}
        limit = top_k or self._retrieval_config.get("top_k", 5)
        dense, bm25 = self._get_adaptive_retrievers()
        channels = {
            "dense_original": dense.search(query, top_k=limit),
        }
        if language in evidence_languages:
            channels["bm25_original"] = bm25.search(query, top_k=limit)

        translated_items = list((translated_queries or {}).items())
        for target_language, _ in translated_items:
            if target_language not in evidence_languages:
                raise ValueError(f"Unsupported evidence language: {target_language}")
        if translated_items:
            from concurrent.futures import ThreadPoolExecutor

            def search_translated(item):
                target_language, translated_query = item
                return (
                    f"dense_{target_language}_translated",
                    dense.search(translated_query, top_k=limit),
                )

            with ThreadPoolExecutor(max_workers=len(translated_items)) as executor:
                for channel, results in executor.map(
                    search_translated,
                    translated_items,
                ):
                    channels[channel] = results
        return {
            "channels": channels,
            "dense_available": bool(dense.is_available()),
            "bm25_available": bool(bm25.is_available()),
        }

    def fuse_adaptive_channels(
        self,
        results_by_channel: Dict,
        *,
        weights: Dict[str, float],
        top_k: Optional[int] = None,
    ) -> List:
        """Fuse adaptive rankings using weighted RRF and stable chunk IDs."""
        from retrieval.fusion import weighted_reciprocal_rank_fusion

        return weighted_reciprocal_rank_fusion(
            results_by_channel,
            weights,
            k=self._retrieval_config.get("rrf_k", 60),
            top_k=top_k or self._retrieval_config.get("top_k", 5),
        )

    @staticmethod
    def render_adaptive_results(results: List) -> List[Dict]:
        """Render fused hits while retaining RRF and strongest channel score."""
        rendered = []
        for result in results:
            channel_details = result.trace.get("channels", {})
            raw_scores = [
                float(details.get("raw_score", 0.0))
                for details in channel_details.values()
            ]
            payload = result.chunk.to_result_dict(
                max(raw_scores, default=0.0),
                "adaptive_weighted_rrf",
            )
            payload["adaptive_rrf_score"] = float(result.score)
            payload["retrieval_trace"] = dict(result.trace)
            rendered.append(payload)
        return rendered

    def evaluate_adaptive_evidence(
        self,
        query_variants: List[str],
        fused_results: List,
    ) -> Dict:
        """Use the strongest valid query-to-evidence assessment across variants."""
        from trust import assess_evidence_sufficiency

        rendered = self.render_adaptive_results(fused_results)
        assessments = []
        for query_variant in query_variants:
            assessment = assess_evidence_sufficiency(
                query_variant,
                rendered,
                retrieval_top_k=self._retrieval_config.get("top_k", 5),
                retrieval_mode="adaptive_weighted_rrf",
                query_relevance_threshold=self._retrieval_config.get(
                    "query_relevance_threshold", 0.5
                ),
                query_entity_coverage_threshold=self._retrieval_config.get(
                    "query_entity_coverage_threshold", 1.0
                ),
            )
            assessments.append((assessment.score, assessment, query_variant))

        if not assessments:
            return {
                "sufficient": False,
                "score": 0.0,
                "query_term_coverage": 0.0,
                "reasons": ["no_query_variants"],
            }
        _, best, assessment_query = max(assessments, key=lambda item: item[0])
        adaptive_reasons = list(best.reasons)
        if best.score <= 0.4:
            adaptive_reasons.append("adaptive_score_below_threshold")
        if best.query_term_coverage <= 0.6:
            adaptive_reasons.append("adaptive_coverage_below_threshold")
        adaptive_sufficient = bool(
            best.sufficient
            and best.score > 0.4
            and best.query_term_coverage > 0.6
        )
        return {
            "sufficient": adaptive_sufficient,
            "score": round(best.score, 3),
            "query_relevance": best.query_relevance,
            "query_term_coverage": best.query_term_coverage,
            "query_entity_coverage": best.query_entity_coverage,
            "requested_slot_coverage": best.requested_slot_coverage,
            "retrieval_confidence": best.retrieval_confidence,
            "reasons": sorted(set(adaptive_reasons)),
            "missing_terms": list(best.missing_terms),
            "missing_entities": dict(best.missing_entities),
            "assessment_query": assessment_query,
        }

    def _retrieve(self, query: str) -> Tuple[List[Dict], str]:
        """
        Retrieve results using the configured strategy.

        Returns (results, search_mode). Falls back to the legacy keyword search
        when retrieval_mode is 'keyword' or the advanced retriever is unavailable.
        """
        mode = self._retrieval_config.get("mode", "keyword")
        if mode and mode != "keyword":
            retriever = self._get_retriever()
            if retriever is not None:
                try:
                    hits = retriever.search(query, top_k=self._retrieval_config["top_k"])
                    if hits:
                        results = []
                        for hit in hits:
                            result = hit.chunk.to_result_dict(hit.score, mode)
                            if hit.trace:
                                result["retrieval_trace"] = dict(hit.trace)
                            results.append(result)
                        return results, mode
                except Exception as e:
                    print(f"[RAG] Advanced retrieval failed ({mode}): {e}")
        # Legacy path.
        results = self.document_library.search(query)
        search_mode = self.document_library.get_search_mode()
        if results and all(result.get("search_mode") == "fallback" for result in results):
            search_mode = "fallback"
        return results, search_mode

    def retrieve_evidence(self, query: str) -> Dict:
        """Retrieve and assess evidence without generation or external acquisition."""
        results, search_mode = self._retrieve(query)
        try:
            from retrieval import build_chunks_from_library

            chunks = build_chunks_from_library(self.document_library)
            by_identity = {
                (chunk.source, chunk.title, chunk.content.strip()): chunk
                for chunk in chunks
            }
            for result in results:
                chunk = by_identity.get(
                    (
                        result.get("source"),
                        result.get("title"),
                        str(result.get("content") or "").strip(),
                    )
                )
                if chunk is not None:
                    result["id"] = result.get("id") or chunk.id
                    metadata = dict(chunk.metadata)
                    metadata.update(result.get("metadata") or {})
                    result["metadata"] = metadata
        except Exception as error:
            logger.warning(
                "procedural_chunk_trace_enrichment_failed",
                extra={"error_type": type(error).__name__},
            )
        try:
            from trust import assess_evidence_sufficiency

            assessment = assess_evidence_sufficiency(
                query,
                results,
                retrieval_top_k=self._retrieval_config.get("top_k", 5),
                retrieval_mode=search_mode,
                query_relevance_threshold=self._retrieval_config.get(
                    "query_relevance_threshold", 0.5
                ),
                query_entity_coverage_threshold=self._retrieval_config.get(
                    "query_entity_coverage_threshold", 1.0
                ),
            )
            assessment_payload = {
                "sufficient": assessment.sufficient,
                "score": round(assessment.score, 3),
                "query_relevance": assessment.query_relevance,
                "query_term_coverage": assessment.query_term_coverage,
                "query_entity_coverage": assessment.query_entity_coverage,
                "requested_slot_coverage": assessment.requested_slot_coverage,
                "retrieval_confidence": assessment.retrieval_confidence,
                "reasons": list(assessment.reasons),
                "missing_terms": list(assessment.missing_terms),
                "missing_entities": dict(assessment.missing_entities),
            }
        except Exception as error:
            logger.warning(
                "procedural_evidence_assessment_failed",
                extra={"error_type": type(error).__name__},
            )
            assessment_payload = {
                "sufficient": False,
                "score": 0.0,
                "reasons": ["evidence_assessment_error"],
                "missing_terms": [],
                "missing_entities": {},
            }
        return {
            "results": results,
            "search_mode": search_mode,
            "evidence_assessment": assessment_payload,
        }

    def apply_refreshed_source(self, source: Dict, content: str, version_id: str) -> List[str]:
        """Apply a refreshed source payload into KB and invalidate stale retriever state."""
        source_key = source.get('target_source') or source.get('source_id') or 'KB Refresh'
        section_title = source.get('target_section_title') or 'Actualizacion periodica'
        refresh_section_id = source.get('source_id') or source_key

        affected_chunk_ids = self.document_library.upsert_refreshed_section(
            source_key=source_key,
            section_title=section_title,
            section_content=content,
            refresh_section_id=refresh_section_id,
            version_id=version_id,
            source_url=source.get('url'),
            aliases=self.document_library._source_aliases(source),
        )

        # Retriever and semantic index are rebuilt lazily only when needed.
        self._retriever = None
        self._adaptive_dense_retriever = None
        self._adaptive_bm25_retriever = None

        if getattr(self.document_library, 'semantic_engine', None) and self.document_library._use_semantic:
            try:
                self.document_library.semantic_engine.build_index(self.document_library.flat_documents)
            except Exception as error:
                print(
                    "[RAG] Semantic reindex skipped after refresh: "
                    f"error_type={type(error).__name__}"
                )
        return affected_chunk_ids

    def reindex_sources_incremental(self, changed_sources: List[str]) -> None:
        """Incremental-triggered reindex: only executes when there are changed sources."""
        if not changed_sources:
            return

        # BM25/dense/hybrid retriever is rebuilt lazily on next query.
        self._retriever = None
        self._adaptive_dense_retriever = None
        self._adaptive_bm25_retriever = None

        # Keep semantic index synchronized with updated active sections.
        if getattr(self.document_library, 'semantic_engine', None) and self.document_library._use_semantic:
            try:
                self.document_library._flatten_documents()
                self.document_library.semantic_engine.build_index(self.document_library.flat_documents)
            except Exception as error:
                print(
                    "[RAG] Incremental semantic rebuild skipped: "
                    f"error_type={type(error).__name__}"
                )

    def is_llm_enabled(self) -> bool:
        """Check if LLM is currently enabled"""
        return self.llm is not None and self.llm.is_available()

    def _is_sensitive_topic(self, query: str) -> bool:
        """Check if query is about sensitive/high-stakes topics requiring stricter grounding."""
        sensitive_keywords = {
            'visa', 'visado', 'виза', 'fee', 'tariff', 'тариф', 'multa', 'штраф',
            'registration', 'регистрация', 'documento', 'документ', 'police',
            'полиция', 'authorities',
        }
        query_lower = query.lower()
        return any(keyword in query_lower for keyword in sensitive_keywords)

    def search_and_generate(
        self,
        query: str,
        context_type: str = "general",
        language: str = "ru",
        session_id: str = None,
        use_llm: bool = True,
        correlation_id: str = None,
        allow_external: bool = True,
        retrieved_results: Optional[List[Dict]] = None,
        retrieval_mode_override: Optional[str] = None,
        evidence_query: Optional[str] = None,
    ) -> Dict:
        """
        Search documents and generate contextualized response

        Uses LLM if available for natural language generation,
        otherwise falls back to template responses.

        Args:
            query: User query
            context_type: Type of context (general, chat, profile_*)
            language: Response language (ru, es, en)
            session_id: Optional session ID for conversation history
            use_llm: Whether to use LLM (default True)
            correlation_id: Request identifier propagated to acquisition events
            allow_external: Whether this invocation may activate source acquisition

        Returns:
            Dict with response, sources, and metadata
        """

        correlation_id = correlation_id or str(uuid.uuid4())

        # Search in document library (keyword baseline or advanced retrieval)
        _t_retrieval_start = time.perf_counter()
        if retrieved_results is None:
            results, search_mode = self._retrieve(query)
        else:
            results = list(retrieved_results)
            search_mode = retrieval_mode_override or "adaptive_weighted_rrf"
        retrieval_ms = (time.perf_counter() - _t_retrieval_start) * 1000.0

        evidence_assessment = None
        evidence_gate_enabled = bool(
            self._retrieval_config.get("citation_guard")
            and self._retrieval_config.get("enable_evidence_assessment", True)
        )
        if evidence_gate_enabled:
            try:
                from trust import assess_evidence_sufficiency

                evidence_assessment = assess_evidence_sufficiency(
                    evidence_query or query,
                    results,
                    retrieval_top_k=self._retrieval_config.get("top_k", 5),
                    retrieval_mode=search_mode,
                    query_relevance_threshold=self._retrieval_config.get("query_relevance_threshold", 0.5),
                    query_entity_coverage_threshold=self._retrieval_config.get("query_entity_coverage_threshold", 1.0),
                )
            except Exception as exc:
                from trust import EvidenceAssessment

                print(
                    "[RAG] Evidence sufficiency assessment failed: "
                    f"exception_type={type(exc).__name__}"
                )
                evidence_assessment = EvidenceAssessment(
                    query_relevance=0.0,
                    query_term_coverage=0.0,
                    query_entity_coverage=0.0,
                    requested_slot_coverage=False,
                    retrieval_confidence=0.0,
                    sufficient=False,
                    reasons=["evidence_assessment_error"],
                    query_terms=[],
                    matched_terms=[],
                    missing_terms=[],
                    query_entities={},
                    matched_entities={},
                    missing_entities={},
                )
        evidence_sufficient = evidence_assessment is None or evidence_assessment.sufficient

        # Determine response mode
        response_mode = "template"
        response = None
        llm_ms = 0.0
        llm_stats = {}

        # Try LLM first if available and enabled
        if evidence_sufficient and use_llm and self.is_llm_enabled():
            try:
                _t_llm_start = time.perf_counter()
                response = self.llm.generate_response(
                    query=query,
                    context_docs=results,
                    language=language,
                    session_id=session_id
                )
                llm_ms = (time.perf_counter() - _t_llm_start) * 1000.0
                llm_stats = dict(getattr(self.llm, "last_generation_stats", {}) or {})
                response_mode = "llm"
            except Exception as error:
                print(f"[RAG] LLM generation failed: error_type={type(error).__name__}")
                response = None

        # Fallback to template response
        if response is None and evidence_sufficient:
            response = self._generate_template_response(query, results, language)
            response_mode = "template"
        elif response is None:
            response = ""
            response_mode = "abstained"

        _log_rag_debug_payload(query, response, results)

        # ✅ IMPROVED: Trustworthy-AI guard with multi-level grounding evaluation
        grounding = None
        if self._retrieval_config.get("citation_guard"):
            def grounding_error_result(exception: Exception):
                from trust import GroundingResult

                print(
                    "[RAG] Grounding evaluation failed: "
                    f"exception_type={type(exception).__name__}"
                )
                return GroundingResult(
                    grounded=False,
                    score=0.0,
                    level="low",
                    answer="",
                    abstained=True,
                    citations=[],
                    explanation="grounding_evaluation_error",
                    matched_entities=[],
                    missing_entities=[],
                    faithfulness_score=0.0,
                    evidence_assessment=evidence_assessment,
                )

            try:
                from trust import enforce_grounding_improved
                from trust import GroundingLevel
                
                # Use improved grounding evaluator
                # Note: Results may be in different language than response, which is OK
                # because hard entity matching (emails, etc) works across languages
                grounding = enforce_grounding_improved(
                    response,
                    results,
                    query=query,
                    retrieval_top_k=self._retrieval_config.get("top_k", 5),
                    retrieval_mode=search_mode,
                    query_relevance_threshold=self._retrieval_config.get("query_relevance_threshold", 0.5),
                    query_entity_coverage_threshold=self._retrieval_config.get("query_entity_coverage_threshold", 1.0),
                    enable_evidence_assessment=evidence_gate_enabled,
                    evidence_assessment=evidence_assessment,
                    language=language,
                    strict_mode=self._is_sensitive_topic(query),  # Stricter for visa/fees
                )
                
                response = grounding.answer
                if grounding.abstained:
                    response_mode = "abstained"
                    
            except ImportError as improved_error:
                try:
                    from trust import enforce_grounding
                    enforce_grounding(
                        response,
                        results,
                        threshold=self._retrieval_config.get("abstention_threshold", 0.4),
                        language=language,
                    )
                except Exception as exc:
                    grounding = grounding_error_result(exc)
                else:
                    grounding = grounding_error_result(improved_error)
                response = grounding.answer
                response_mode = "abstained"
            except Exception as exc:
                grounding = grounding_error_result(exc)
                response = grounding.answer
                response_mode = "abstained"

        # Calculate faithfulness BEFORE using it in payload
        faithfulness = None
        grounding_score = None
        if grounding is not None:
            faithfulness = round(grounding.faithfulness_score, 3)
            grounding_score = round(grounding.score, 3)
        else:
            try:
                from trust import estimate_faithfulness
                contexts = [r.get('content', '') for r in results]
                if contexts:
                    faithfulness = round(estimate_faithfulness(response, contexts), 3)
                    grounding_score = faithfulness
            except Exception as error:
                print(f"[RAG] Faithfulness estimate failed: error_type={type(error).__name__}")

        payload = {
            'query': query,
            'response': response,
            'sources_found': len(results),
            'sources': results[:3],
            'context_type': context_type,
            'search_mode': search_mode,
            'response_mode': response_mode,
            'grounding_score': grounding_score if grounding_score is not None else 0,
            'grounded': False if grounding is None else grounding.grounded,
            'abstained': response_mode == 'abstained',
            'language': language,
            'session_id': session_id,
            'correlation_id': correlation_id,
        }
        if grounding is not None:
            # ✅ IMPROVED: Include grounding level and detailed analysis
            payload['grounding'] = {
                'grounded': grounding.grounded,
                'score': round(grounding.score, 3),
                'level': getattr(grounding, 'level', 'unknown'),  # NEW: high/medium/low
                'abstained': grounding.abstained,
                'citations': grounding.citations,
                'explanation': getattr(grounding, 'explanation', ''),  # NEW: Why this level
                'matched_entities': getattr(grounding, 'matched_entities', []),  # NEW: What matched
                'missing_entities': getattr(grounding, 'missing_entities', []),  # NEW: What's missing
                'faithfulness_score': round(grounding.faithfulness_score, 3),
            }
            if grounding.evidence_assessment is not None:
                assessment = grounding.evidence_assessment
                payload['grounding']['evidence_assessment'] = {
                    'sufficient': assessment.sufficient,
                    'score': round(assessment.score, 3),
                    'query_relevance': round(assessment.query_relevance, 3),
                    'query_term_coverage': round(assessment.query_term_coverage, 3),
                    'query_entity_coverage': round(assessment.query_entity_coverage, 3),
                    'requested_slot_coverage': assessment.requested_slot_coverage,
                    'retrieval_confidence': round(assessment.retrieval_confidence, 3),
                    'reasons': assessment.reasons,
                    'query_terms': assessment.query_terms,
                    'matched_terms': assessment.matched_terms,
                    'missing_terms': assessment.missing_terms,
                    'query_entities': assessment.query_entities,
                    'matched_entities': assessment.matched_entities,
                    'missing_entities': assessment.missing_entities,
                }

        # ===== AI transparency metrics (non-destructive, informational) =====
        # Per-source retrieval scores.
        retrieval_scores = [
            {
                'source': r.get('source', 'Unknown'),
                'title': r.get('title', ''),
                'score': round(float(r.get('relevance', 0.0)), 3),
            }
            for r in results[:5]
        ]

        # Note: faithfulness already calculated above before creating payload

        payload['ai_metrics'] = {
            'search_mode': search_mode,
            'response_mode': response_mode,
            'sources_found': len(results),
            'retrieval_scores': retrieval_scores,
            'faithfulness': faithfulness,
            'grounded': None if grounding is None else grounding.grounded,
            'abstained': None if grounding is None else grounding.abstained,
            'latency_ms': {
                'retrieval': round(retrieval_ms, 1),
                'llm': round(llm_ms, 1),
            },
            'tokens': {
                'input': llm_stats.get('input_tokens', 0),
                'output': llm_stats.get('output_tokens', 0),
                'per_sec': llm_stats.get('tokens_per_sec', 0.0),
            },
            'models_active': {
                'llm': llm_stats.get('model') if response_mode == 'llm' else None,
                'embedding': self._retrieval_config.get('dense_model') if search_mode in ('dense', 'hybrid', 'hybrid_rerank') else None,
                'reranker': self._retrieval_config.get('reranker_model') if search_mode == 'hybrid_rerank' else None,
            },
            'query_expansion': [],
        }
        
        # ============ CENTRALIZED EXTERNAL SOURCE ACQUISITION ============
        grounding_score = grounding_score if grounding_score is not None else 0
        grounding_result = payload.get('grounding') or {
            'grounded': False,
            'score': grounding_score,
            'abstained': response_mode == 'abstained',
        }
        from source_acquisition_orchestrator import (
            external_search_activation_reason,
            should_activate_external_search,
        )

        activate_external_search = should_activate_external_search(
            evidence_assessment,
            grounding_result,
            enable_external_search=(
                allow_external
                and self._retrieval_config.get("enable_external_search", True)
            ),
        )
        activation_reason = external_search_activation_reason(
            evidence_assessment,
            grounding_result,
        )
        payload['external_search'] = {
            'activated': activate_external_search,
            'activation_count': 0,
            'reason': activation_reason,
            'correlation_id': correlation_id,
            'candidate_discovered': False,
        }
        payload['evidence_before'] = (
            payload.get('grounding', {}).get('evidence_assessment')
        )
        payload['grounding_before'] = payload.get('grounding') or grounding_result
        payload['evidence_after'] = None
        payload['grounding_after'] = None
        payload['acquisition_attempted'] = activate_external_search
        payload['acquisition_result'] = None
        payload['post_acquisition_retrieval'] = False
        payload['external_search_attempts'] = 0
        payload['source_id'] = None
        payload['version_id'] = None
        payload['affected_chunk_ids'] = []

        if activate_external_search:
            payload['external_search']['activation_count'] = 1
            payload['external_search_attempts'] = 1
            try:
                from knowledge_acquisition import KnowledgeAcquisitionAgent
                knowledge_agent = KnowledgeAcquisitionAgent()
                new_result = knowledge_agent.handle_low_grounding_sync(
                    query=query,
                    draft_answer=response,
                    retrieved_docs=results,
                    evaluation={'score': grounding_score, 'missing_entities': []},
                    rag_module=self,
                    correlation_id=correlation_id,
                    evidence_assessment=evidence_assessment,
                    grounding_result=grounding_result,
                    activation_reason=activation_reason,
                )
                if new_result:
                    payload['external_search']['candidate_discovered'] = True
                    acquisition_result = new_result.get('acquisition_result') or {}
                    payload['acquisition_result'] = acquisition_result
                    payload['source_id'] = acquisition_result.get('source_id')
                    payload['version_id'] = acquisition_result.get('version_id')
                    payload['affected_chunk_ids'] = acquisition_result.get(
                        'affected_chunk_ids', []
                    )

                    if acquisition_result.get('success'):
                        post_payload = self.search_and_generate(
                            query=query,
                            context_type=context_type,
                            language=language,
                            session_id=session_id,
                            use_llm=use_llm,
                            correlation_id=correlation_id,
                            allow_external=False,
                        )
                        post_payload['evidence_before'] = payload['evidence_before']
                        post_payload['grounding_before'] = payload['grounding_before']
                        post_payload['evidence_after'] = (
                            post_payload.get('grounding', {}).get('evidence_assessment')
                        )
                        post_payload['grounding_after'] = post_payload.get('grounding')
                        post_payload['acquisition_attempted'] = True
                        post_payload['acquisition_result'] = acquisition_result
                        post_payload['post_acquisition_retrieval'] = True
                        post_payload['external_search_attempts'] = 1
                        post_payload['source_id'] = acquisition_result.get('source_id')
                        post_payload['version_id'] = acquisition_result.get('version_id')
                        post_payload['affected_chunk_ids'] = acquisition_result.get(
                            'affected_chunk_ids', []
                        )
                        post_payload['external_search'] = payload['external_search']
                        post_payload['external_search']['retry_allow_external'] = False
                        return post_payload
            except ImportError:
                print(f"[WEB_SEARCH] KnowledgeAcquisitionAgent not available")
            except Exception as error:
                print(f"[WEB_SEARCH] Error: error_type={type(error).__name__}")
                payload['external_search']['error'] = "acquisition_error"
                payload['external_search']['error_type'] = type(error).__name__
        
        return payload

    def _generate_template_response(
        self,
        query: str,
        results: List[Dict],
        language: str
    ) -> str:
        """Generate template-based response in the requested language"""
        if not results:
            not_found_messages = {
                'ru': f"К сожалению, я не нашел информацию по запросу '{query}'. Обратитесь в администрацию КубГУ: +7-861-XXX-XXXX или посетите https://kubsu.ru",
                'es': f"No encontré información sobre '{query}'. Contacte a la administración de KubGU: +7-861-XXX-XXXX o visite https://kubsu.ru",
                'en': f"Sorry, I couldn't find information about '{query}'. Contact KubGU administration: +7-861-XXX-XXXX or visit https://kubsu.ru",
                'fr': f"Désolé, je n'ai pas trouvé d'informations sur '{query}'. Contactez l'administration de KubGU: +7-861-XXX-XXXX ou visitez https://kubsu.ru"
            }
            return not_found_messages.get(language, not_found_messages['en'])

        best_match = results[0]
        content = best_match.get('content', '')
        source = best_match.get('source', 'KubGU')
        source_url = best_match.get('source_url', 'https://kubsu.ru')

        # Add contact info for sensitive topics (fees, visas, registration)
        contact_info = ""
        if any(word in query.lower() for word in ['fee', 'cost', 'matrícula', 'costo', 'tариф', 'стоимость']):
            contact_info = "\n📞 Contacto Admisiones: international@kubsu.ru | +7-861-219-91-01"
        elif any(word in query.lower() for word in ['visa', 'visado', 'visa', 'виза', 'registration', 'registro', 'регистр']):
            contact_info = "\n📞 Contacto Migraciones: +7-861-XXX-XXXX | immigration@mfc.krasnodar.ru"

        # Translate content if language is not Russian and translator is available
        if language != 'ru' and TRANSLATOR_AVAILABLE:
            translator = get_translator()
            if translator and translator.has_translator:
                try:
                    content = translator.translate_text(content, language)
                except Exception as e:
                    print(f"[RAG] Translation failed: {e}, using original content")

        templates = {
            'ru': f"""📌 ОФИЦИАЛЬНАЯ ИНФОРМАЦИЯ: {query}

📄 Источник: {source}

{content}

🔗 Подробнее: {source_url}{contact_info}""",
            'es': f"""📌 INFORMACIÓN OFICIAL: {query}

📄 Fuente: {source}

{content}

🔗 Más información: {source_url}{contact_info}""",
            'en': f"""📌 OFFICIAL INFORMATION: {query}

📄 Source: {source}

{content}

🔗 More info: {source_url}{contact_info}""",
            'fr': f"""📌 INFORMATION OFFICIELLE: {query}

📄 Source: {source}

{content}

🔗 Plus d'infos: {source_url}{contact_info}"""
        }

        return templates.get(language, templates['en'])

    def generate_stream(
        self,
        query: str,
        context_type: str = "general",
        language: str = "ru",
        session_id: str = None
    ) -> Generator[str, None, None]:
        """
        Generate streaming response using LLM

        Yields tokens/chunks as they are generated
        """
        # Search for documents first
        results = self.document_library.search(query)

        if self.is_llm_enabled():
            yield from self.llm.generate_stream(
                query=query,
                context_docs=results,
                language=language,
                session_id=session_id
            )
        else:
            yield self._generate_template_response(query, results, language)

    async def generate_stream_async(
        self,
        query: str,
        context_type: str = "general",
        language: str = "ru",
        session_id: str = None
    ) -> AsyncGenerator[str, None]:
        """
        Async streaming generation for FastAPI StreamingResponse
        """
        # Search for documents first
        results = self.document_library.search(query)

        if self.is_llm_enabled():
            async for token in self.llm.generate_stream_async(
                query=query,
                context_docs=results,
                language=language,
                session_id=session_id
            ):
                yield token
        else:
            yield self._generate_template_response(query, results, language)

    def get_recommendation(self, user_profile: Dict) -> Dict:
        """Get personalized recommendation based on profile"""
        country = user_profile.get('country', 'Unknown')
        visa_type = user_profile.get('visa_type', 'student')

        # Personalized searches
        searches = [
            "Регистрация по месту пребывания",
            "Медицинское страхование",
            "Общежитие для иностранных студентов"
        ]

        recommendations = []
        for search_query in searches:
            result = self.search_and_generate(
                search_query,
                context_type=f"profile_{country}",
                language="ru"
            )
            recommendations.append(result)

        return {
            'user_country': country,
            'visa_type': visa_type,
            'recommendations': recommendations
        }

    # ==================== Conversation History ====================

    def add_message(self, session_id: str, role: str, content: str):
        """Add message to conversation history"""
        if self.llm:
            self.llm.add_message(session_id, role, content)

    def get_history(self, session_id: str) -> List[Dict]:
        """Get conversation history for session"""
        if self.llm:
            return self.llm.get_history(session_id)
        return []

    def clear_history(self, session_id: str):
        """Clear conversation history for session"""
        if self.llm:
            self.llm.clear_session(session_id)

    def export_to_json(self, output_path: Path):
        """Export document library to JSON"""
        export_data = {
            'sources': list(self.document_library.documents.keys()),
            'documents': self.document_library.documents
        }

        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2)

        return output_path


def create_rag_database():
    """Create enhanced RAG database"""
    rag = EnhancedRAGModule()
    return rag


if __name__ == "__main__":
    # Test del módulo
    rag = create_rag_database()

    print(f"🔍 Search mode: {rag.document_library.get_search_mode()}")
    print("\n🔍 PRUEBAS DE BÚSQUEDA:\n")

    test_queries = [
        "Регистрация иностранцев",
        "Общежитие",
        "Медицинский полис",
        "Виза для студента",
        "How to register in Russia"  # Semantic search should handle this
    ]

    for query in test_queries:
        result = rag.search_and_generate(query)
        print(f"Query: {query}")
        print(f"Search mode: {result.get('search_mode', 'unknown')}")
        print(result['response'][:500])
        print("\n" + "="*60 + "\n")
