"""Fail-closed launcher for the separate exploratory 60-query evaluation."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import json
import logging
import math
import os
import re
import socket
import stat
import subprocess
import sys
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

_BACKEND = Path(__file__).resolve().parent.parent
_ROOT = _BACKEND.parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from eval.benchmark import load_benchmark, summarize_benchmark
from eval.evaluator import evaluate_retriever, write_results
from eval.retrieval_evaluation import (
    _finalize_method_result,
    _unavailable_reason,
    _validate_gold_ids,
)
from eval.transactional_result_persistence import validate_artifact_windows_safe

METHODS = ("keyword", "bm25", "dense", "hybrid")
LANGUAGES = {"es": 20, "en": 20, "ru": 20}
LIMITATION = (
    "Uso exploratorio; revisado por Copilot, sin validación humana independiente; "
    "solapamiento con B28 no verificado"
)
OFFLINE_ENV = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "TOKENIZERS_PARALLELISM": "false",
    "ENABLE_SEMANTIC_SEARCH": "0",
    "ENABLE_EXTERNAL_SEARCH": "0",
    "ENABLE_LLM": "0",
    "LOG_RAW_QUERIES": "0",
    "LOG_RAW_RAG_PAYLOADS": "0",
    "RAG_DEBUG": "0",
}
NEURAL_PYTHON = Path(r"C:\venvs\unirIntegracionCultural\venv-rag-eval-probe\Scripts\python.exe")


class FatalNetworkAbort(BaseException):
    """Abort the evaluation without becoming a recoverable query error."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _require_hash(path: Path, expected: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("Expected SHA-256 must be 64 lowercase hexadecimal characters")
    if _sha256_file(path) != expected:
        raise ValueError(f"SHA-256 mismatch: {path}")


def _require_local_path(path: Path) -> None:
    if not path.is_absolute() or not re.fullmatch(r"[a-zA-Z]:", path.drive):
        raise ValueError("An absolute local drive path is required")
    drive_type = ctypes.windll.kernel32.GetDriveTypeW(path.drive + "\\")
    if drive_type not in {2, 3, 6}:
        raise ValueError("Network, unknown and unavailable drives are not allowed")


def _verify_execution_context(approved_sha: str) -> None:
    if os.name != "nt" or os.path.normcase(os.path.abspath(sys.executable)) != os.path.normcase(
        os.path.abspath(str(NEURAL_PYTHON))
    ):
        raise RuntimeError("The dedicated Windows neural evaluation interpreter is required")
    if not re.fullmatch(r"[0-9a-f]{40}", approved_sha):
        raise ValueError("A separately approved full execution commit SHA is required")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=_ROOT, check=True, capture_output=True, text=True
        ).stdout.strip()

    if git("branch", "--show-current") != "main" or git("rev-parse", "HEAD") != approved_sha:
        raise ValueError("Branch or HEAD differs from the approved execution SHA")
    if git("status", "--short"):
        raise ValueError("The execution worktree must be clean")
    subprocess.run(["git", "diff", "--check"], cwd=_ROOT, check=True)


def _reject_model_redirection(path: Path) -> None:
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attributes & getattr(
        stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
    ):
        raise ValueError(f"Model snapshot path contains a redirection: {path}")


def _raise_walk_error(error: OSError) -> None:
    raise error


