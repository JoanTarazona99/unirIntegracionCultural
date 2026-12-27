"""Synthetic, offline tests for the dedicated exploratory launcher."""

import hashlib
import json
import os
import socket
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from eval import run_multilingual_60 as launcher
from eval.benchmark import BenchmarkItem
from eval.transactional_result_persistence import ArtifactValidationError


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    chunk = SimpleNamespace(
        id="synthetic::0",
        source="synthetic",
        title="Synthetic title",
        content="Synthetic corpus",
        source_url=None,
        metadata={"aliases": [], "version_id": None},
    )
    chunks = [chunk]
    snapshot = tmp_path / "snapshot.jsonl"
    snapshot.write_bytes(launcher._corpus_bytes(chunks))
    candidate = tmp_path / "candidate.jsonl"
    records = [
        {
            "id": f"case-{family:02}-{language}",
            "question": f"private-synthetic-question-{family}-{language}",
            "lang": language,
            "category": "synthetic",
            "relevant_chunk_ids": [chunk.id],
            "metadata": {"family_id": f"family-{family:02}"},
        }
        for family in range(20)
        for language in ("es", "en", "ru")
    ]
    candidate.write_text(
        "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
    )
    model = tmp_path / "model"
    model.mkdir()
    weights = model / "weights.bin"
    weights.write_bytes(b"synthetic model file")
    nested = model / "1_Pooling"
    nested.mkdir()
    configuration = nested / "config.json"
    configuration.write_text("{}", encoding="utf-8")
    inventory = tmp_path / "inventory.json"
    inventory.write_text(
        json.dumps({
            "schema_version": 1,
            "files": {
                "weights.bin": _digest(weights),
                "1_Pooling\\config.json": _digest(configuration),
            },
        }),
        encoding="utf-8",
    )
    args = SimpleNamespace(
        candidate=str(candidate),
        candidate_sha256=_digest(candidate),
        snapshot=str(snapshot),
        snapshot_sha256=_digest(snapshot),
        model_snapshot=str(model),
        model_inventory=str(inventory),
        model_inventory_sha256=_digest(inventory),
        accept_model_inventory=True,
        approved_execution_sha="a" * 40,
        output=str(tmp_path / "final"),
    )
    calls = []
    library = object()

    def build_corpus():
        assert os.environ["ENABLE_SEMANTIC_SEARCH"] == "0"
        assert os.environ["HF_HUB_OFFLINE"] == "1"
        calls.append("corpus")
        return library, chunks

    def build_method(method, actual_library, actual_chunks, model_path):
        assert actual_library is library
        assert actual_chunks is chunks
        assert model_path == model
        calls.append(method)
        return SimpleNamespace(
            _embeddings=object(),
            _model=object(),
            _dense_active=True,
            dense=SimpleNamespace(model_name=str(model), _model=object()),
            model_name=str(model),
            reranker=None,
            search=lambda _question, top_k: [SimpleNamespace(chunk=chunk, score=1.0)],
        )

    monkeypatch.setattr(launcher, "_verify_execution_context", lambda _sha: None)
    monkeypatch.setattr(launcher, "_build_corpus", build_corpus)
    monkeypatch.setattr(launcher, "_build_method", build_method)
    return SimpleNamespace(
        args=args, chunks=chunks, calls=calls, candidate=candidate,
        snapshot=snapshot, model=model, inventory=inventory, tmp_path=tmp_path,
    )


def test_success_publishes_six_redacted_artifacts(scenario):
    final = launcher.run(scenario.args)

    assert scenario.calls == ["corpus", *launcher.METHODS]
    assert len(list(final.iterdir())) == 6
    result = json.loads((final / "multilingual_60.json").read_text(encoding="utf-8"))
    assert [entry["method"] for entry in result["results"]] == list(launcher.METHODS)
    assert all(len(entry["queries"]) == 60 for entry in result["results"])
    assert all(entry["aggregate"]["Recall@10"] == 1 for entry in result["results"])
    assert result["run"]["network_controls"]["system_level"] == "no verificado a nivel del sistema"
    assert result["benchmark"]["limitations"] == launcher.LIMITATION
    for path in final.iterdir():
        text = path.read_text(encoding="utf-8")
        assert "private-synthetic-question" not in text
    assert "case-00-es" in (final / "multilingual_60_queries.csv").read_text(encoding="utf-8")


