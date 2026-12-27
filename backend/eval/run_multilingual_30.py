"""Dedicated, fail-closed launcher for the exploratory 30-query protocol."""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import math
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from eval import run_multilingual_60 as shared
from eval.benchmark import load_benchmark, summarize_benchmark
from eval.evaluator import compute_metrics, evaluate_retriever, write_results
from eval.retrieval_evaluation import (
    _finalize_method_result,
    _unavailable_reason,
    _validate_gold_ids,
)

LANGUAGES = {"es": 10, "en": 10, "ru": 10}
CATEGORIES = {"migracion", "academico", "vivienda", "salud", "vida_diaria"}
TYPES = {"directa": 6, "reformulada": 2, "multidestino": 2}
RELATIONS = {"single": 8, "alternative_answers": 1, "joint_requirements": 1}
EXECUTION_BRANCH = "feature/neural-retrieval-evaluation"


def _verify_execution_context_30(approved_sha: str) -> None:
    if os.name != "nt" or os.path.normcase(os.path.abspath(sys.executable)) != os.path.normcase(
        os.path.abspath(str(shared.NEURAL_PYTHON))
    ):
        raise RuntimeError("The dedicated Windows neural evaluation interpreter is required")
    if not isinstance(approved_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", approved_sha):
        raise ValueError("A separately approved full execution commit SHA is required")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=shared._ROOT, check=True, capture_output=True, text=True
        ).stdout.strip()

    if git("branch", "--show-current") != EXECUTION_BRANCH:
        raise ValueError("Branch differs from the required 30-query evaluation branch")
    if git("rev-parse", "HEAD") != approved_sha:
        raise ValueError("HEAD differs from the separately approved execution SHA")
    if git("status", "--porcelain=v1", "--untracked-files=all"):
        raise ValueError("The execution worktree and index must be clean")
    subprocess.run(["git", "diff", "--check"], cwd=shared._ROOT, check=True)


def _validate_metadata(item):
    metadata = item.metadata
    if not isinstance(metadata, dict):
        raise ValueError("Invalid candidate metadata")
    family = metadata.get("family_id")
    kind = metadata.get("type")
    relation = metadata.get("relevance_relation")
    ids = item.relevant_chunk_ids
    if not isinstance(family, str) or not family.startswith("NV-"):
        raise ValueError("Invalid family ID")
    if not item.id.startswith("NV-") or item.category not in CATEGORIES:
        raise ValueError("Invalid case ID or category")
    if kind not in TYPES or relation not in RELATIONS:
        raise ValueError("Invalid case type or relevance relation")
    if (kind == "multidestino") != (relation != "single"):
        raise ValueError("Type and relevance relation disagree")
    if len(ids) != len(set(ids)) or (len(ids) != 1 if relation == "single" else len(ids) < 2):
        raise ValueError("Invalid relevant IDs for relation")
    justifications = metadata.get("relevance_justifications")
    if not isinstance(justifications, dict) or set(justifications) != set(ids) or any(
        not isinstance(value, str) or not value.strip() for value in justifications.values()
    ):
        raise ValueError("Invalid relevance justifications")
    parts = metadata.get("required_parts")
    if relation == "joint_requirements":
        if not isinstance(parts, dict) or len(parts) < 2:
            raise ValueError("Invalid required_parts")
        for name, part_ids in parts.items():
            if (
                not isinstance(name, str)
                or not name.strip()
                or not isinstance(part_ids, list)
                or len(part_ids) != 1
                or not isinstance(part_ids[0], str)
                or not part_ids[0]
            ):
                raise ValueError("Invalid required_parts")
        part_ids = [value[0] for value in parts.values()]
        if set(part_ids) != set(ids):
            raise ValueError("Invalid required_parts")
    elif parts is not None:
        raise ValueError("Unexpected required_parts")


def _validate_items(items):
    if len(items) != 30 or len({item.id for item in items}) != 30:
        raise ValueError("Expected 30 unique cases")
    if Counter(item.lang for item in items) != LANGUAGES:
        raise ValueError("Expected 10 cases per language")
    families = defaultdict(list)
    for item in items:
        _validate_metadata(item)
        families[item.metadata["family_id"]].append(item)
    if len(families) != 10:
        raise ValueError("Expected 10 families")
    for group in families.values():
        if Counter(item.lang for item in group) != {"es": 1, "en": 1, "ru": 1}:
            raise ValueError("Each family must contain three languages")
        def signature(item):
            meta = item.metadata
            return (
                item.category, meta["type"], meta["relevance_relation"],
                tuple(item.relevant_chunk_ids),
                json.dumps(meta.get("required_parts"), sort_keys=True),
            )
        if len({signature(item) for item in group}) != 1:
            raise ValueError("Family metadata differs by language")
    representatives = [group[0] for group in families.values()]
    if (
        Counter(item.category for item in representatives) != {key: 2 for key in CATEGORIES}
        or Counter(item.metadata["type"] for item in representatives) != TYPES
        or Counter(item.metadata["relevance_relation"] for item in representatives) != RELATIONS
    ):
        raise ValueError("Candidate quotas do not match protocol")


