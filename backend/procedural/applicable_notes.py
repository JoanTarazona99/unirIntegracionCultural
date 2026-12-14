"""Select source-backed conditional notes without inferring missing profile facts."""

import re
import unicodedata
from typing import Dict, List, Optional

from app.api.models import ApplicableNote


COUNTRIES = {
    "ukraine": {
        "aliases": ("Ukraine", "Ucrania", "Ucrânia", "Ukraina", "Украина", "Украины"),
        "names": {"es": "Ucrania", "en": "Ukraine", "fr": "Ukraine", "de": "Ukraine", "ru": "Украины"},
    },
    "belarus": {
        "aliases": ("Belarus", "Bielorrusia", "Bélarus", "Biélorussie", "Weißrussland", "Weissrussland", "Беларусь", "Беларуси"),
        "names": {"es": "Bielorrusia", "en": "Belarus", "fr": "Bélarus", "de": "Belarus", "ru": "Беларуси"},
    },
    "armenia": {
        "aliases": ("Armenia", "Arménie", "Armenien", "Армения", "Армении"),
        "names": {"es": "Armenia", "en": "Armenia", "fr": "Arménie", "de": "Armenien", "ru": "Армении"},
    },
    "kazakhstan": {
        "aliases": ("Kazakhstan", "Kazajistán", "Kazajstán", "Kasachstan", "Казахстан", "Казахстана"),
        "names": {"es": "Kazajistán", "en": "Kazakhstan", "fr": "Kazakhstan", "de": "Kasachstan", "ru": "Казахстана"},
    },
    "kyrgyzstan": {
        "aliases": ("Kyrgyzstan", "Kirguistán", "Kirguizistán", "Kirghizistan", "Kirgisistan", "Кыргызстан", "Кыргызстана"),
        "names": {"es": "Kirguistán", "en": "Kyrgyzstan", "fr": "Kirghizistan", "de": "Kirgisistan", "ru": "Кыргызстана"},
    },
    "tajikistan": {
        "aliases": ("Tajikistan", "Tayikistán", "Tadjikistan", "Tadschikistan", "Таджикистан", "Таджикистана"),
        "names": {"es": "Tayikistán", "en": "Tajikistan", "fr": "Tadjikistan", "de": "Tadschikistan", "ru": "Таджикистана"},
    },
}

# Fuentes en conflicto sobre el plazo para ciudadanos de Ucrania (2026-12-14);
# reactivar tras confirmar con КубГУ o con el MVD.
EXEMPTION_UNVERIFIED = {"ukraine"}

# Housing aliases must be unequivocal and map in only one direction in their language.
HOUSING = {
    "dorm": (
        "dorm", "dormitory", "residencia", "residencia universitaria",
        "résidence universitaire", "cité universitaire", "общежитие", "wohnheim",
    ),
    "rented": (
        "rented", "rental", "alquiler", "vivienda alquilada", "logement loué",
        "appartement loué", "miete", "mietwohnung", "съемное жилье",
    ),
}

EXEMPTION_TEMPLATES = {
    "es": "Según la fuente oficial citada, los ciudadanos de {country} están exentos del registro migratorio durante {days} días desde el cruce de la frontera. Este plazo se aplica en lugar del plazo general de siete días laborables, no además de él. Confirma tu caso en la oficina de migración de tu universidad.",
    "en": "According to the cited official source, citizens of {country} are exempt from migration registration for {days} days from the date they cross the border. This period applies instead of the general seven-working-day deadline, not in addition to it. Please confirm your case with your university's migration office.",
    "fr": "Selon la source officielle citée, les ressortissants {country} sont dispensés de l'enregistrement migratoire pendant {days} jours à compter du franchissement de la frontière. Ce délai s'applique à la place du délai général de sept jours ouvrables, et non en plus de celui-ci. Confirme ta situation auprès du service des migrations de ton université.",
    "de": "Laut der genannten offiziellen Quelle sind Staatsangehörige von {country} ab dem Grenzübertritt {days} Tage von der Migrationsregistrierung befreit. Diese Frist gilt anstelle der allgemeinen Frist von sieben Arbeitstagen, nicht zusätzlich dazu. Bitte kläre deinen Fall mit dem Migrationsbüro deiner Universität.",
    "ru": "Граждане {country} освобождены от постановки на учет в течение {days} дней с даты пересечения границы. Этот срок действует вместо общего срока в семь рабочих дней, а не дополнительно к нему. Уточните свой случай в миграционном отделе вашего университета.",
}

FRENCH_EXEMPTION_COUNTRIES = {
    "ukraine": "d'Ukraine",
    "belarus": "du Bélarus",
    "armenia": "d'Arménie",
    "kazakhstan": "du Kazakhstan",
    "kyrgyzstan": "du Kirghizistan",
    "tajikistan": "du Tadjikistan",
}