def test_reconstructed_corpus_mismatch_stops_before_retriever(scenario):
    scenario.chunks[0].content = "different"
    with pytest.raises(ValueError, match="corpus differs"):
        launcher.run(scenario.args)
    assert scenario.calls == ["corpus"]
    assert not Path(scenario.args.output).exists()


@pytest.mark.parametrize("target", ["candidate", "snapshot"])
def test_changed_input_hash_stops_before_corpus(scenario, target):
    getattr(scenario, target).write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        launcher.run(scenario.args)
    assert not scenario.calls
    assert not Path(scenario.args.output).exists()


@pytest.mark.parametrize("failure", ["incorrect_hash", "missing", "extra", "not_accepted"])
def test_bad_model_inventory_stops_before_corpus(scenario, failure):
    if failure == "incorrect_hash":
        (scenario.model / "weights.bin").write_bytes(b"changed")
    elif failure == "missing":
        (scenario.model / "weights.bin").unlink()
    elif failure == "extra":
        (scenario.model / "extra.bin").write_bytes(b"unexpected")
    else:
        scenario.args.accept_model_inventory = False
    with pytest.raises(ValueError):
        launcher.run(scenario.args)
    assert not scenario.calls
    assert not Path(scenario.args.output).exists()


def test_model_inventory_rejects_path_escape(scenario):
    scenario.inventory.write_text(
        json.dumps({"schema_version": 1, "files": {"..\\weights.bin": "a" * 64}}),
        encoding="utf-8",
    )
    scenario.args.model_inventory_sha256 = _digest(scenario.inventory)
    with pytest.raises(ValueError, match="Invalid model inventory path"):
        launcher.run(scenario.args)
    assert not scenario.calls
    assert not Path(scenario.args.output).exists()


@pytest.mark.parametrize("location", ["ancestor", "snapshot", "descendant"])
def test_model_path_rejects_redirected_component(scenario, monkeypatch, location):
    redirected = {
        "ancestor": scenario.model.parent,
        "snapshot": scenario.model,
        "descendant": scenario.model / "1_Pooling",
    }[location]
    original_lstat = Path.lstat

    def redirected_lstat(path):
        info = original_lstat(path)
        if path == redirected:
            return SimpleNamespace(
                st_mode=info.st_mode,
                st_file_attributes=(
                    getattr(info, "st_file_attributes", 0)
                    | stat.FILE_ATTRIBUTE_REPARSE_POINT
                ),
            )
        return info

    monkeypatch.setattr(Path, "lstat", redirected_lstat)
    with pytest.raises(ValueError, match="redirect"):
        launcher._verify_model_inventory(
            scenario.model, scenario.inventory, scenario.args.model_inventory_sha256
        )
    assert not scenario.calls
    assert not Path(scenario.args.output).exists()


def test_model_path_rejects_parent_traversal(scenario):
    redirected = scenario.model / ".." / scenario.model.name
    with pytest.raises(ValueError, match="parent traversal"):
        launcher._verify_model_inventory(
            redirected, scenario.inventory, scenario.args.model_inventory_sha256
        )


def test_model_path_aborts_if_directory_cannot_be_inspected(scenario, monkeypatch):
    def failed_walk(_path, *, topdown, onerror, followlinks):
        onerror(PermissionError("synthetic inaccessible directory"))
        yield

    monkeypatch.setattr(launcher.os, "walk", failed_walk)
    with pytest.raises(PermissionError, match="synthetic inaccessible directory"):
        launcher._verify_model_inventory(
            scenario.model, scenario.inventory, scenario.args.model_inventory_sha256
        )


def test_model_path_accepts_local_path_after_inspecting_ancestors(scenario, monkeypatch):
    original_lstat = Path.lstat
    inspected = set()

    def recording_lstat(path):
        inspected.add(path)
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", recording_lstat)
    launcher._verify_model_inventory(
        scenario.model, scenario.inventory, scenario.args.model_inventory_sha256
    )
    assert {scenario.model, *scenario.model.parents}.issubset(inspected)