def _check_result(method, result, items, chunks):
    queries = result.get("queries", [])
    expected = {item.id: item for item in items}
    actual_ids = [query.get("id") for query in queries]
    grouped = result.get("by_language", {})
    if (
        result.get("method") != method
        or result.get("status") != "completed"
        or result.get("effective_method") != method
        or result.get("query_count") != 30
        or result.get("evaluated_query_count") != 30
        or result.get("retrieval_error_count") != 0
        or result.get("fallback_count") != 0
        or result.get("reranker_active")
        or result.get("reranker_prediction_count") != 0
        or len(queries) != 30
        or len(set(actual_ids)) != 30
        or set(actual_ids) != set(expected)
        or Counter(query.get("language") for query in queries) != LANGUAGES
        or set(grouped) != set(LANGUAGES)
        or any(grouped[lang].get("query_count") != count for lang, count in LANGUAGES.items())
        or (method in {"dense", "hybrid"} and result.get("dense_active") is not True)
    ):
        raise RuntimeError(f"Incomplete or invalid method result: {method}")
    chunk_ids = {chunk.id for chunk in chunks}
    for query in queries:
        item = expected[query["id"]]
        ranking = query.get("ranking")
        if (
            query.get("language") != item.lang
            or query.get("category") != item.category
            or query.get("relevant_chunk_ids") != item.relevant_chunk_ids
            or query.get("status") not in {"evaluated", "empty_results"}
            or query.get("error") is not None
            or not isinstance(ranking, list)
            or len(ranking) > 10
        ):
            raise RuntimeError(f"Invalid trace: {method}")
        seen = set()
        for index, row in enumerate(ranking, 1):
            if not isinstance(row, dict):
                raise RuntimeError(f"Invalid ranking: {method}")
            chunk_id, score = row.get("chunk_id"), row.get("score")
            if (
                chunk_id not in chunk_ids or chunk_id in seen or row.get("rank") != index
                or isinstance(score, bool) or not isinstance(score, (int, float))
                or not math.isfinite(score)
            ):
                raise RuntimeError(f"Invalid ranking: {method}")
            seen.add(chunk_id)
        metrics = query.get("metrics")
        if not isinstance(metrics, dict) or any(
            isinstance(metrics.get(key), bool)
            or not isinstance(metrics.get(key), (int, float))
            or not math.isfinite(metrics[key])
            or not 0 <= metrics[key] <= 1
            for key in ("Hit@10", "Recall@10", "MRR@10", "nDCG@10")
        ):
            raise RuntimeError(f"Invalid conventional metrics: {method}")
        recalculated = compute_metrics(
            [row["chunk_id"] for row in ranking], item.relevant_chunk_ids, [10]
        )
        if any(
            not math.isclose(metrics[key], recalculated[key], rel_tol=1e-12, abs_tol=1e-12)
            for key in ("Hit@10", "Recall@10", "MRR@10", "nDCG@10")
        ):
            raise RuntimeError(f"Conventional metrics differ from ranking: {method}")


def _score_case(item, ranking):
    _validate_metadata(item)
    retrieved = {row["chunk_id"] for row in ranking[:10]}
    ids = set(item.relevant_chunk_ids)
    relation = item.metadata["relevance_relation"]
    covered_parts = {}
    if relation == "joint_requirements":
        covered_parts = {
            name: part_ids[0] in retrieved
            for name, part_ids in item.metadata["required_parts"].items()
        }
        success = ids <= retrieved
    else:
        success = bool(ids & retrieved)
    return {"success_at_10": success, "covered_parts": covered_parts}


def _aggregate(rows):
    return {
        "query_count": len(rows),
        "success_count": sum(row["success_at_10"] for row in rows),
        "success_rate": sum(row["success_at_10"] for row in rows) / len(rows),
        "conventional_metrics": {
            key: sum(row["conventional_metrics"][key] for row in rows) / len(rows)
            for key in ("Hit@10", "Recall@10", "MRR@10", "nDCG@10")
        },
    }


