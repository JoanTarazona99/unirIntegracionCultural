"""Offline preparation and independent-review tooling for synthetic B28 scenarios."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence


ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "eval"
B28 = DATA / "b28"
SNAPSHOT = B28 / "corpus_snapshot.jsonl"
MANIFEST = B28 / "corpus_snapshot.manifest.json"
MASTER = B28 / "b28_scenarios.jsonl"
BENCHMARK = B28 / "b28_benchmark.jsonl"
EXTENDED = DATA / "benchmark_extended.jsonl"
REVIEWED = DATA / "benchmark_extended_reviewed_114.jsonl"
LANGUAGES = {"es", "en", "ru"}
CATEGORIES = {
    "admin", "communication", "cultural_adaptation", "documents", "education",
    "finance", "food", "health", "housing", "language", "legal_rights",
    "migration", "safety", "scholarships", "transport", "visa",
}
FIELDS = (
    "scenario_id", "language", "category", "case_type", "profile", "query_text",
    "generator_model", "generator_date", "generator_intended_targets",
    "blind_reviewer_model", "blind_reviewer_date", "blind_reviewer_targets",
    "tiebreak_model", "tiebreak_date", "tiebreak_targets", "agreement",
    "final_targets", "final_decision_by", "disagreement_reason", "source",
    "review_status", "generator_prompt_sha256", "blind_reviewer_prompt_sha256",
    "tiebreak_prompt_sha256",
)
MAX_PACKET = 60_000
TARGETS = (
    "generator_intended_targets", "blind_reviewer_targets", "tiebreak_targets",
    "final_targets",
)
STAGES = {"borrador": 0, "revisado": 1, "decidido": 2}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{line_no}: JSON inválido") from exc
        if not isinstance(item, dict):
            raise ValueError(f"{path.name}:{line_no}: se requiere un objeto")
        records.append(item)
    return records


def load_snapshot(
    snapshot: Path = SNAPSHOT, manifest: Path = MANIFEST
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    raw = snapshot.read_bytes()
    info = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(info, dict) or info.get("sha256") != hashlib.sha256(raw).hexdigest():
        raise ValueError("El SHA-256 de la instantánea no coincide con su manifiesto")
    if b"\r" in raw:
        raise ValueError("La instantánea debe usar LF")
    records = _read_jsonl(snapshot)
    ids = set()
    for record in records:
        if set(record) != {"id", "source", "title", "content"} or not all(
            isinstance(record[key], str) and record[key].strip()
            for key in ("id", "source", "title", "content")
        ):
            raise ValueError("La instantánea contiene un fragmento inválido")
        if record["id"] in ids:
            raise ValueError("La instantánea contiene IDs duplicados")
        ids.add(record["id"])
    if not records or info.get("fragment_count") != len(records):
        raise ValueError("El recuento de fragmentos no coincide con el manifiesto")
    if info.get("content_characters") != sum(len(item["content"]) for item in records):
        raise ValueError("El recuento de caracteres no coincide con el manifiesto")
    return records, info


def normalize_query(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def existing_queries(
    extended: Path = EXTENDED, reviewed: Path = REVIEWED
) -> set[str]:
    result = set()
    for path, fields in (
        (extended, ("query_text", "question")),
        (reviewed, ("reviewed_query_text", "synthetic_query_text")),
    ):
        for item in _read_jsonl(path):
            for field in fields:
                value = item.get(field)
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{path.name}: falta {field}")
                result.add(normalize_query(value))
    return result


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _date(value: Any) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _sha(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def validate_records(
    records: Sequence[Mapping[str, Any]], valid_ids: set[str], previous_queries: set[str]
) -> None:
    seen_ids: set[str] = set()
    seen_queries: set[str] = set()
    for index, record in enumerate(records, 1):
        label = f"registro {index}"
        if not isinstance(record, Mapping) or set(record) != set(FIELDS):
            raise ValueError(f"{label}: campos ausentes o no admitidos")
        scenario_id = record["scenario_id"]
        if not _nonempty(scenario_id) or scenario_id in seen_ids:
            raise ValueError(f"{label}: scenario_id vacío o duplicado")
        seen_ids.add(scenario_id)
        if (
            not isinstance(record["language"], str)
            or record["language"] not in LANGUAGES
            or not isinstance(record["category"], str)
            or record["category"] not in CATEGORIES
        ):
            raise ValueError(f"{label}: idioma o categoría no válidos")
        if not isinstance(record["case_type"], str) or record["case_type"] not in {"normal", "ambiguo"}:
            raise ValueError(f"{label}: case_type no válido")
        if not isinstance(record["profile"], dict):
            raise ValueError(f"{label}: profile debe ser un objeto JSON")
        try:
            json.dumps(record["profile"], allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label}: profile no es JSON válido") from exc
        query = record["query_text"]
        if not _nonempty(query):
            raise ValueError(f"{label}: query_text vacío")
        normalized = normalize_query(query)
        if normalized in previous_queries or normalized in seen_queries:
            raise ValueError(f"{label}: query_text duplicado")
        seen_queries.add(normalized)
        if (
            record["source"] != "synthetic_llm"
            or not isinstance(record["review_status"], str)
            or record["review_status"] not in STAGES
        ):
            raise ValueError(f"{label}: source o review_status no válidos")
        if not _nonempty(record["generator_model"]) or not _date(record["generator_date"]):
            raise ValueError(f"{label}: modelo o fecha del generador no válidos")
        if not _sha(record["generator_prompt_sha256"]):
            raise ValueError(f"{label}: falta SHA-256 del prompt de generación")
        for field in TARGETS:
            targets = record[field]
            if targets is None and field != "generator_intended_targets":
                continue
            if (
                not isinstance(targets, list)
                or not targets
                or not all(_nonempty(item) and item in valid_ids for item in targets)
                or len(targets) != len(set(targets))
            ):
                raise ValueError(f"{label}: {field} debe contener IDs únicos existentes")
        status = record["review_status"]
        blind_fields = (
            "blind_reviewer_model", "blind_reviewer_date", "blind_reviewer_targets",
            "blind_reviewer_prompt_sha256",
        )
        tie_fields = (
            "tiebreak_model", "tiebreak_date", "tiebreak_targets",
            "tiebreak_prompt_sha256",
        )
        if status == "borrador":
            if any(record[field] is not None for field in blind_fields + tie_fields):
                raise ValueError(f"{label}: borrador no puede contener revisión")
            if record["agreement"] != "n/a":
                raise ValueError(f"{label}: agreement debe ser n/a")
        else:
            if (
                not _nonempty(record["blind_reviewer_model"])
                or not _date(record["blind_reviewer_date"])
                or record["blind_reviewer_targets"] is None
                or not _sha(record["blind_reviewer_prompt_sha256"])
                or record["blind_reviewer_model"] == record["generator_model"]
            ):
                raise ValueError(f"{label}: revisión ciega incompleta")
            agreement = (
                "acuerdo" if set(record["generator_intended_targets"])
                == set(record["blind_reviewer_targets"]) else "desacuerdo"
            )
            if record["agreement"] != agreement:
                raise ValueError(f"{label}: agreement no coincide con las propuestas")
            has_tie = any(record[field] is not None for field in tie_fields)
            if has_tie and (
                agreement != "desacuerdo"
                or not _nonempty(record["tiebreak_model"])
                or not _date(record["tiebreak_date"])
                or record["tiebreak_targets"] is None
                or not _sha(record["tiebreak_prompt_sha256"])
                or record["tiebreak_model"] in {
                    record["generator_model"], record["blind_reviewer_model"]
                }
            ):
                raise ValueError(f"{label}: desempate incompleto o sin desacuerdo")
            if agreement == "desacuerdo" and not _nonempty(record["disagreement_reason"]):
                raise ValueError(f"{label}: falta disagreement_reason")
            if agreement == "acuerdo" and record["disagreement_reason"] is not None:
                raise ValueError(f"{label}: no hay desacuerdo que justificar")
            if status == "decidido" and agreement == "desacuerdo" and not has_tie:
                raise ValueError(f"{label}: falta desempate")
        if status == "decidido":
            if record["final_targets"] is None or record["final_decision_by"] != "usuario":
                raise ValueError(f"{label}: falta decisión final del usuario")
        elif record["final_targets"] is not None or record["final_decision_by"] is not None:
            raise ValueError(f"{label}: decisión final prematura")
        if status == "borrador" and record["disagreement_reason"] is not None:
            raise ValueError(f"{label}: desacuerdo prematuro")


def merge_records(
    existing: list[dict[str, Any]],
    incoming: Any,
    valid_ids: set[str],
    previous_queries: set[str],
) -> list[dict[str, Any]]:
    if not isinstance(incoming, list) or not incoming:
        raise ValueError("La respuesta debe ser una lista JSON no vacía de objetos")
    records = [dict(record) for record in existing]
    validate_records(records, valid_ids, previous_queries)
    by_id = {record["scenario_id"]: record for record in records}
    incoming_ids = set()
    for update in incoming:
        if not isinstance(update, dict) or set(update) - set(FIELDS):
            raise ValueError("La respuesta contiene campos desconocidos o no es un objeto")
        scenario_id = update.get("scenario_id")
        if not _nonempty(scenario_id) or scenario_id in incoming_ids:
            raise ValueError("La respuesta contiene un scenario_id inválido o duplicado")
        incoming_ids.add(scenario_id)
        if scenario_id not in by_id:
            record = {field: None for field in FIELDS}
            record.update({"source": "synthetic_llm", "review_status": "borrador", "agreement": "n/a"})
            record.update(update)
            records.append(record)
            by_id[scenario_id] = record
            continue
        current = by_id[scenario_id]
        if current["review_status"] == "decidido":
            raise ValueError(f"{scenario_id}: una decisión final no se puede sobrescribir")
        for field, value in update.items():
            old = current[field]
            if field == "review_status":
                if not isinstance(value, str) or value not in STAGES or STAGES[value] < STAGES[old]:
                    raise ValueError(f"{scenario_id}: transición de estado no válida")
            elif field == "agreement" and old == "n/a":
                pass
            elif old is not None and value != old:
                raise ValueError(f"{scenario_id}: {field} ya está registrado")
            current[field] = value
    validate_records(records, valid_ids, previous_queries)
    return records


def _jsonl(records: Sequence[Mapping[str, Any]]) -> str:
    return "".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n" for item in records)


def import_json(
    source: Path, master: Path, valid_ids: set[str], previous_queries: set[str]
) -> int:
    initial = master.read_bytes() if master.exists() else None
    existing = _read_jsonl(master) if initial is not None else []
    try:
        incoming = json.loads(source.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("La respuesta del modelo no es JSON válido") from exc
    records = merge_records(existing, incoming, valid_ids, previous_queries)
    master.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=master.parent, delete=False
        ) as out:
            name = Path(out.name)
            out.write(_jsonl(records))
        current = master.read_bytes() if master.exists() else None
        if current != initial:
            raise ValueError("El registro cambió durante la importación; no se ha sobrescrito")
        os.replace(name, master)
        name = None
    finally:
        if name is not None:
            name.unlink()
    return len(records)


def export_benchmark(
    records: list[dict[str, Any]], valid_ids: set[str], previous_queries: set[str],
    snapshot_sha256: str, output: Path,
) -> int:
    validate_records(records, valid_ids, previous_queries)
    if len(records) != 30 or any(record["review_status"] != "decidido" for record in records):
        raise ValueError("La exportación requiere los 30 escenarios decididos")
    if Counter(record["language"] for record in records) != {"es": 10, "en": 10, "ru": 10}:
        raise ValueError("Se requieren 10 escenarios por idioma")
    categories = Counter(record["category"] for record in records)
    if set(categories) != CATEGORIES or max(categories.values()) > 4:
        raise ValueError("Cada categoría debe aparecer entre una y cuatro veces")
    exported = []
    for record in records:
        exported.append({
            "id": record["scenario_id"],
            "question": record["query_text"],
            "lang": record["language"],
            "category": record["category"],
            "relevant_chunk_ids": record["final_targets"],
            "metadata": {
                "b28": dict(record),
                "snapshot_sha256": snapshot_sha256,
                "dataset_type": "synthetic_llm_independently_reviewed",
                "official_evaluation_eligible": False,
                "used_for_official_metrics": False,
            },
        })
    with output.open("x", encoding="utf-8", newline="\n") as out:
        out.write(_jsonl(exported))
    return len(exported)


def _corpus_text(records: Sequence[Mapping[str, str]]) -> str:
    return "\n".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        for record in records
    )


def _pack(prefix: str, records: Sequence[Mapping[str, str]]) -> list[str]:
    full = prefix + "\nFRAGMENTOS:\n" + _corpus_text(records) + "\n"
    if len(full) <= MAX_PACKET:
        return [full]
    groups: dict[str, list[Mapping[str, str]]] = {}
    for record in records:
        groups.setdefault(record["source"], []).append(record)
    packets = []
    for source in sorted(groups):
        packet = prefix + "\nFRAGMENTOS DE UNA FUENTE:\n" + _corpus_text(groups[source]) + "\n"
        if len(packet) > MAX_PACKET:
            raise ValueError("Una fuente y las instrucciones superan 60000 caracteres")
        packets.append(packet)
    return packets


def generation_packets(corpus: Sequence[Mapping[str, str]]) -> list[str]:
    prefix = (
        "Genera escenarios sintéticos nuevos para revisión independiente. No uses resultados "
        "del sistema. Devuelve una lista JSON con scenario_id, language, category, case_type, "
        "profile, query_text, generator_model, generator_date y generator_intended_targets. "
        "Los targets deben ser IDs del corpus y no pueden estar vacíos. "
        "No redactes una respuesta al usuario. Idiomas: es, en, ru. Categorías: "
        + ", ".join(sorted(CATEGORIES))
        + ". Tipos: normal o ambiguo con fragmentos relevantes claros. Incluye perfiles de "
        "alumno nuevo y de segundo año, errores ortográficos y mezcla de español y ruso. "
        "Objetivo: 30 escenarios, 10 por idioma. Reparto categoría:idiomas: "
        "admin:es,en; communication:es,ru; cultural_adaptation:en,ru; documents:es,en; "
        "education:es,ru; finance:en,ru; food:es,en; health:es,ru; housing:en,ru; "
        "language:es,en; legal_rights:es,ru; migration:en,ru; safety:es,en; "
        "scholarships:es,ru; transport:en; visa:ru. Propón cuatro casos ambiguos: "
        "admin en es, documents en en, housing en ru y migration en en. "
        "Si recibes varios paquetes, usa todas las fuentes antes de completar la generación."
    )
    return _pack(prefix, corpus)


def blind_packets(query: str, corpus: Sequence[Mapping[str, str]]) -> list[str]:
    if not _nonempty(query):
        raise ValueError("La consulta está vacía")
    prefix = (
        "Revisa de forma independiente la consulta y selecciona los IDs de fragmentos "
        "relevantes. Si hay varios paquetes, considera todos antes de responder.\n"
        "QUERY_TEXT: " + json.dumps(query, ensure_ascii=False)
    )
    return _pack(prefix, corpus)


def tiebreak_packets(record: Mapping[str, Any], corpus: Sequence[Mapping[str, str]]) -> list[str]:
    if record["review_status"] != "revisado" or record["agreement"] != "desacuerdo":
        raise ValueError("El desempate requiere una revisión con desacuerdo")
    prefix = (
        "Resuelve independientemente la discrepancia usando todos los fragmentos. "
        "La decisión final corresponde al usuario.\nQUERY_TEXT: "
        + json.dumps(record["query_text"], ensure_ascii=False)
        + "\nPROPUESTA 1: " + json.dumps(record["generator_intended_targets"], ensure_ascii=False)
        + "\nPROPUESTA 2: " + json.dumps(record["blind_reviewer_targets"], ensure_ascii=False)
    )
    return _pack(prefix, corpus)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate")
    importer = sub.add_parser("import")
    importer.add_argument("response", type=Path)
    sub.add_parser("export")
    packet = sub.add_parser("packet")
    packet.add_argument("kind", choices=("generation", "blind", "tiebreak"))
    packet.add_argument("--scenario-id")
    packet.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        corpus, info = load_snapshot()
        valid_ids = {record["id"] for record in corpus}
        previous = existing_queries()
        records = _read_jsonl(MASTER)
        validate_records(records, valid_ids, previous)
        if args.command == "validate":
            print(f"Registros válidos: {len(records)}")
        elif args.command == "import":
            print(f"Registros tras importar: {import_json(args.response, MASTER, valid_ids, previous)}")
        elif args.command == "export":
            print(f"Registros exportados: {export_benchmark(records, valid_ids, previous, info['sha256'], BENCHMARK)}")
        else:
            if args.kind == "generation":
                if args.scenario_id is not None:
                    raise ValueError("generation no acepta scenario-id")
                packets = generation_packets(corpus)
            else:
                matches = [item for item in records if item["scenario_id"] == args.scenario_id]
                if len(matches) != 1:
                    raise ValueError("scenario-id no encontrado")
                item = matches[0]
                packets = blind_packets(item["query_text"], corpus) if args.kind == "blind" else tiebreak_packets(item, corpus)
            args.output_dir.mkdir(parents=True, exist_ok=True)
            for index, text in enumerate(packets, 1):
                path = args.output_dir / f"b28-{args.kind}-{index:02}.txt"
                with path.open("x", encoding="utf-8", newline="\n") as out:
                    out.write(text)
                print(f"{path}: SHA-256 {hashlib.sha256(text.encode('utf-8')).hexdigest()}")
            if len(packets) > 1:
                print("Corpus dividido por fuente: deben utilizarse todos los paquetes.")
                joined = "".join(packets).encode("utf-8")
                print(f"SHA-256 de paquetes concatenados en orden: {hashlib.sha256(joined).hexdigest()}")
    except (OSError, ValueError, KeyError) as exc:
        print(f"Error B28: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
