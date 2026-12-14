"""Source-backed applicable notes and their API contract."""

import json

import pytest
from fastapi import FastAPI

from app.api.dependencies import check_rate_limit, get_procedural_service
from app.api.models import ApplicableNote, ProcedureStep, ProceduralRequest
from app.api.routes.procedural import router
from app.services.procedural_service import ProceduralService
from enhanced_rag import OfficialDocumentLibrary
from procedural.applicable_notes import select_applicable_notes
from procedural.generator import ProcedureGenerator
from retrieval.chunks import build_chunks_from_library


SOURCE = "КубГУ (иностранные студенты)::0"
QUERY = "¿Cómo hago el registro migratorio?"
PROFILE = {"country": "synthetic", "visa_type": "student", "russian_level": "A1"}
STEP_KEYS = {
    "deadline_days", "deadline_text", "description", "evidence_chunk_ids",
    "evidence_confidence", "original_deadline_text", "original_description",
    "original_required_documents", "original_title", "query_relevance",
    "relevance_basis", "required_documents", "responsible_entity", "source_title",
    "source_trust", "source_url", "source_version_id", "step_number", "title",
    "translation_status",
}


@pytest.fixture(scope="module")
def chunk():
    library = OfficialDocumentLibrary.__new__(OfficialDocumentLibrary)
    library.documents = {}
    library._initialize_documents()
    return next(
        item.to_result_dict(0.9, "keyword")
        for item in build_chunks_from_library(library) if item.id == SOURCE
    )


class FakeRAG:
    def __init__(self, chunk):
        self.chunk = chunk

    def retrieve_evidence(self, query, **kwargs):
        return {
            "search_mode": "keyword",
            "evidence_assessment": {"sufficient": True, "reasons": []},
            "results": [self.chunk],
        }


def recommend(chunk, profile, language="es", query=QUERY):
    service = ProceduralService(FakeRAG(chunk), None, translator=None)
    return service.recommend(
        ProceduralRequest(query=query, profile=profile, language=language),
        correlation_id="test-applicable-notes",
    )


def sections(chunk):
    return ProcedureGenerator._note_sections(chunk)


@pytest.mark.parametrize(("country", "days"), [
    ("Kazakhstan", 30), ("Kazajistán", 30), ("Kazajstán", 30),
    ("Kasachstan", 30), ("Казахстан", 30), ("Казахстана", 30),
    (" Kazakhstan ", 30), ("\tKazajistán\n", 30),
    ("Tajikistan", 15), ("Tayikistán", 15), ("Ukraine", 90), ("Ucrania", 90),
])
def test_country_aliases_select_only_source_days(chunk, country, days):
    notes = select_applicable_notes(sections(chunk), {"country": country})
    if country in ("Ukraine", "Ucrania"):
        assert notes == []
    else:
        assert len(notes) == 1
        assert notes[0].days == days
        assert notes[0].original_text == sections(chunk)["exceptions"]


@pytest.mark.parametrize("country", [
    "China", "synthetic", "", "  ", "Kaza khstan", "Kazakhstan Airlines",
    "Kazakhstan\u200b", "Kazаkhstan",
])
def test_country_unknown_or_confusable_fails_closed(chunk, country):
    assert select_applicable_notes(sections(chunk), {"country": country}) == []


@pytest.mark.parametrize(("housing", "expected"), [
    ("dorm", "dorm"), (" dorm ", "dorm"), ("rented", "rented"),
    ("residencia universitaria", "dorm"), ("съемное жилье", "rented"),
    ("do rm", None), ("private_apartment", None), ("unknown", None),
    ("dorm\u200b", None),
])
def test_housing_aliases(chunk, housing, expected):
    notes = select_applicable_notes(sections(chunk), {"housing_type": housing})
    assert [note.housing for note in notes] == ([expected] if expected else [])