def _score_results(results, items):
    by_id = {item.id: item for item in items}
    if len(by_id) != 30 or len(results) != 4 or {r["method"] for r in results} != set(shared.METHODS):
        raise ValueError("Invalid methods or candidate IDs for scoring")
    output = {}
    for result in results:
        queries = result["queries"]
        ids = [query["id"] for query in queries]
        if len(ids) != 30 or len(set(ids)) != 30 or set(ids) != set(by_id):
            raise ValueError("Missing or duplicate traces for scoring")
        rows = []
        for query in queries:
            item = by_id[query["id"]]
            scored = _score_case(item, query["ranking"])
            rows.append({
                "id": item.id, "family": item.metadata["family_id"], "language": item.lang,
                "category": item.category, "type": item.metadata["type"],
                "relation": item.metadata["relevance_relation"],
                "conventional_metrics": {
                    key: query["metrics"][key]
                    for key in ("Hit@10", "Recall@10", "MRR@10", "nDCG@10")
                },
                **scored,
            })
        groups = {}
        for field in ("language", "category", "type", "relation"):
            groups[field] = {
                name: _aggregate([row for row in rows if row[field] == name])
                for name in sorted({row[field] for row in rows})
            }
        families = {}
        for family in sorted({row["family"] for row in rows}):
            group = [row for row in rows if row["family"] == family]
            if len(group) != 3 or {row["language"] for row in group} != set(LANGUAGES):
                raise ValueError("Incomplete family for scoring")
            families[family] = {
                "variant_count": 3,
                "success_count": sum(row["success_at_10"] for row in group),
                "variants": {row["language"]: row["success_at_10"] for row in group},
                "mean_success": sum(row["success_at_10"] for row in group) / 3,
                "conventional_metrics": _aggregate(group)["conventional_metrics"],
            }
        groups["family"] = families
        output[result["method"]] = {
            "queries": rows, "overall": _aggregate(rows), "groups": groups,
            "family_macro": {
                "family_count": len(families),
                "mean_success": sum(f["mean_success"] for f in families.values()) / len(families),
                "conventional_metrics": {
                    key: sum(f["conventional_metrics"][key] for f in families.values()) / len(families)
                    for key in ("Hit@10", "Recall@10", "MRR@10", "nDCG@10")
                },
            },
        }
    return output


def _validate_staged_trace_csv(path, report):
    results = report["results"]
    metric_names = sorted({
        metric for result in results for metric in result.get("aggregate", {})
    })
    fields = [
        "method", "id", "language", "category", "status", "first_relevant_rank",
        "relevant_chunk_ids", "retrieved_chunk_ids", "error", *metric_names,
    ]
    projection = io.StringIO(newline="")
    writer = csv.DictWriter(projection, fieldnames=fields)
    writer.writeheader()
    for result in results:
        for query in result["queries"]:
            row = {
                "method": result["method"],
                "id": query["id"],
                "language": query["language"],
                "category": query["category"],
                "status": query["status"],
                "first_relevant_rank": query["first_relevant_rank"],
                "relevant_chunk_ids": json.dumps(query["relevant_chunk_ids"], ensure_ascii=False),
                "retrieved_chunk_ids": json.dumps(
                    [entry["chunk_id"] for entry in query["ranking"]], ensure_ascii=False
                ),
                "error": query["error"],
            }
            row.update(query["metrics"] or {})
            writer.writerow(row)
    projection.seek(0)
    expected = list(csv.reader(projection, strict=True))
    try:
        with Path(path).open(encoding="utf-8", newline="") as handle:
            actual = list(csv.reader(handle, strict=True))
    except (csv.Error, UnicodeError):
        raise ValueError("Staged trace CSV has invalid encoding or syntax") from None
    if not actual or actual[0] != fields:
        raise ValueError("Staged trace CSV has an invalid header")
    if any(len(row) != len(fields) for row in actual[1:]):
        raise ValueError("Staged trace CSV has an invalid row shape")
    keys = [(row[0], row[1]) for row in actual[1:]]
    if len(keys) != len(set(keys)):
        raise ValueError("Staged trace CSV has duplicate keys")
    if len(actual) != len(expected):
        raise ValueError("Staged trace CSV has an invalid row count")
    if actual != expected:
        raise ValueError("Staged trace CSV differs from the validated report")