def test_missing_gold_id_stops_before_retriever(scenario):
    lines = [json.loads(line) for line in scenario.candidate.read_text(encoding="utf-8").splitlines()]
    lines[0]["relevant_chunk_ids"] = ["missing::0"]
    scenario.candidate.write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    scenario.args.candidate_sha256 = _digest(scenario.candidate)
    with pytest.raises(ValueError, match="unknown active chunk IDs"):
        launcher.run(scenario.args)
    assert scenario.calls == ["corpus"]
    assert not Path(scenario.args.output).exists()


@pytest.mark.parametrize(
    "failure", ["missing_trace", "duplicate_trace", "incomplete", "invalid_group"]
)
def test_incomplete_method_or_traces_do_not_publish(scenario, monkeypatch, failure):
    original = launcher.evaluate_retriever

    def broken(method, retriever, items, ks):
        result = original(method, retriever, items, ks)
        if method == "bm25":
            if failure == "missing_trace":
                result["queries"].pop()
            elif failure == "duplicate_trace":
                result["queries"][-1] = dict(result["queries"][0])
            elif failure == "incomplete":
                result["evaluated_query_count"] = 59
            else:
                result["by_language"]["en"]["query_count"] = 19
        return result

    monkeypatch.setattr(launcher, "evaluate_retriever", broken)
    with pytest.raises(RuntimeError, match="Incomplete or invalid"):
        launcher.run(scenario.args)
    assert not Path(scenario.args.output).exists()


def test_hybrid_fallback_does_not_publish(scenario, monkeypatch):
    original = launcher._build_method

    def fallback(method, library, chunks, model):
        retriever = original(method, library, chunks, model)
        if method == "hybrid":
            retriever._dense_active = False
        return retriever

    monkeypatch.setattr(launcher, "_build_method", fallback)
    with pytest.raises(RuntimeError, match="fallback"):
        launcher.run(scenario.args)
    assert not Path(scenario.args.output).exists()


def test_missing_dense_model_does_not_publish(scenario, monkeypatch):
    original = launcher._build_method

    def missing_model(method, library, chunks, model):
        retriever = original(method, library, chunks, model)
        if method == "dense":
            retriever._model = None
        return retriever

    monkeypatch.setattr(launcher, "_build_method", missing_model)
    with pytest.raises(RuntimeError, match="dense model was not loaded"):
        launcher.run(scenario.args)
    assert not Path(scenario.args.output).exists()


def test_reranker_is_rejected(scenario, monkeypatch):
    original = launcher._build_method

    def with_reranker(method, library, chunks, model):
        retriever = original(method, library, chunks, model)
        if method == "hybrid":
            retriever.reranker = object()
        return retriever

    monkeypatch.setattr(launcher, "_build_method", with_reranker)
    with pytest.raises(RuntimeError, match="Reranking is not permitted"):
        launcher.run(scenario.args)
    assert not Path(scenario.args.output).exists()


def test_existing_destination_is_unchanged(scenario):
    final = Path(scenario.args.output)
    final.mkdir()
    sentinel = final / "existing.txt"
    sentinel.write_text("unchanged", encoding="utf-8")
    with pytest.raises(FileExistsError):
        launcher.run(scenario.args)
    assert sentinel.read_text(encoding="utf-8") == "unchanged"
    assert not scenario.calls


def test_destination_appearing_before_publication_is_unchanged(scenario, monkeypatch):
    original = launcher.write_results
    final = Path(scenario.args.output)

    def create_competing_destination(report, staging):
        artifacts = original(report, staging)
        final.mkdir()
        (final / "existing.txt").write_text("unchanged", encoding="utf-8")
        return artifacts

    monkeypatch.setattr(launcher, "write_results", create_competing_destination)
    with pytest.raises(FileExistsError):
        launcher.run(scenario.args)
    assert (final / "existing.txt").read_text(encoding="utf-8") == "unchanged"


def test_destination_appearing_during_rename_is_unchanged(scenario, monkeypatch):
    rename = os.rename
    final = Path(scenario.args.output)

    def competing_rename(source, destination):
        final.mkdir()
        (final / "existing.txt").write_text("unchanged", encoding="utf-8")
        return rename(source, destination)

    monkeypatch.setattr(launcher.os, "rename", competing_rename)
    with pytest.raises(FileExistsError):
        launcher.run(scenario.args)
    assert (final / "existing.txt").read_text(encoding="utf-8") == "unchanged"


