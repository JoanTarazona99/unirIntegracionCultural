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
    "final_targets", "final_decision_by", "final_decision_date",
    "disagreement_reason", "source",
    "review_status", "generator_prompt_sha256", "blind_reviewer_prompt_sha256",
    "tiebreak_prompt_sha256", "tiebreak_reason",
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
    errors: list[str] = []
    for index, record in enumerate(records, 1):
        label = f"registro {index}"
        if not isinstance(record, Mapping):
            errors.append(f"{label}: se requiere un objeto")
            continue
        missing_fields = set(FIELDS) - set(record)
        unknown_fields = set(record) - set(FIELDS)
        legacy_optional = {"tiebreak_reason", "final_decision_date"}
        if unknown_fields or not missing_fields <= legacy_optional:
            errors.append(f"{label}: campos ausentes o no admitidos")
        record = {**{field: None for field in FIELDS}, **record}
        if _nonempty(record["scenario_id"]):
            label = f"{label} ({record['scenario_id']})"
        def error(message: str) -> None:
            errors.append(f"{label}: {message}")

        scenario_id = record["scenario_id"]
        if not _nonempty(scenario_id) or scenario_id in seen_ids:
            error("scenario_id vacío o duplicado")
        if _nonempty(scenario_id):
            seen_ids.add(scenario_id)
        if (
            not isinstance(record["language"], str)
            or record["language"] not in LANGUAGES
            or not isinstance(record["category"], str)
            or record["category"] not in CATEGORIES
        ):
            error("idioma o categoría no válidos")
        if not isinstance(record["case_type"], str) or record["case_type"] not in {"normal", "ambiguo"}:
            error("case_type no válido")
        if not _nonempty(record["profile"]):
            error("profile debe ser texto no vacío")
        query = record["query_text"]
        if not _nonempty(query):
            error("query_text vacío")
        else:
            normalized = normalize_query(query)
            if normalized in previous_queries or normalized in seen_queries:
                error("query_text duplicado")
            seen_queries.add(normalized)
        if (
            record["source"] != "synthetic_llm"
            or not isinstance(record["review_status"], str)
            or record["review_status"] not in STAGES
        ):
            error("source o review_status no válidos")
        if not _nonempty(record["generator_model"]) or not _date(record["generator_date"]):
            error("modelo o fecha del generador no válidos")
        if not _sha(record["generator_prompt_sha256"]):
            error("falta SHA-256 del prompt de generación")
        valid_targets: dict[str, bool] = {}
        for field in TARGETS:
            targets = record[field]
            if targets is None and field != "generator_intended_targets":
                valid_targets[field] = False
                continue
            valid_targets[field] = not (
                not isinstance(targets, list)
                or not targets
                or not all(_nonempty(item) and item in valid_ids for item in targets)
                or len(targets) != len(set(targets))
            )
            if not valid_targets[field]:
                error(f"{field} debe contener IDs únicos existentes")
        status = record["review_status"]
        blind_fields = (
            "blind_reviewer_model", "blind_reviewer_date", "blind_reviewer_targets",
            "blind_reviewer_prompt_sha256",
        )
        tie_fields = (
            "tiebreak_model", "tiebreak_date", "tiebreak_targets",
            "tiebreak_prompt_sha256", "tiebreak_reason",
        )
        if status == "borrador":
            if any(record[field] is not None for field in blind_fields + tie_fields):
                error("borrador no puede contener revisión")
            if record["agreement"] != "n/a":
                error("agreement debe ser n/a")
        elif status in ("revisado", "decidido"):
            if (
                not _nonempty(record["blind_reviewer_model"])
                or not _date(record["blind_reviewer_date"])
                or not valid_targets["blind_reviewer_targets"]
                or not _sha(record["blind_reviewer_prompt_sha256"])
                or record["blind_reviewer_model"] == record["generator_model"]
            ):
                error("revisión ciega incompleta")
            agreement = None
            if valid_targets["generator_intended_targets"] and valid_targets["blind_reviewer_targets"]:
                agreement = (
                    "acuerdo" if set(record["generator_intended_targets"])
                    == set(record["blind_reviewer_targets"]) else "desacuerdo"
                )
                if record["agreement"] != agreement:
                    error("agreement no coincide con las propuestas")
            has_tie = any(record[field] is not None for field in tie_fields)
            if has_tie and (
                agreement != "desacuerdo"
                or not _nonempty(record["tiebreak_model"])
                or not _date(record["tiebreak_date"])
                or not valid_targets["tiebreak_targets"]
                or not _sha(record["tiebreak_prompt_sha256"])
                or not _nonempty(record["tiebreak_reason"])
                or record["tiebreak_model"] == record["generator_model"]
                or record["tiebreak_model"] == record["blind_reviewer_model"]
            ):
                error("desempate incompleto o sin desacuerdo")
            if record["disagreement_reason"] is not None and not _nonempty(record["disagreement_reason"]):
                error("disagreement_reason debe ser texto no vacío")
            if agreement == "acuerdo" and record["disagreement_reason"] is not None:
                error("no hay desacuerdo que justificar")
            if status == "decidido" and agreement == "desacuerdo" and not (
                has_tie or _nonempty(record["disagreement_reason"])
            ):
                error("falta desempate o motivo del usuario")
        if status == "decidido":
            if not valid_targets["final_targets"] or record["final_decision_by"] != "usuario":
                error("falta decisión final del usuario")
        elif record["final_targets"] is not None or record["final_decision_by"] is not None:
            error("decisión final prematura")
        if status == "decidido":
            if not _date(record["final_decision_date"]):
                error("falta fecha de decisión final válida")
        elif record["final_decision_date"] is not None:
            error("fecha de decisión prematura")
        if status == "borrador" and record["disagreement_reason"] is not None:
            error("desacuerdo prematuro")
    if errors:
        raise ValueError("\n".join(errors))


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
    for record in records:
        record.setdefault("tiebreak_reason", None)
        record.setdefault("final_decision_date", None)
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
        "profile (texto no vacío), query_text, generator_model, generator_date y generator_intended_targets. "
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