HOUSING_TEMPLATES = {
    "dorm": {
        "es": "Si vives en la residencia de КубГУ, el registro lo realiza la universidad.",
        "en": "If you live in the КубГУ dormitory, the university carries out the registration.",
        "fr": "Si tu vis dans la résidence du КубГУ, c'est l'université qui effectue l'enregistrement.",
        "de": "Wenn du im Wohnheim der КубГУ wohnst, übernimmt die Universität die Registrierung.",
        "ru": "Проживающих в общежитии КубГУ ставит на учет университет.",
    },
    "rented": {
        "es": "Si vives en una vivienda alquilada, el registro lo realiza la persona que te proporciona la vivienda.",
        "en": "If you live in rented housing, the registration is carried out by the person who provides the housing.",
        "fr": "Si tu vis dans un logement loué, l'enregistrement est effectué par la personne qui fournit le logement.",
        "de": "Wenn du in einer Mietwohnung wohnst, übernimmt die Person die Registrierung, die dir die Unterkunft zur Verfügung stellt.",
        "ru": "Проживающих в съемном жилье ставит на учет лицо, предоставившее жилье.",
    },
}


def normalize(value: object) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip().lower()
    if any(unicodedata.category(char).startswith("C") for char in value):
        return ""
    scripts = {
        name.split(" ", 1)[0]
        for char in value if char.isalpha()
        for name in (unicodedata.name(char, ""),)
        if name.startswith(("LATIN ", "CYRILLIC "))
    }
    if len(scripts) > 1:
        return ""
    return "".join(
        char for char in unicodedata.normalize("NFKD", value)
        if not unicodedata.category(char).startswith("M")
    )


def _match_alias(value: object, choices: Dict[str, tuple]) -> Optional[str]:
    normalized = normalize(value)
    if not normalized:
        return None
    return next(
        (key for key, aliases in choices.items()
         if normalized in {normalize(alias) for alias in aliases}),
        None,
    )


def _exemptions(text: str) -> Dict[str, int]:
    suffix = " с даты пересечения границы."
    if not text.endswith(suffix):
        return {}
    body = text[:-len(suffix)]
    matches = list(re.finditer(r" в течение ([0-9]+) дней", body))
    if not matches or matches[-1].end() != len(body):
        return {}
    country_forms = {data["names"]["ru"]: key for key, data in COUNTRIES.items()}
    result: Dict[str, int] = {}
    previous = 0
    for index, match in enumerate(matches):
        group = body[previous:match.start()]
        if index == 0:
            prefix = "Граждане "
            ending = " освобождены от постановки на учет"
            if not group.startswith(prefix) or not group.endswith(ending):
                return {}
            group = group[len(prefix):-len(ending)]
        else:
            if not group.startswith(", "):
                return {}
            group = group[2:]
        names = re.split(r", | и ", group)
        if not names or any(name not in country_forms for name in names):
            return {}
        days = int(match.group(1))
        if days <= 0:
            return {}
        for name in names:
            country = country_forms[name]
            if country in result:
                return {}
            result[country] = days
        previous = match.end()
    return result


def select_applicable_notes(sections: Dict[str, str], profile: Dict) -> List[ApplicableNote]:
    notes: List[ApplicableNote] = []
    country = _match_alias(profile.get("country"), {
        key: data["aliases"] for key, data in COUNTRIES.items()
    })
    exceptions = sections.get("exceptions", "")
    days = _exemptions(exceptions).get(country)
    if country and country not in EXEMPTION_UNVERIFIED and days is not None:
        notes.append(ApplicableNote(
            kind="nationality_exemption", text=exceptions, language="ru",
            original_text=exceptions, country=country, days=days,
        ))
    housing = _match_alias(profile.get("housing_type"), HOUSING)
    obligation = sections.get("obligation", "")
    if housing:
        sentence = HOUSING_TEMPLATES[housing]["ru"]
        sentences = re.findall(r"[^.]+\.", obligation)
        if sentence in [item.strip() for item in sentences]:
            notes.append(ApplicableNote(
                kind="housing_responsibility", text=sentence, language="ru",
                original_text=sentence, housing=housing,
            ))
    return notes


def localize_note(note: ApplicableNote, language: str) -> None:
    language = language if language in EXEMPTION_TEMPLATES else "es"
    if note.kind == "nationality_exemption":
        if note.country not in COUNTRIES or note.days is None:
            raise ValueError("Invalid exemption note")
        country_name = (
            FRENCH_EXEMPTION_COUNTRIES[note.country]
            if language == "fr"
            else COUNTRIES[note.country]["names"][language]
        )
        note.text = EXEMPTION_TEMPLATES[language].format(
            country=country_name, days=note.days
        )
    else:
        if note.housing not in HOUSING_TEMPLATES:
            raise ValueError("Invalid housing note")
        note.text = HOUSING_TEMPLATES[note.housing][language]
    note.language = language