def test_invalid_artifact_cannot_publish(scenario, monkeypatch):
    original = launcher.write_results

    def corrupt(report, staging):
        artifacts = original(report, staging)
        Path(artifacts["json"]).write_text("{invalid", encoding="utf-8")
        return artifacts

    monkeypatch.setattr(launcher, "write_results", corrupt)
    with pytest.raises(ArtifactValidationError):
        launcher.run(scenario.args)
    assert not Path(scenario.args.output).exists()
    assert Path(scenario.args.output + ".staging").is_dir()


def test_swallowed_network_attempt_aborts(scenario, monkeypatch):
    original = launcher._build_corpus

    def attempted():
        try:
            socket.getaddrinfo("example.invalid", 443)
        except launcher.FatalNetworkAbort:
            pass
        return original()

    monkeypatch.setattr(launcher, "_build_corpus", attempted)
    with pytest.raises(launcher.FatalNetworkAbort, match="Network operation attempted"):
        launcher.run(scenario.args)
    assert not Path(scenario.args.output).exists()


@pytest.mark.parametrize("swallowed_by_retriever", [False, True])
def test_network_abort_stops_first_of_two_queries_and_later_methods(
    scenario, monkeypatch, swallowed_by_retriever
):
    records = scenario.candidate.read_text(encoding="utf-8").splitlines()[:2]
    scenario.candidate.write_text("\n".join(records) + "\n", encoding="utf-8")
    scenario.args.candidate_sha256 = _digest(scenario.candidate)
    monkeypatch.setattr(launcher, "_validate_items", lambda _items: None)
    searches = []
    methods = []

    def build_method(method, _library, _chunks, _model):
        methods.append(method)

        def search(query, top_k):
            searches.append((query, top_k))
            try:
                socket.getaddrinfo("example.invalid", 443)
            except BaseException:
                if not swallowed_by_retriever:
                    raise
            return []

        return SimpleNamespace(search=search, reranker=None)

    monkeypatch.setattr(launcher, "_build_method", build_method)
    with pytest.raises(launcher.FatalNetworkAbort, match="Network operation"):
        launcher.run(scenario.args)
    assert len(searches) == 1
    assert methods == ["keyword"]
    assert not Path(scenario.args.output).exists()
    assert not Path(scenario.args.output + ".staging").exists()


def test_network_attempt_swallowed_during_index_aborts_before_any_query(
    scenario, monkeypatch
):
    methods = []
    searches = []

    def build_method(method, _library, _chunks, _model):
        methods.append(method)
        try:
            socket.getaddrinfo("example.invalid", 443)
        except BaseException:
            pass
        return SimpleNamespace(search=lambda *args, **kwargs: searches.append(args))

    monkeypatch.setattr(launcher, "_build_method", build_method)
    with pytest.raises(launcher.FatalNetworkAbort, match="Network operation"):
        launcher.run(scenario.args)
    assert methods == ["keyword"]
    assert searches == []
    assert not Path(scenario.args.output).exists()


def test_network_attempt_after_method_aborts_before_next_method(scenario, monkeypatch):
    original = launcher._check_result

    def check_result(*args):
        original(*args)
        try:
            socket.getaddrinfo("example.invalid", 443)
        except BaseException:
            pass

    monkeypatch.setattr(launcher, "_check_result", check_result)
    with pytest.raises(launcher.FatalNetworkAbort, match="Network operation"):
        launcher.run(scenario.args)
    assert scenario.calls == ["corpus", "keyword"]
    assert not Path(scenario.args.output).exists()


def test_main_reports_fatal_network_abort(monkeypatch, capsys):
    monkeypatch.setattr(
        launcher, "build_parser", lambda: SimpleNamespace(parse_args=lambda: None)
    )

    def abort(_args):
        raise launcher.FatalNetworkAbort("Network operation blocked")

    monkeypatch.setattr(launcher, "run", abort)
    assert launcher.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Network operation blocked\n"