@pytest.mark.parametrize("housing", ["location", "foyer"])
def test_ambiguous_housing_aliases_do_not_match(chunk, housing):
    assert select_applicable_notes(
        sections(chunk), {"housing_type": housing}
    ) == []


@pytest.mark.parametrize(("housing", "expected"), [
    ("résidence universitaire", "dorm"),
    ("cité universitaire", "dorm"),
    ("logement loué", "rented"),
    ("appartement loué", "rented"),
    ("mietwohnung", "rented"),
])
def test_unambiguous_housing_aliases_match(chunk, housing, expected):
    notes = select_applicable_notes(sections(chunk), {"housing_type": housing})
    assert [note.housing for note in notes] == [expected]


def test_both_notes_are_ordered_and_first_step_fields_unchanged(chunk):
    baseline = recommend(chunk, PROFILE)
    result = recommend(chunk, {**PROFILE, "country": "Kazakhstan", "housing_type": "rented"})
    assert result.status == baseline.status == "complete"
    first = result.steps[0]
    assert [note.kind for note in first.applicable_notes] == [
        "nationality_exemption", "housing_responsibility",
    ]
    for field in ("title", "description", "deadline_text", "required_documents",
                  "source_url", "source_title", "source_version_id"):
        assert getattr(first, field) == getattr(baseline.steps[0], field)
    assert first.applicable_notes[1].original_text in sections(chunk)["obligation"]


@pytest.mark.parametrize("mutation", [
    lambda text: text.replace(" с даты пересечения границы.", "."),
    lambda text: text.replace("Казахстана", "Франции"),
    lambda text: text.replace("Таджикистана", "Казахстана"),
    lambda text: text.replace("30 дней", "дней"),
])
def test_malformed_exemptions_abstain_from_note(chunk, mutation):
    source = sections(chunk)
    source["exceptions"] = mutation(source["exceptions"])
    assert select_applicable_notes(source, {"country": "Kazakhstan"}) == []


def test_missing_housing_sentence_abstains_from_note(chunk):
    source = sections(chunk)
    source["obligation"] = source["obligation"].replace(
        "Проживающих в съемном жилье ставит на учет лицо, предоставившее жилье.", ""
    )
    assert select_applicable_notes(source, {"housing_type": "rented"}) == []


CLARIFICATIONS = {
    "es": "Este plazo se aplica en lugar del plazo general de siete días laborables, no además de él. Confirma tu caso en la oficina de migración de tu universidad.",
    "en": "This period applies instead of the general seven-working-day deadline, not in addition to it. Please confirm your case with your university's migration office.",
    "fr": "Ce délai s'applique à la place du délai général de sept jours ouvrables, et non en plus de celui-ci. Confirme ta situation auprès du service des migrations de ton université.",
    "de": "Diese Frist gilt anstelle der allgemeinen Frist von sieben Arbeitstagen, nicht zusätzlich dazu. Bitte kläre deinen Fall mit dem Migrationsbüro deiner Universität.",
    "ru": "Этот срок действует вместо общего срока в семь рабочих дней, а не дополнительно к нему. Уточните свой случай в миграционном отделе вашего университета.",
}