def _verify_model_inventory(snapshot: Path, inventory: Path, expected_hash: str) -> None:
    _require_local_path(snapshot)
    if ".." in snapshot.parts:
        raise ValueError("Model snapshot path must not contain parent traversal")
    for path in reversed((snapshot, *snapshot.parents)):
        _reject_model_redirection(path)
    if not snapshot.is_dir():
        raise ValueError("Model snapshot must be an explicit absolute local directory")
    _require_hash(inventory, expected_hash)
    payload = json.loads(inventory.read_text(encoding="utf-8"))
    _require_hash(inventory, expected_hash)
    if payload.get("schema_version") != 1 or not isinstance(payload.get("files"), dict):
        raise ValueError("Invalid model inventory schema")
    files = payload["files"]
    if not files:
        raise ValueError("Model inventory is empty")
    for name, digest in files.items():
        if not isinstance(name, str) or not isinstance(digest, str):
            raise ValueError("Invalid model inventory entry")
        relative = PureWindowsPath(name)
        if (
            relative.is_absolute()
            or relative.drive
            or not relative.parts
            or any(part in {"", ".", ".."} for part in relative.parts)
            or "/" in name
            or str(relative) != name
        ):
            raise ValueError("Invalid model inventory path")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid model inventory SHA-256")
    actual = set()
    for root, directories, filenames in os.walk(
        snapshot, topdown=True, onerror=_raise_walk_error, followlinks=False
    ):
        for name in directories:
            _reject_model_redirection(Path(root) / name)
        for name in filenames:
            path = Path(root) / name
            _reject_model_redirection(path)
            if path.is_file():
                actual.add(str(path.relative_to(snapshot)))
    if actual != set(files):
        raise ValueError("Model snapshot file set differs from approved inventory")
    for name, digest in files.items():
        _require_hash(snapshot.joinpath(*PureWindowsPath(name).parts), digest)


@contextlib.contextmanager
def _network_guard():
    attempts = []
    originals = (
        socket.socket.connect,
        socket.socket.connect_ex,
        socket.create_connection,
        socket.getaddrinfo,
        urllib.request.urlopen,
    )

    def blocked(*_args, **_kwargs):
        attempts.append(True)
        raise FatalNetworkAbort("Network operation blocked by evaluation guard")

    socket.socket.connect = blocked
    socket.socket.connect_ex = blocked
    socket.create_connection = blocked
    socket.getaddrinfo = blocked
    urllib.request.urlopen = blocked
    try:
        yield attempts
    finally:
        (
            socket.socket.connect,
            socket.socket.connect_ex,
            socket.create_connection,
            socket.getaddrinfo,
            urllib.request.urlopen,
        ) = originals


def _abort_if_network_attempted(attempts) -> None:
    if attempts:
        raise FatalNetworkAbort("Network operation attempted during evaluation")


class _GuardedRetriever:
    def __init__(self, retriever, attempts):
        self._retriever = retriever
        self._attempts = attempts

    def search(self, query, top_k):
        _abort_if_network_attempted(self._attempts)
        try:
            return self._retriever.search(query, top_k=top_k)
        finally:
            _abort_if_network_attempted(self._attempts)


def _build_corpus():
    import enhanced_rag
    from retrieval import build_chunks_from_library

    if enhanced_rag.SEMANTIC_SEARCH_AVAILABLE:
        raise RuntimeError("Library semantic initialization must be disabled")
    library = enhanced_rag.OfficialDocumentLibrary()
    if library.semantic_engine is not None or library._use_semantic:
        raise RuntimeError("Library unexpectedly initialized a semantic model")
    return library, build_chunks_from_library(library)