def blind_batch_packets(
    records: Sequence[Mapping[str, Any]], corpus: Sequence[Mapping[str, str]]
) -> list[str]:
    if not records:
        raise ValueError("No hay escenarios para revisar")
    instruction = (
        "Revisa de forma independiente cada consulta y selecciona los IDs de fragmentos "
        "relevantes. Devuelve cada scenario_id y sus IDs propuestos.\nCONSULTAS:\n"
    )
    suffix = "\nFRAGMENTOS:\n" + _corpus_text(corpus) + "\n"
    packets: list[str] = []
    batch: list[str] = []
    for record in records:
        if not _nonempty(record.get("scenario_id")) or not _nonempty(record.get("query_text")):
            raise ValueError("El escenario requiere scenario_id y query_text")
        query = json.dumps(
            {"scenario_id": record["scenario_id"], "query_text": record["query_text"]},
            ensure_ascii=False, separators=(",", ":"),
        )
        if len(instruction + "\n".join(batch + [query]) + suffix) > MAX_PACKET:
            if not batch:
                raise ValueError("Una consulta y el corpus superan 60000 caracteres")
            packets.append(instruction + "\n".join(batch) + suffix)
            batch = []
        if len(instruction + query + suffix) > MAX_PACKET:
            raise ValueError("Una consulta y el corpus superan 60000 caracteres")
        batch.append(query)
    if batch:
        packets.append(instruction + "\n".join(batch) + suffix)
    return packets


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


def tiebreak_batch_packets(
    records: Sequence[Mapping[str, Any]], corpus: Sequence[Mapping[str, str]]
) -> list[str]:
    selected = sorted(
        (record for record in records if record["review_status"] == "revisado"
         and record["agreement"] == "desacuerdo"),
        key=lambda record: record["scenario_id"],
    )
    if not selected:
        raise ValueError("No hay escenarios revisados con desacuerdo")
    instruction = (
        "Resuelve independientemente cada discrepancia usando todos los fragmentos. "
        "La decisión final corresponde al usuario.\nESCENARIOS:\n"
    )
    suffix = "\nFRAGMENTOS:\n" + _corpus_text(corpus) + "\n"
    packets: list[str] = []
    batch: list[str] = []
    for index, record in enumerate(selected):
        proposals = (record["generator_intended_targets"], record["blind_reviewer_targets"])
        if index % 2:
            proposals = proposals[::-1]
        scenario = json.dumps({
            "scenario_id": record["scenario_id"], "query_text": record["query_text"],
            "A": proposals[0], "B": proposals[1],
        }, ensure_ascii=False, separators=(",", ":"))
        if len(instruction + "\n".join(batch + [scenario]) + suffix) > MAX_PACKET:
            if not batch:
                raise ValueError("Un escenario y el corpus superan 60000 caracteres")
            packets.append(instruction + "\n".join(batch) + suffix)
            batch = []
        if len(instruction + scenario + suffix) > MAX_PACKET:
            raise ValueError("Un escenario y el corpus superan 60000 caracteres")
        batch.append(scenario)
    if batch:
        packets.append(instruction + "\n".join(batch) + suffix)
    return packets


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
    packet.add_argument("--all-scenarios", action="store_true")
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
                if args.scenario_id is not None or args.all_scenarios:
                    raise ValueError("generation no acepta selección de escenarios")
                packets = generation_packets(corpus)
            elif args.all_scenarios:
                if args.kind not in ("blind", "tiebreak") or args.scenario_id is not None:
                    raise ValueError("--all-scenarios requiere blind o tiebreak sin scenario-id")
                packets = (blind_batch_packets(records, corpus) if args.kind == "blind"
                           else tiebreak_batch_packets(records, corpus))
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
                if args.all_scenarios:
                    print("Consultas divididas por escenario: deben utilizarse todos los paquetes.")
                else:
                    print("Corpus dividido por fuente: deben utilizarse todos los paquetes.")
                joined = "".join(packets).encode("utf-8")
                print(f"SHA-256 de paquetes concatenados en orden: {hashlib.sha256(joined).hexdigest()}")
    except (OSError, ValueError, KeyError) as exc:
        print(f"Error B28: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