EXPECTED = {
    "es": (
        "Según la fuente oficial citada, los ciudadanos de Kazajistán están exentos del registro migratorio durante 30 días desde el cruce de la frontera. " + CLARIFICATIONS["es"],
        "Si vives en la residencia de КубГУ, el registro lo realiza la universidad.",
        "Si vives en una vivienda alquilada, el registro lo realiza la persona que te proporciona la vivienda.",
    ),
    "en": (
        "According to the cited official source, citizens of Kazakhstan are exempt from migration registration for 30 days from the date they cross the border. " + CLARIFICATIONS["en"],
        "If you live in the КубГУ dormitory, the university carries out the registration.",
        "If you live in rented housing, the registration is carried out by the person who provides the housing.",
    ),
    "fr": (
        "Selon la source officielle citée, les ressortissants du Kazakhstan sont dispensés de l'enregistrement migratoire pendant 30 jours à compter du franchissement de la frontière. " + CLARIFICATIONS["fr"],
        "Si tu vis dans la résidence du КубГУ, c'est l'université qui effectue l'enregistrement.",
        "Si tu vis dans un logement loué, l'enregistrement est effectué par la personne qui fournit le logement.",
    ),
    "de": (
        "Laut der genannten offiziellen Quelle sind Staatsangehörige von Kasachstan ab dem Grenzübertritt 30 Tage von der Migrationsregistrierung befreit. " + CLARIFICATIONS["de"],
        "Wenn du im Wohnheim der КубГУ wohnst, übernimmt die Universität die Registrierung.",
        "Wenn du in einer Mietwohnung wohnst, übernimmt die Person die Registrierung, die dir die Unterkunft zur Verfügung stellt.",
    ),
    "ru": (
        "Граждане Казахстана освобождены от постановки на учет в течение 30 дней с даты пересечения границы. " + CLARIFICATIONS["ru"],
        "Проживающих в общежитии КубГУ ставит на учет университет.",
        "Проживающих в съемном жилье ставит на учет лицо, предоставившее жилье.",
    ),
}

@pytest.mark.parametrize(("country", "french_name", "days"), [
    ("Ukraine", "d'Ukraine", 90),
    ("Belarus", "du Bélarus", 90),
    ("Armenia", "d'Arménie", 30),
    ("Kazakhstan", "du Kazakhstan", 30),
    ("Kyrgyzstan", "du Kirghizistan", 30),
    ("Tajikistan", "du Tadjikistan", 15),
])
def test_french_exemption_prepositions_for_all_countries(chunk, country, french_name, days):
    result = recommend(
        chunk,
        {**PROFILE, "country": country},
        language="fr",
    )
    if country == "Ukraine":
        assert not result.steps[0].applicable_notes
    else:
        assert result.steps[0].applicable_notes[0].text == (
            "Selon la source officielle citée, les ressortissants "
            f"{french_name} sont dispensés de l'enregistrement migratoire pendant "
            f"{days} jours à compter du franchissement de la frontière. "
            + CLARIFICATIONS["fr"]
        )


@pytest.mark.parametrize(("language", "expected"), [
    (
        "es",
        "Según la fuente oficial citada, los ciudadanos de Kazajistán están exentos "
        "del registro migratorio durante 30 días desde el cruce de la frontera. " + CLARIFICATIONS["es"],
    ),
    (
        "en",
        "According to the cited official source, citizens of Kazakhstan are exempt "
        "from migration registration for 30 days from the date they cross the border. " + CLARIFICATIONS["en"],
    ),
    (
        "de",
        "Laut der genannten offiziellen Quelle sind Staatsangehörige von Kasachstan "
        "ab dem Grenzübertritt 30 Tage von der Migrationsregistrierung befreit. " + CLARIFICATIONS["de"],
    ),
    (
        "ru",
        "Граждане Казахстана освобождены от постановки на учет в течение 30 дней "
        "с даты пересечения границы. " + CLARIFICATIONS["ru"],
    ),
])
def test_non_french_exemption_templates_are_unchanged(chunk, language, expected):
    result = recommend(
        chunk,
        {**PROFILE, "country": "Kazakhstan"},
        language=language,
    )
    assert result.steps[0].applicable_notes[0].text == expected