def _corpus_bytes(chunks) -> bytes:
    fields = ("id", "source", "title", "content", "source_url", "metadata")
    return "".join(
        json.dumps(
            {name: getattr(chunk, name) for name in fields},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
        for chunk in chunks
    ).encode("utf-8")


def _validate_items(items) -> None:
    if len(items) != 60 or Counter(item.lang for item in items) != LANGUAGES:
        raise ValueError("Candidate must contain 60 labeled queries, 20 per language")
    families = {}
    for item in items:
        family = item.metadata.get("family_id")
        if not isinstance(family, str) or not family:
            raise ValueError("Missing family ID")
        families.setdefault(family, []).append(item.lang)
    if len(families) != 20 or any(
        sorted(languages) != ["en", "es", "ru"] for languages in families.values()
    ):
        raise ValueError("Candidate must contain 20 trilingual families")


def _build_method(method, library, chunks, model_path):
    from retrieval import build_retriever

    return build_retriever(method, chunks, library=library, dense_model=str(model_path))


def _check_result(method, result, items, chunks) -> None:
    queries = result.get("queries", [])
    expected = {item.id: item.lang for item in items}
    actual = {query.get("id"): query.get("language") for query in queries}
    gold = {item.id: item.relevant_chunk_ids for item in items}
    chunk_ids = {chunk.id for chunk in chunks}
    grouped = result.get("by_language", {})

    def valid_recall(metrics):
        value = metrics.get("Recall@10") if isinstance(metrics, dict) else None
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and 0 <= value <= 1
        )

    def valid_ranking(query):
        ranking = query.get("ranking")
        if not isinstance(ranking, list) or len(ranking) > 10:
            return False
        seen = set()
        for index, row in enumerate(ranking, 1):
            chunk_id, score = row.get("chunk_id"), row.get("score")
            if (
                chunk_id not in chunk_ids
                or chunk_id in seen
                or row.get("rank") != index
                or isinstance(score, bool)
                or not isinstance(score, (int, float))
                or not math.isfinite(score)
            ):
                return False
            seen.add(chunk_id)
        return True

    if (
        result.get("method") != method
        or result.get("status") != "completed"
        or result.get("effective_method") != method
        or result.get("query_count") != 60
        or result.get("evaluated_query_count") != 60
        or result.get("retrieval_error_count") != 0
        or result.get("fallback_count") != 0
        or result.get("reranker_active")
        or result.get("reranker_prediction_count") != 0
        or len(queries) != 60
        or len(actual) != 60
        or actual != expected
        or Counter(query.get("language") for query in queries) != LANGUAGES
        or set(grouped) != set(LANGUAGES)
        or any(
            grouped[language].get("query_count") != count
            or not valid_recall(grouped[language].get("metrics"))
            for language, count in LANGUAGES.items()
        )
        or not valid_recall(result.get("aggregate"))
        or any(
            query.get("relevant_chunk_ids") != gold.get(query.get("id"))
            or not valid_recall(query.get("metrics"))
            or not valid_ranking(query)
            for query in queries
        )
        or any(query.get("status") not in {"evaluated", "empty_results"} for query in queries)
        or (method in {"dense", "hybrid"} and result.get("dense_active") is not True)
    ):
        raise RuntimeError(f"Incomplete or invalid method result: {method}")


def _output_paths(final: Path) -> tuple[Path, Path]:
    if os.name != "nt":
        raise RuntimeError("Non-overwriting atomic publication requires Windows")
    if not final.is_absolute():
        raise ValueError("Final output path must be absolute")
    if final.exists() or final.is_symlink():
        raise FileExistsError("Final output already exists")
    final = final.resolve()
    staging = final.with_name(final.name + ".staging")
    if final == _ROOT or final.is_relative_to(_ROOT):
        raise ValueError("Results must be outside the repository")
    if not final.parent.is_dir():
        raise FileNotFoundError("Output parent must already exist")
    if final.exists() or staging.exists():
        raise FileExistsError("Final or staging output already exists")
    return staging, final


def _publish(staging: Path, final: Path, artifacts: dict) -> None:
    paths = [Path(path) for path in artifacts.values()]
    names = {path.name for path in paths}
    if len(paths) != 6 or len(names) != 6 or {p.name for p in staging.iterdir()} != names:
        raise ValueError("Staging must contain exactly six distinct artifacts")
    for path in paths:
        if path.parent != staging or not path.is_file():
            raise ValueError("Invalid staged artifact path")
        validate_artifact_windows_safe(path)
    if final.exists():
        raise FileExistsError("Final output already exists")
    if os.name != "nt":
        raise RuntimeError("Non-overwriting atomic publication requires Windows")
    os.rename(staging, final)