def test_ordinary_retrieval_error_preserves_historical_behavior():
    calls = []

    def search(query, top_k):
        calls.append(query)
        if len(calls) == 1:
            raise ValueError("ordinary synthetic failure")
        return [SimpleNamespace(chunk=SimpleNamespace(id="synthetic::0"), score=1.0)]

    items = [
        BenchmarkItem(str(index), "synthetic", "en", "synthetic", ["synthetic::0"])
        for index in range(2)
    ]
    retriever = launcher._GuardedRetriever(SimpleNamespace(search=search), [])
    result = launcher.evaluate_retriever("synthetic", retriever, items, [10])
    assert len(calls) == 2
    assert result["retrieval_error_count"] == 1
    assert [query["status"] for query in result["queries"]] == [
        "retrieval_error", "evaluated",
    ]


def test_corpus_builder_refuses_semantic_model_initialization(monkeypatch):
    rag = SimpleNamespace(SEMANTIC_SEARCH_AVAILABLE=True)
    monkeypatch.setitem(sys.modules, "enhanced_rag", rag)
    monkeypatch.setitem(
        sys.modules, "retrieval", SimpleNamespace(build_chunks_from_library=lambda _lib: [])
    )
    with pytest.raises(RuntimeError, match="must be disabled"):
        launcher._build_corpus()


def test_corpus_builder_constructs_one_library_and_one_chunk_list(monkeypatch):
    calls = []
    library = SimpleNamespace(semantic_engine=None, _use_semantic=False)
    chunks = [object()]

    def create_library():
        calls.append("library")
        return library

    def create_chunks(value):
        assert value is library
        calls.append("chunks")
        return chunks

    monkeypatch.setitem(
        sys.modules, "enhanced_rag",
        SimpleNamespace(SEMANTIC_SEARCH_AVAILABLE=False, OfficialDocumentLibrary=create_library),
    )
    monkeypatch.setitem(
        sys.modules, "retrieval", SimpleNamespace(build_chunks_from_library=create_chunks)
    )
    actual_library, actual_chunks = launcher._build_corpus()
    assert actual_library is library
    assert actual_chunks is chunks
    assert calls == ["library", "chunks"]


def test_canonical_corpus_serialization_is_utf8_sorted_and_lf_terminated():
    chunk = SimpleNamespace(
        id="s::0", source="s", title="t", content="á",
        source_url=None, metadata={"z": 1, "a": 2},
    )
    expected = (
        '{"content":"á","id":"s::0","metadata":{"a":2,"z":1},'
        '"source":"s","source_url":null,"title":"t"}\n'
    ).encode("utf-8")
    assert launcher._corpus_bytes([chunk, chunk]) == expected + expected


@pytest.mark.parametrize("dirty", [False, True])
def test_execution_context_requires_clean_approved_main(monkeypatch, dirty):
    monkeypatch.setattr(launcher, "NEURAL_PYTHON", Path(sys.executable))
    calls = []

    def git(command, **_kwargs):
        calls.append(command[1:])
        if command[1:] == ["branch", "--show-current"]:
            value = "main"
        elif command[1:] == ["rev-parse", "HEAD"]:
            value = "a" * 40
        elif command[1:] == ["status", "--short"]:
            value = "?? unexpected" if dirty else ""
        else:
            value = ""
        return SimpleNamespace(stdout=value)

    monkeypatch.setattr(launcher.subprocess, "run", git)
    if dirty:
        with pytest.raises(ValueError, match="worktree must be clean"):
            launcher._verify_execution_context("a" * 40)
    else:
        launcher._verify_execution_context("a" * 40)
        assert calls[-1] == ["diff", "--check"]


def test_model_path_is_passed_to_factory_without_reranker(monkeypatch, tmp_path):
    calls = []

    def build(mode, chunks, **kwargs):
        calls.append((mode, chunks, kwargs))
        return object()

    monkeypatch.setitem(sys.modules, "retrieval", SimpleNamespace(build_retriever=build))
    library, chunks = object(), []
    launcher._build_method("hybrid", library, chunks, tmp_path)
    assert calls == [("hybrid", chunks, {"library": library, "dense_model": str(tmp_path)})]