@pytest.mark.parametrize("language", ["es", "en", "fr", "de", "ru", "zh"])
@pytest.mark.parametrize(("housing", "index"), [("dorm", 1), ("rented", 2)])
def test_notes_localized_by_templates_without_translator(chunk, language, housing, index):
    result = recommend(chunk, {**PROFILE, "country": "Kazakhstan", "housing_type": housing}, language)
    notes = result.steps[0].applicable_notes
    expected_language = language if language in EXPECTED else "es"
    assert [note.text for note in notes] == [EXPECTED[expected_language][0], EXPECTED[expected_language][index]]
    assert all(note.language == expected_language for note in notes)
    assert notes[0].original_text == sections(chunk)["exceptions"]
    assert notes[1].original_text in sections(chunk)["obligation"]
    assert notes[0].days == 30
    clarification = CLARIFICATIONS[expected_language]
    assert notes[0].text.endswith(clarification)
    assert notes[0].text.count(clarification) == 1
    source_sentence = notes[0].text[:-len(clarification)]
    assert not any(word in source_sentence.lower() for word in (
        "laborables", "working", "business days", "ouvrables", "arbeitstag", "werktage", "рабоч",
    ))


def test_serialization_omits_empty_notes_and_round_trips(chunk):
    result = recommend(chunk, PROFILE)
    step = result.steps[0]
    assert set(step.model_dump(mode="json")) == STEP_KEYS
    step.applicable_notes = []
    assert "applicable_notes" not in step.model_dump(mode="json")
    note = ApplicableNote(kind="housing_responsibility", text="x", original_text="x", language="ru", housing="dorm")
    step.applicable_notes = [note]
    restored = ProcedureStep.model_validate_json(step.model_dump_json())
    assert restored.applicable_notes == [note]


def test_optional_note_fields_are_omitted_when_none():
    housing_note = ApplicableNote(
        kind="housing_responsibility",
        text="Housing",
        original_text="Housing",
        language="en",
    )
    serialized_housing = housing_note.model_dump(mode="json")
    assert set(serialized_housing) == {"kind", "text", "original_text", "language"}

    exemption_note = ApplicableNote(
        kind="nationality_exemption",
        text="Exemption",
        original_text="Exención",
        language="es",
        days=30,
        country="kazakhstan",
    )
    serialized_exemption = exemption_note.model_dump(mode="json")
    assert set(serialized_exemption) == {
        "kind", "text", "original_text", "language", "days", "country",
    }


def test_russian_query_uses_specific_kazakhstan_exemption(chunk):
    result = recommend(
        chunk,
        {**PROFILE, "country": "Kazakhstan", "housing_type": "rented"},
        language="ru",
        query="Как оформить миграционный учет?",
    )
    assert result.status == "complete"
    assert result.steps[0].applicable_notes[0].text == (
        "Граждане Казахстана освобождены от постановки на учет "
        "в течение 30 дней с даты пересечения границы. " + CLARIFICATIONS["ru"]
    )
    assert "Украины" not in result.steps[0].applicable_notes[0].text
    assert "Беларуси" not in result.steps[0].applicable_notes[0].text
    assert "Таджикистана" not in result.steps[0].applicable_notes[0].text


@pytest.mark.parametrize("country", [
    "Ukraine", "Ucrania", "Ucrânia", "Ukraina", "Украина", "Украины",
])
@pytest.mark.parametrize("padding", ["{}", " \t{}\n "])
def test_unverified_ukraine_aliases_never_select_exemption(chunk, country, padding):
    assert select_applicable_notes(
        sections(chunk), {"country": padding.format(country)}
    ) == []


def test_unverified_ukraine_keeps_rented_housing_note(chunk):
    notes = recommend(
        chunk, {**PROFILE, "country": "Ukraine", "housing_type": "rented"}
    ).steps[0].applicable_notes
    assert [note.kind for note in notes] == ["housing_responsibility"]
    assert notes[0].text == EXPECTED["es"][2]


@pytest.mark.parametrize("language", ["es", "en", "fr", "de", "ru"])
def test_kazakhstan_exemption_full_text_and_original(chunk, language):
    note = recommend(
        chunk, {**PROFILE, "country": "Kazakhstan"}, language=language
    ).steps[0].applicable_notes[0]
    assert note.text == EXPECTED[language][0]
    assert note.original_text == sections(chunk)["exceptions"]