def run(args: argparse.Namespace) -> Path:
    if not args.accept_model_inventory:
        raise ValueError("Explicit acceptance of the model inventory is required")
    _verify_execution_context(args.approved_execution_sha)
    candidate, snapshot = Path(args.candidate), Path(args.snapshot)
    model, inventory = Path(args.model_snapshot), Path(args.model_inventory)
    output = Path(args.output)
    for path in (candidate, snapshot, model, inventory, output):
        _require_local_path(path)
    staging, final = _output_paths(output)
    _require_hash(candidate, args.candidate_sha256)
    _require_hash(snapshot, args.snapshot_sha256)
    _verify_model_inventory(model, inventory, args.model_inventory_sha256)
    items = load_benchmark(candidate)
    _require_hash(candidate, args.candidate_sha256)
    _validate_items(items)

    old_env = {name: os.environ.get(name) for name in OFFLINE_ENV}
    cache_logger = logging.getLogger("retrieval.embedding_cache")
    old_cache_level = cache_logger.level
    cache_logger.setLevel(logging.INFO)
    os.environ.update(OFFLINE_ENV)
    try:
        with _network_guard() as attempts:
            library, chunks = _build_corpus()
            _abort_if_network_attempted(attempts)
            if _corpus_bytes(chunks) != snapshot.read_bytes():
                raise ValueError("Reconstructed corpus differs from snapshot")
            _require_hash(snapshot, args.snapshot_sha256)
            if len({chunk.id for chunk in chunks}) != len(chunks):
                raise ValueError("Duplicate corpus chunk IDs")
            _validate_gold_ids(items, chunks)

            results = []
            for method in METHODS:
                _abort_if_network_attempted(attempts)
                if method in {"dense", "hybrid"}:
                    _verify_model_inventory(model, inventory, args.model_inventory_sha256)
                _abort_if_network_attempted(attempts)
                retriever = _build_method(method, library, chunks, model)
                _abort_if_network_attempted(attempts)
                if getattr(retriever, "reranker", None) is not None:
                    raise RuntimeError("Reranking is not permitted")
                reason = _unavailable_reason(method, retriever, items)
                if reason:
                    raise RuntimeError(f"{method}: {reason}")
                dense = retriever if method == "dense" else getattr(retriever, "dense", None)
                if method in {"dense", "hybrid"} and getattr(dense, "_model", None) is None:
                    raise RuntimeError(f"{method}: dense model was not loaded")
                result = evaluate_retriever(
                    method, _GuardedRetriever(retriever, attempts), items, [10]
                )
                _abort_if_network_attempted(attempts)
                result = _finalize_method_result(method, retriever, result, len(items))
                _check_result(method, result, items, chunks)
                for query in result["queries"]:
                    query.pop("question", None)
                results.append(result)
            _verify_model_inventory(model, inventory, args.model_inventory_sha256)
            if any(os.environ.get(name) != value for name, value in OFFLINE_ENV.items()):
                raise RuntimeError("Required offline environment was changed during evaluation")

            report = {
                "run": {
                    "run_id": "multilingual_60",
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                    "git_commit": args.approved_execution_sha,
                    "requested_methods": list(METHODS),
                    "k": [10],
                    "network_controls": {
                        "environment": dict(OFFLINE_ENV),
                        "blocked_python_interfaces": [
                            "socket.connect", "socket.connect_ex", "socket.create_connection",
                            "socket.getaddrinfo", "urllib.request.urlopen",
                        ],
                        "system_level": "no verificado a nivel del sistema",
                    },
                },
                "benchmark": {
                    "path": str(candidate),
                    "sha256": args.candidate_sha256,
                    "selected_queries": summarize_benchmark(items),
                    "evaluation_dataset_type": "synthetic_ai_reviewed_exploratory",
                    "used_for_official_metrics": False,
                    "official_evaluation_eligible": False,
                    "human_review_completed": False,
                    "limitations": LIMITATION,
                },
                "corpus": {
                    "snapshot_sha256": args.snapshot_sha256,
                    "byte_equal": True,
                    "chunk_count": len(chunks),
                },
                "model": {
                    "snapshot_path": str(model),
                    "inventory_path": str(inventory),
                    "inventory_sha256": args.model_inventory_sha256,
                },
                "results": results,
                "statistical_comparison": {
                    "status": "not_computed",
                    "reason": "bootstrap disabled",
                },
            }
            staging.mkdir()
            artifacts = write_results(report, staging)
            _abort_if_network_attempted(attempts)
            _publish(staging, final, artifacts)
    finally:
        cache_logger.setLevel(old_cache_level)
        for name, value in old_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    return final


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "candidate", "candidate-sha256", "snapshot", "snapshot-sha256",
        "model-snapshot", "model-inventory", "model-inventory-sha256",
        "approved-execution-sha", "output",
    ):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--accept-model-inventory", action="store_true", required=True)
    return parser


def main() -> int:
    try:
        final = run(build_parser().parse_args())
    except FatalNetworkAbort as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Published: {final}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