def run(args: argparse.Namespace) -> Path:
    if not args.accept_model_inventory:
        raise ValueError("Explicit acceptance of the model inventory is required")
    _verify_execution_context_30(args.approved_execution_sha)
    candidate, snapshot, protocol = Path(args.candidate), Path(args.snapshot), Path(args.protocol)
    model, inventory, output = Path(args.model_snapshot), Path(args.model_inventory), Path(args.output)
    for path in (candidate, snapshot, protocol, model, inventory, output):
        shared._require_local_path(path)
    staging, final = shared._output_paths(output)
    for path, digest in (
        (candidate, args.candidate_sha256), (snapshot, args.snapshot_sha256),
        (protocol, args.protocol_sha256),
    ):
        shared._require_hash(path, digest)
    shared._verify_model_inventory(model, inventory, args.model_inventory_sha256)
    items = load_benchmark(candidate)
    shared._require_hash(candidate, args.candidate_sha256)
    _validate_items(items)

    old_env = {name: os.environ.get(name) for name in shared.OFFLINE_ENV}
    cache_logger = logging.getLogger("retrieval.embedding_cache")
    old_level = cache_logger.level
    cache_logger.setLevel(logging.INFO)
    os.environ.update(shared.OFFLINE_ENV)
    try:
        with shared._network_guard() as attempts:
            library, chunks = shared._build_corpus()
            shared._abort_if_network_attempted(attempts)
            if shared._corpus_bytes(chunks) != snapshot.read_bytes():
                raise ValueError("Reconstructed corpus differs from snapshot")
            shared._require_hash(snapshot, args.snapshot_sha256)
            if len({chunk.id for chunk in chunks}) != len(chunks):
                raise ValueError("Duplicate corpus chunk IDs")
            _validate_gold_ids(items, chunks)
            results = []
            for method in shared.METHODS:
                shared._abort_if_network_attempted(attempts)
                if method in {"dense", "hybrid"}:
                    shared._verify_model_inventory(model, inventory, args.model_inventory_sha256)
                shared._abort_if_network_attempted(attempts)
                retriever = shared._build_method(method, library, chunks, model)
                shared._abort_if_network_attempted(attempts)
                if getattr(retriever, "reranker", None) is not None:
                    raise RuntimeError("Reranking is not permitted")
                reason = _unavailable_reason(method, retriever, items)
                if reason:
                    raise RuntimeError(f"{method}: {reason}")
                dense = retriever if method == "dense" else getattr(retriever, "dense", None)
                if method in {"dense", "hybrid"} and getattr(dense, "_model", None) is None:
                    raise RuntimeError(f"{method}: dense model was not loaded")
                result = evaluate_retriever(method, shared._GuardedRetriever(retriever, attempts), items, [10])
                shared._abort_if_network_attempted(attempts)
                result = _finalize_method_result(method, retriever, result, len(items))
                _check_result(method, result, items, chunks)
                for query in result["queries"]:
                    query.pop("question", None)
                results.append(result)
            scoring = _score_results(results, items)
            shared._abort_if_network_attempted(attempts)
            shared._verify_model_inventory(model, inventory, args.model_inventory_sha256)
            shared._require_hash(candidate, args.candidate_sha256)
            shared._require_hash(protocol, args.protocol_sha256)
            if any(os.environ.get(name) != value for name, value in shared.OFFLINE_ENV.items()):
                raise RuntimeError("Required offline environment was changed during evaluation")
            report = {
                "run": {
                    "run_id": "multilingual_30", "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                    "git_commit": args.approved_execution_sha, "requested_methods": list(shared.METHODS),
                    "k": [10], "network_controls": {
                        "environment": dict(shared.OFFLINE_ENV),
                        "blocked_python_interfaces": [
                            "socket.connect", "socket.connect_ex", "socket.create_connection",
                            "socket.getaddrinfo", "urllib.request.urlopen",
                        ],
                        "system_level": "no verificado a nivel del sistema",
                    },
                },
                "benchmark": {
                    "path": str(candidate), "sha256": args.candidate_sha256,
                    "selected_queries": summarize_benchmark(items),
                    "evaluation_dataset_type": "synthetic_ai_reviewed_exploratory",
                    "used_for_official_metrics": False, "official_evaluation_eligible": False,
                    "human_review_completed": False, "limitations": shared.LIMITATION,
                },
                "protocol": {"path": str(protocol), "sha256": args.protocol_sha256},
                "corpus": {"snapshot_sha256": args.snapshot_sha256, "byte_equal": True, "chunk_count": len(chunks)},
                "model": {"snapshot_path": str(model), "inventory_path": str(inventory), "inventory_sha256": args.model_inventory_sha256},
                "results": results, "protocol_scoring": scoring,
                "statistical_comparison": {"status": "not_computed", "reason": "bootstrap disabled"},
            }
            staging.mkdir()
            artifacts = write_results(report, staging)
            shared._abort_if_network_attempted(attempts)
            saved = json.loads(Path(artifacts["json"]).read_text(encoding="utf-8"))
            if saved != report:
                raise ValueError("Staged report differs from validated scoring and traces")
            _validate_staged_trace_csv(artifacts["queries_csv"], report)
            for path in map(Path, artifacts.values()):
                text = path.read_text(encoding="utf-8")
                if any(item.question in text for item in items):
                    raise ValueError("Staged artifact contains query text")
            shared._abort_if_network_attempted(attempts)
            shared._publish(staging, final, artifacts)
    finally:
        cache_logger.setLevel(old_level)
        for name, value in old_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    return final


def build_parser():
    parser = shared.build_parser()
    parser.description = __doc__
    parser.add_argument("--protocol", required=True)
    parser.add_argument("--protocol-sha256", required=True)
    return parser


def main():
    try:
        final = run(build_parser().parse_args())
    except shared.FatalNetworkAbort as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Published: {final}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