@pytest.mark.parametrize(("country", "days"), [("Belarus", 90), ("Tajikistan", 15)])
def test_other_exemptions_retain_source_days_and_clarification(chunk, country, days):
    note = recommend(chunk, {**PROFILE, "country": country}).steps[0].applicable_notes[0]
    assert note.days == days
    assert note.text.endswith(CLARIFICATIONS["es"])
    assert note.original_text == sections(chunk)["exceptions"]


@pytest.mark.parametrize("country", ["Germany", "Kazakhstan\u200b"])
def test_unadmitted_and_invalid_countries_have_no_exemption(chunk, country):
    assert select_applicable_notes(sections(chunk), {"country": country}) == []


def test_numbered_lines_after_note_heading_do_not_create_actions(chunk):
    altered = dict(chunk)
    altered["content"] = altered["content"].replace(
        "СРОКИ:", "1. Not an action\nСРОКИ:"
    )
    original = ProcedureGenerator()._extract_chunk(chunk)
    assert ProcedureGenerator()._extract_chunk(altered) == original


def test_other_real_obligation_heading_keeps_existing_step_fields():
    library = OfficialDocumentLibrary.__new__(OfficialDocumentLibrary)
    library.documents = {}
    library._initialize_documents()
    real_chunk = next(
        item.to_result_dict(0.9, "keyword")
        for item in build_chunks_from_library(library)
        if item.id == "МВД РФ::0"
    )
    generator = ProcedureGenerator({
        real_chunk["id"]: {
            "title": real_chunk["title"],
            "source_url": real_chunk["source_url"],
            "procedure_type": "registration",
            "source_trust": 0.9,
            "rationale": "Synthetic test fixture",
            "reviewed": True,
            "reviewed_by": "test",
            "reviewed_date": "2026-01-01",
        }
    })
    result = generator.generate_steps(
        "registration",
        [real_chunk],
        {"country": "synthetic", "visa_type": "student"},
        query="Регистрация по месту пребывания",
    )
    assert result.status == "complete"
    step = result.steps[0]
    assert step.title == "Регистрация по месту пребывания"
    assert step.description == "Регистрация по месту пребывания"
    assert step.deadline_text == (
        "В течение 7 рабочих дней со дня прибытия в место пребывания"
    )
    assert step.required_documents == [
        "Паспорт",
        "Виза (при наличии)",
        "Миграционная карта (выдана при входе)",
        "Договор найма или справка о проживании от общежития",
    ]


def asgi_request(chunk, profile):
    app = FastAPI()
    app.include_router(router)
    service = ProceduralService(FakeRAG(chunk), None, translator=None)

    async def provide():
        return service

    async def allow():
        return "synthetic"

    app.dependency_overrides[get_procedural_service] = provide
    app.dependency_overrides[check_rate_limit] = allow
    raw = json.dumps({"query": QUERY, "profile": profile}, ensure_ascii=False).encode("utf-8")
    messages = []
    received = False

    async def receive():
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": "/api/procedural",
        "raw_path": b"/api/procedural", "query_string": b"", "root_path": "",
        "headers": [(b"content-type", b"application/json")], "server": ("test", 80),
        "client": ("test", 12345), "request_id": "test-asgi",
    }
    coroutine = app(scope, receive, send)
    with pytest.raises(StopIteration):
        coroutine.send(None)
    status = next(message["status"] for message in messages if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    return status, json.loads(body)


def test_asgi_real_chunk_for_matching_and_synthetic_profile(chunk):
    status, result = asgi_request(chunk, {**PROFILE, "country": "Kazakhstan"})
    assert status == 200 and result["status"] == "complete" and len(result["steps"]) == 1
    assert result["steps"][0]["applicable_notes"][0]["days"] == 30
    status, result = asgi_request(chunk, PROFILE)
    assert status == 200 and result["status"] == "complete"
    assert set(result["steps"][0]) == STEP_KEYS
    assert "applicable_notes" not in result["steps"][0]
