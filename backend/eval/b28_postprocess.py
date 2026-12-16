"""Postprocess saved exploratory B28 retrieval traces without running retrieval."""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.benchmark import benchmark_sha256, load_benchmark
from eval.evaluator import compute_metrics

ROOT = Path(__file__).resolve().parents[2]
B28_DIR = ROOT / "data" / "eval" / "b28"
CUTOFFS = (3, 5, 10)
LABEL = "Resultados exploratorios, no oficiales"


def _read_report(directory: Path) -> dict[str, Any]:
    if not directory.is_dir():
        raise ValueError(f"Directorio de resultados inexistente: {directory}")
    reports = []
    for path in sorted(directory.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and {"run", "benchmark", "results"} <= payload.keys():
            reports.append(payload)
    if len(reports) != 1:
        raise ValueError(f"Se requiere un único informe del evaluador; encontrados: {len(reports)}")
    return reports[0]


def _registry(path: Path) -> dict[str, dict[str, Any]]:
    records = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        scenario_id = record["scenario_id"]
        if not isinstance(scenario_id, str) or not scenario_id.strip() or scenario_id in records:
            raise ValueError(f"scenario_id inválido o duplicado en registro: {scenario_id!r}")
        records[scenario_id] = record
    if not records:
        raise ValueError("Registro de escenarios vacío")
    return records


def build_report(
    results_dir: Path, benchmark_path: Path, registry_path: Path,
    snapshot_path: Path, commit: str,
) -> dict[str, Any]:
    """Validate saved traces and calculate B28 metrics; never execute a retriever."""
    if not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
        raise ValueError("B28_COMMIT debe contener un hash Git completo de 40 caracteres")
    report = _read_report(results_dir)
    actual_hash = benchmark_sha256(benchmark_path)
    if report["benchmark"].get("sha256") != actual_hash:
        raise ValueError("SHA-256 del benchmark no coincide con el informe")
    snapshot_hash = benchmark_sha256(snapshot_path)
    items = load_benchmark(benchmark_path)
    if not items:
        raise ValueError("Benchmark vacío")
    registry = _registry(registry_path)
    item_ids = {item.id for item in items}
    if item_ids != set(registry):
        raise ValueError("Los IDs del benchmark y del registro no coinciden")
    for item in items:
        record = registry[item.id]
        metadata = item.metadata
        if (
            not isinstance(metadata, dict)
            or metadata.get("official_evaluation_eligible") is not False
            or metadata.get("used_for_official_metrics") is not False
            or metadata.get("snapshot_sha256") != snapshot_hash
        ):
            raise ValueError(f"{item.id}: indicadores exploratorios o hash de instantánea inválidos")
        if (
            record.get("review_status") != "decidido"
            or record.get("language") != item.lang
            or record.get("category") != item.category
            or record.get("query_text") != item.question
            or record.get("final_targets") != item.relevant_chunk_ids
            or not isinstance(record.get("case_type"), str)
            or not record["case_type"].strip()
            or not isinstance(record.get("profile"), str)
            or not record["profile"].strip()
        ):
            raise ValueError(f"{item.id}: registro y benchmark no coinciden")

    run = report["run"]
    if run.get("git_commit") is not None and run["git_commit"].lower() != commit.lower():
        raise ValueError("B28_COMMIT no coincide con el commit del informe")
    seed = run.get("seed")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("Falta semilla válida en el informe")
    if not isinstance(run.get("k"), list) or not any(
        isinstance(k, int) and not isinstance(k, bool) and k >= 10 for k in run["k"]
    ):
        raise ValueError("Las trazas deben haberse generado con un corte de al menos 10")
    requested = run.get("requested_methods")
    results = report["results"]
    if not isinstance(requested, list) or not requested or not isinstance(results, list):
        raise ValueError("Faltan métodos solicitados o resultados")
    methods = {}
    for result in results:
        name = result["method"]
        if not isinstance(name, str) or not name.strip() or name in methods:
            raise ValueError(f"Método inválido o duplicado: {name!r}")
        if result.get("status") != "completed":
            raise ValueError(f"{name}: método no completado")
        if result.get("errors") or result.get("activation_error") or result.get("retrieval_error_count", 0):
            raise ValueError(f"{name}: errores registrados en resultados")
        queries = result.get("queries")
        if not isinstance(queries, list):
            raise ValueError(f"{name}: faltan trazas")
        traces = {}
        for trace in queries:
            scenario_id = trace["id"]
            if scenario_id in traces:
                raise ValueError(f"{name}: escenario duplicado {scenario_id}")
            traces[scenario_id] = trace
        if set(traces) != item_ids:
            raise ValueError(f"{name}: escenarios ausentes o adicionales: {sorted(item_ids ^ set(traces))}")
        rows = []
        for item in items:
            trace = traces[item.id]
            if trace.get("error") or trace.get("status") not in {"evaluated", "empty_results"}:
                raise ValueError(f"{name}/{item.id}: error o estado inválido en traza")
            if (
                trace.get("question") != item.question
                or trace.get("language") != item.lang
                or trace.get("category") != item.category
                or trace.get("relevant_chunk_ids") != item.relevant_chunk_ids
            ):
                raise ValueError(f"{name}/{item.id}: traza y benchmark no coinciden")
            ranking = trace.get("ranking")
            if not isinstance(ranking, list):
                raise ValueError(f"{name}/{item.id}: ranking inválido")
            retrieved = []
            for rank, entry in enumerate(ranking, 1):
                chunk_id = entry.get("chunk_id")
                if entry.get("rank") != rank or not isinstance(chunk_id, str) or not chunk_id.strip() or chunk_id in retrieved:
                    raise ValueError(f"{name}/{item.id}: ranking duplicado o inválido")
                retrieved.append(chunk_id)
            if (trace["status"] == "empty_results") != (not retrieved):
                raise ValueError(f"{name}/{item.id}: estado inconsistente con ranking")
            relevant = item.relevant_chunk_ids
            metrics = compute_metrics(retrieved, relevant, CUTOFFS)
            for k in CUTOFFS:
                metrics[f"FullCoverage@{k}"] = float(set(relevant) <= set(retrieved[:k]))
            ranks = {target: retrieved.index(target) + 1 if target in retrieved else "ausente" for target in relevant}
            rows.append({
                "id": item.id, "language": item.lang, "category": item.category,
                "case_type": registry[item.id]["case_type"], "profile": registry[item.id]["profile"],
                "expected_targets": relevant, "target_ranks": ranks,
                "missing_targets": [target for target, rank in ranks.items() if rank == "ausente"],
                "metrics": metrics,
            })
        groups: dict[str, dict[str, Any]] = {}
        for field in ("language", "category", "case_type", "profile"):
            buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for row in rows:
                buckets[row[field]].append(row)
            groups[field] = {key: _average(bucket) for key, bucket in sorted(buckets.items())}
        methods[name] = {"status": "completed", "aggregate": _average(rows), "groups": groups, "scenarios": rows}
    if len(requested) != len(set(requested)) or set(requested) != set(methods):
        raise ValueError("Métodos solicitados y métodos del informe no coinciden")
    live_hash = report.get("corpus", {}).get("sha256")
    if live_hash is not None and (not isinstance(live_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", live_hash)):
        raise ValueError("Hash del corpus vivo inválido")
    provenance = {
        "label": LABEL, "commit": commit.lower(), "benchmark_sha256": actual_hash,
        "snapshot_sha256": snapshot_hash, "live_corpus_sha256": live_hash,
        "methods": {name: "completed" for name in methods}, "seed": seed,
        "official_evaluation_eligible": False, "used_for_official_metrics": False,
    }
    return {"provenance": provenance, "cutoffs": list(CUTOFFS), "methods": methods}


def _average(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "query_count": len(rows),
        "metrics": {
            key: sum(row["metrics"][key] for row in rows) / len(rows)
            for key in rows[0]["metrics"]
        },
    }


def write_report(report: dict[str, Any], output_dir: Path) -> None:
    """Write all output formats in a new directory outside the frozen B28 tree."""
    output = output_dir.resolve()
    if output == B28_DIR.resolve() or output.is_relative_to(B28_DIR.resolve()):
        raise ValueError("El destino no puede estar dentro de data/eval/b28")
    output.mkdir(parents=True, exist_ok=False)
    provenance = report["provenance"]
    (output / "b28_summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    fields = ["provenance", "method", "scope", "group", "query_count", "scenario_id",
              "expected_targets", "target_ranks", "missing_targets", "metrics"]
    with (output / "b28_summary.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for method, result in report["methods"].items():
            common = {"provenance": json.dumps(provenance, ensure_ascii=False), "method": method}
            for scope, groups in [("overall", {"all": result["aggregate"]}), *result["groups"].items()]:
                for group, values in groups.items():
                    writer.writerow({**common, "scope": scope, "group": group,
                                     "query_count": values["query_count"],
                                     "metrics": json.dumps(values["metrics"], ensure_ascii=False)})
            for row in result["scenarios"]:
                writer.writerow({**common, "scope": "scenario", "scenario_id": row["id"],
                                 "expected_targets": json.dumps(row["expected_targets"], ensure_ascii=False),
                                 "target_ranks": json.dumps(row["target_ranks"], ensure_ascii=False),
                                 "missing_targets": json.dumps(row["missing_targets"], ensure_ascii=False),
                                 "metrics": json.dumps(row["metrics"], ensure_ascii=False)})
    def cell(value: Any) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")

    lines = [f"# {LABEL}", "", "## Procedencia", "", "```json",
             json.dumps(provenance, ensure_ascii=False, indent=2), "```", ""]
    for method, result in report["methods"].items():
        lines += [f"## {cell(method)}", "", "| Desglose | Grupo | N | Métricas |",
                  "|---|---|---:|---|"]
        for scope, groups in [("global", {"todos": result["aggregate"]}), *result["groups"].items()]:
            for group, values in groups.items():
                metrics = ", ".join(f"{key}={value:.6f}" for key, value in values["metrics"].items())
                lines.append(f"| {cell(scope)} | {cell(group)} | {values['query_count']} | {cell(metrics)} |")
        lines += ["", "| Escenario | Destinos esperados y rangos | Ausentes |", "|---|---|---|"]
        for row in result["scenarios"]:
            ranks = ", ".join(f"{key}: {rank}" for key, rank in row["target_ranks"].items())
            lines.append(f"| {cell(row['id'])} | {cell(ranks)} | {cell(', '.join(row['missing_targets']) or 'ninguno')} |")
        lines.append("")
    (output / "b28_summary.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, required=True)
    parser.add_argument("--benchmark", type=Path, default=B28_DIR / "b28_benchmark.jsonl")
    parser.add_argument("--registry", type=Path, default=B28_DIR / "b28_scenarios.jsonl")
    parser.add_argument("--snapshot", type=Path, default=B28_DIR / "corpus_snapshot.jsonl")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = build_report(args.results_dir, args.benchmark, args.registry, args.snapshot, os.environ.get("B28_COMMIT", ""))
        write_report(report, args.output_dir)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Error de posproceso B28: {exc}", file=sys.stderr)
        return 1
    print(f"{LABEL}: {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
