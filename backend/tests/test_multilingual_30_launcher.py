"""Synthetic tests for the separate 30-query protocol."""

import csv
import hashlib
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from eval import run_multilingual_30 as launcher
from eval.benchmark import BenchmarkItem

_verify_execution_context_30 = launcher._verify_execution_context_30
_APPROVED_EXECUTION_SHA = "a" * 40


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def mock_execution_context(
    monkeypatch, *, branch="feature/neural-retrieval-evaluation",
    head=_APPROVED_EXECUTION_SHA, status="", fail_on=None,
):
    monkeypatch.setattr(
        launcher, "os", SimpleNamespace(name="nt", path=os.path)
    )
    monkeypatch.setattr(launcher.shared, "NEURAL_PYTHON", Path(sys.executable))
    calls = []

    def fake_run(command, **kwargs):
        git_args = tuple(command[1:])
        calls.append(git_args)
        assert kwargs["cwd"] == launcher.shared._ROOT
        assert kwargs["check"] is True
        if git_args == fail_on:
            raise subprocess.CalledProcessError(1, command)
        values = {
            ("branch", "--show-current"): branch,
            ("rev-parse", "HEAD"): head,
            ("status", "--porcelain=v1", "--untracked-files=all"): status,
        }
        return SimpleNamespace(stdout=values.get(git_args, ""))

    monkeypatch.setattr(launcher.subprocess, "run", fake_run)
    return calls


def make_item(relation, ids, parts=None):
    metadata = {
        "family_id": "NV-F01",
        "type": "directa" if relation == "single" else "multidestino",
        "relevance_relation": relation,
        "relevance_justifications": {cid: "synthetic evidence" for cid in ids},
    }
    if parts is not None:
        metadata["required_parts"] = parts
    return BenchmarkItem("NV-01-es", "synthetic question", "es", "salud", ids, metadata=metadata)


def ranking(*ids):
    return [{"chunk_id": value, "rank": index, "score": 1.0} for index, value in enumerate(ids, 1)]


@pytest.mark.parametrize(
    "relation,ids,parts,retrieved,success,covered",
    [
        ("single", ["A"], None, ["A"], True, {}),
        ("single", ["A"], None, ["B"], False, {}),
        ("alternative_answers", ["A", "B"], None, ["B"], True, {}),
        ("alternative_answers", ["A", "B"], None, ["C"], False, {}),
        ("joint_requirements", ["A", "B"], {"one": ["A"], "two": ["B"]}, ["A"], False, {"one": True, "two": False}),
        ("joint_requirements", ["A", "B"], {"one": ["A"], "two": ["B"]}, ["B", "A"], True, {"one": True, "two": True}),
        ("single", ["A"], None, [str(i) for i in range(10)] + ["A"], False, {}),
    ],
)
def test_protocol_scores(relation, ids, parts, retrieved, success, covered):
    result = launcher._score_case(make_item(relation, ids, parts), ranking(*retrieved))
    assert result == {"success_at_10": success, "covered_parts": covered}


@pytest.mark.parametrize(
    "parts",
    [None, {}, {"one": ["A", "B"], "two": ["B"]}, {"one": ["A"], "two": ["A"]},
     {"one": ["A"], "two": ["C"]}, {"one": "A", "two": ["B"]}],
)
def test_invalid_joint_parts_are_rejected(parts):
    with pytest.raises(ValueError, match="required_parts"):
        launcher._score_case(make_item("joint_requirements", ["A", "B"], parts), ranking("A"))


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    chunks = [
        SimpleNamespace(
            id=f"synthetic::{index}", source="synthetic", title="synthetic",
            content=f"synthetic content {index}", source_url=None,
            metadata={"aliases": [], "version_id": None},
        )
        for index in range(12)
    ]
    snapshot = tmp_path / "snapshot.jsonl"
    snapshot.write_bytes(launcher.shared._corpus_bytes(chunks))
    protocol = tmp_path / "protocol.md"
    protocol.write_text("synthetic protocol", encoding="utf-8")
    candidate = tmp_path / "candidate.jsonl"
    records = []
    categories = ["migracion", "academico", "vivienda", "salud", "vida_diaria"]
    for family in range(10):
        relation = "alternative_answers" if family == 0 else "joint_requirements" if family == 1 else "single"
        kind = "multidestino" if family < 2 else "reformulada" if family < 4 else "directa"
        ids = [chunks[family].id] if family >= 2 else [chunks[family].id, chunks[family + 10].id]
        metadata = {
            "family_id": f"NV-F{family:02}",
            "type": kind,
            "relevance_relation": relation,
            "relevance_justifications": {cid: "synthetic evidence" for cid in ids},
        }
        if relation == "joint_requirements":
            metadata["required_parts"] = {"one": [ids[0]], "two": [ids[1]]}
        for lang in ("es", "en", "ru"):
            records.append({
                "id": f"NV-{family:02}-{lang}", "question": f"private-synthetic-{family}-{lang}",
                "lang": lang, "category": categories[family // 2],
                "relevant_chunk_ids": ids, "metadata": metadata,
            })
    candidate.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
    model = tmp_path / "model"
    model.mkdir()
    weights = model / "weights.bin"
    weights.write_bytes(b"synthetic")
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps({"schema_version": 1, "files": {"weights.bin": digest(weights)}}), encoding="utf-8")
    args = SimpleNamespace(
        candidate=str(candidate), candidate_sha256=digest(candidate),
        snapshot=str(snapshot), snapshot_sha256=digest(snapshot),
        protocol=str(protocol), protocol_sha256=digest(protocol),
        model_snapshot=str(model), model_inventory=str(inventory),
        model_inventory_sha256=digest(inventory), accept_model_inventory=True,
        approved_execution_sha="a" * 40, output=str(tmp_path / "final"),
    )
    calls = []
    library = object()

    def build_corpus():
        calls.append("corpus")
        return library, chunks

    def build_method(method, actual_library, actual_chunks, model_path):
        assert actual_library is library and actual_chunks is chunks and model_path == model
        calls.append(method)
        return SimpleNamespace(
            _embeddings=object(), _model=object(), _dense_active=True,
            dense=SimpleNamespace(model_name=str(model), _model=object()),
            model_name=str(model), reranker=None,
            search=lambda _question, top_k: [
                SimpleNamespace(chunk=chunk, score=1.0) for chunk in chunks[:10]
            ],
        )

    monkeypatch.setattr(launcher, "_verify_execution_context_30", lambda _sha: None)
    monkeypatch.setattr(launcher.shared, "_build_corpus", build_corpus)
    monkeypatch.setattr(launcher.shared, "_build_method", build_method)
    return SimpleNamespace(args=args, calls=calls, chunks=chunks, candidate=candidate)


def test_execution_context_30_accepts_authorized_branch_and_head(monkeypatch):
    calls = mock_execution_context(monkeypatch)
    _verify_execution_context_30(_APPROVED_EXECUTION_SHA)
    assert calls == [
        ("branch", "--show-current"),
        ("rev-parse", "HEAD"),
        ("status", "--porcelain=v1", "--untracked-files=all"),
        ("diff", "--check"),
    ]


@pytest.mark.parametrize(
    "branch",
    ["main", "another-branch", ""],
    ids=["main-rejected", "wrong-branch", "detached-head"],
)
def test_execution_context_30_rejects_wrong_or_detached_branch(monkeypatch, branch):
    calls = mock_execution_context(monkeypatch, branch=branch)
    with pytest.raises(ValueError, match="branch"):
        _verify_execution_context_30(_APPROVED_EXECUTION_SHA)
    assert calls == [("branch", "--show-current")]


def test_execution_context_30_rejects_head_different_from_approved_sha(monkeypatch):
    calls = mock_execution_context(monkeypatch, head="b" * 40)
    with pytest.raises(ValueError, match="HEAD"):
        _verify_execution_context_30(_APPROVED_EXECUTION_SHA)
    assert calls == [("branch", "--show-current"), ("rev-parse", "HEAD")]


@pytest.mark.parametrize("approved_sha", [None, "", "a" * 7])
def test_execution_context_30_rejects_absent_or_abbreviated_sha(monkeypatch, approved_sha):
    calls = mock_execution_context(monkeypatch)
    with pytest.raises(ValueError, match="full execution commit SHA"):
        _verify_execution_context_30(approved_sha)
    assert calls == []


@pytest.mark.parametrize(
    "status", ["A  staged.txt", " M unstaged.txt", "?? untracked.txt"]
)
def test_execution_context_30_rejects_dirty_index_or_worktree(monkeypatch, status):
    calls = mock_execution_context(monkeypatch, status=status)
    with pytest.raises(ValueError, match="clean"):
        _verify_execution_context_30(_APPROVED_EXECUTION_SHA)
    assert calls == [
        ("branch", "--show-current"),
        ("rev-parse", "HEAD"),
        ("status", "--porcelain=v1", "--untracked-files=all"),
    ]


def test_execution_context_30_rejects_wrong_interpreter_before_git(monkeypatch):
    calls = mock_execution_context(monkeypatch)
    monkeypatch.setattr(
        launcher.shared, "NEURAL_PYTHON", Path(sys.executable).with_name("other-python.exe")
    )
    with pytest.raises(RuntimeError, match="dedicated Windows neural evaluation interpreter"):
        _verify_execution_context_30(_APPROVED_EXECUTION_SHA)
    assert calls == []


@pytest.mark.parametrize(
    "failed_command",
    [
        ("branch", "--show-current"),
        ("rev-parse", "HEAD"),
        ("status", "--porcelain=v1", "--untracked-files=all"),
        ("diff", "--check"),
    ],
)
def test_execution_context_30_propagates_git_failures(monkeypatch, failed_command):
    calls = mock_execution_context(monkeypatch, fail_on=failed_command)
    with pytest.raises(subprocess.CalledProcessError):
        _verify_execution_context_30(_APPROVED_EXECUTION_SHA)
    assert calls[-1] == failed_command


def test_run_rejects_context_before_loading_candidate_or_retrievers(
    scenario, monkeypatch
):
    calls = mock_execution_context(monkeypatch, branch="main")
    monkeypatch.setattr(
        launcher, "_verify_execution_context_30", _verify_execution_context_30
    )

    def unexpected(*_args, **_kwargs):
        raise AssertionError("Candidate loading or retriever construction started")

    monkeypatch.setattr(launcher, "load_benchmark", unexpected)
    monkeypatch.setattr(launcher.shared, "_build_corpus", unexpected)
    monkeypatch.setattr(launcher.shared, "_build_method", unexpected)
    with pytest.raises(ValueError, match="branch"):
        launcher.run(scenario.args)
    assert calls == [("branch", "--show-current")]


def test_success_publishes_scores_and_redacted_traces(scenario):
    final = launcher.run(scenario.args)
    assert scenario.calls == ["corpus", *launcher.shared.METHODS]
    assert len(list(final.iterdir())) == 6
    report = json.loads((final / "multilingual_30.json").read_text(encoding="utf-8"))
    assert report["protocol"]["sha256"] == scenario.args.protocol_sha256
    assert report["benchmark"]["sha256"] == scenario.args.candidate_sha256
    assert report["benchmark"]["limitations"] == launcher.shared.LIMITATION
    assert sum(len(result["queries"]) for result in report["results"]) == 120
    with (final / "multilingual_30_queries.csv").open(encoding="utf-8", newline="") as handle:
        assert sum(1 for _ in csv.reader(handle)) - 1 == sum(
            len(result["queries"]) for result in report["results"]
        )
    score = report["protocol_scoring"]["keyword"]
    assert score["overall"]["query_count"] == 30
    assert score["groups"]["family"]["NV-F01"]["variant_count"] == 3
    assert score["groups"]["family"]["NV-F01"]["success_count"] == 0
    assert score["groups"]["family"]["NV-F00"]["success_count"] == 3
    assert score["family_macro"]["family_count"] == 10
    assert score["groups"]["language"]["es"]["query_count"] == 10
    for path in final.iterdir():
        assert "private-synthetic-" not in path.read_text(encoding="utf-8")
        assert "synthetic content " not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("failure", ["missing", "duplicate", "bad_id", "rank_11"])
def test_invalid_traces_do_not_publish(scenario, monkeypatch, failure):
    original = launcher.evaluate_retriever

    def broken(method, retriever, items, ks):
        result = original(method, retriever, items, ks)
        if method == "bm25":
            if failure == "missing":
                result["queries"].pop()
            elif failure == "duplicate":
                result["queries"][-1] = dict(result["queries"][0])
            elif failure == "bad_id":
                result["queries"][0]["ranking"][0]["chunk_id"] = "not-in-corpus"
            else:
                result["queries"][0]["ranking"].append(
                    {"rank": 11, "chunk_id": "synthetic::10", "score": 1.0}
                )
        return result

    monkeypatch.setattr(launcher, "evaluate_retriever", broken)
    with pytest.raises(RuntimeError):
        launcher.run(scenario.args)
    assert not Path(scenario.args.output).exists()


def test_scoring_failure_does_not_publish(scenario, monkeypatch):
    def fail(_results, _items):
        raise ValueError("synthetic scoring failure")

    monkeypatch.setattr(launcher, "_score_results", fail)
    with pytest.raises(ValueError, match="synthetic scoring failure"):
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
    assert scenario.calls == []


def test_changed_corpus_stops_before_retriever(scenario):
    scenario.chunks[0].content = "different"
    with pytest.raises(ValueError, match="corpus differs"):
        launcher.run(scenario.args)
    assert scenario.calls == ["corpus"]
    assert not Path(scenario.args.output).exists()


def test_family_aggregation_keeps_distinct_language_outcomes(scenario, monkeypatch):
    original = launcher.shared._build_method

    def build(method, library, chunks, model):
        retriever = original(method, library, chunks, model)
        search = retriever.search

        def selective(question, top_k):
            if question == "private-synthetic-2-es":
                return []
            return search(question, top_k)

        retriever.search = selective
        return retriever

    monkeypatch.setattr(launcher.shared, "_build_method", build)
    final = launcher.run(scenario.args)
    report = json.loads((final / "multilingual_30.json").read_text(encoding="utf-8"))
    family = report["protocol_scoring"]["keyword"]["groups"]["family"]["NV-F02"]
    assert family["variants"] == {"es": False, "en": True, "ru": True}
    assert family["success_count"] == 2
    assert family["mean_success"] == pytest.approx(2 / 3)
    assert "family_success" not in family


def test_invalid_gold_id_aborts_before_retriever(scenario):
    records = [json.loads(line) for line in scenario.candidate.read_text(encoding="utf-8").splitlines()]
    for row in records[6:9]:
        row["relevant_chunk_ids"] = ["missing::0"]
        row["metadata"]["relevance_justifications"] = {"missing::0": "synthetic"}
    scenario.candidate.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
    scenario.args.candidate_sha256 = digest(scenario.candidate)
    with pytest.raises(ValueError, match="unknown active chunk IDs"):
        launcher.run(scenario.args)
    assert scenario.calls == ["corpus"]
    assert not Path(scenario.args.output).exists()


def test_protocol_hash_mismatch_aborts_before_corpus(scenario):
    scenario.args.protocol_sha256 = "0" * 64
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        launcher.run(scenario.args)
    assert scenario.calls == []
    assert not Path(scenario.args.output).exists()


def test_fallback_does_not_publish(scenario, monkeypatch):
    original = launcher.shared._build_method

    def build(method, library, chunks, model):
        retriever = original(method, library, chunks, model)
        if method == "hybrid":
            retriever._dense_active = False
        return retriever

    monkeypatch.setattr(launcher.shared, "_build_method", build)
    with pytest.raises(RuntimeError, match="fallback"):
        launcher.run(scenario.args)
    assert not Path(scenario.args.output).exists()


def test_staged_scoring_tampering_does_not_publish(scenario, monkeypatch):
    original = launcher.write_results

    def corrupt(report, staging):
        artifacts = original(report, staging)
        path = Path(artifacts["json"])
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["protocol_scoring"]["keyword"]["overall"]["success_count"] = -1
        path.write_text(json.dumps(payload), encoding="utf-8")
        return artifacts

    monkeypatch.setattr(launcher, "write_results", corrupt)
    with pytest.raises(ValueError, match="Staged report differs"):
        launcher.run(scenario.args)
    assert not Path(scenario.args.output).exists()
    assert Path(scenario.args.output + ".staging").is_dir()


@pytest.mark.parametrize(
    "failure",
    ["header_only", "missing", "duplicate", "extra", "wrong_value", "wrong_header", "reordered"],
)
def test_staged_trace_csv_tampering_does_not_publish(scenario, monkeypatch, failure):
    original = launcher.write_results
    json_bytes = []

    def corrupt(report, staging):
        artifacts = original(report, staging)
        json_path = Path(artifacts["json"])
        json_bytes.append(json_path.read_bytes())
        path = Path(artifacts["queries_csv"])
        with path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.reader(handle))
        if failure == "header_only":
            rows = rows[:1]
        elif failure == "missing":
            rows.pop()
        elif failure == "duplicate":
            rows.append(rows[1][:])
        elif failure == "extra":
            extra = rows[1][:]
            extra[1] = "synthetic-extra-id"
            rows.append(extra)
        elif failure == "wrong_value":
            rows[1][-1] = "unexpected-sensitive-value"
        elif failure == "wrong_header":
            rows[0][0] = "unexpected"
        else:
            rows[1], rows[2] = rows[2], rows[1]
        with path.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle).writerows(rows)
        assert json_path.read_bytes() == json_bytes[0]
        return artifacts

    monkeypatch.setattr(launcher, "write_results", corrupt)
    with pytest.raises(ValueError, match="Staged trace CSV") as error:
        launcher.run(scenario.args)
    assert "unexpected-sensitive-value" not in str(error.value)
    assert not Path(scenario.args.output).exists()
    staging = Path(scenario.args.output + ".staging")
    assert (staging / "multilingual_30.json").read_bytes() == json_bytes[0]


def test_wrong_conventional_metric_does_not_publish(scenario, monkeypatch):
    original = launcher.evaluate_retriever

    def broken(method, retriever, items, ks):
        result = original(method, retriever, items, ks)
        result["queries"][0]["metrics"]["Recall@10"] = 0.123
        return result

    monkeypatch.setattr(launcher, "evaluate_retriever", broken)
    with pytest.raises(RuntimeError, match="metrics differ"):
        launcher.run(scenario.args)
    assert not Path(scenario.args.output).exists()


def test_network_attempt_aborts_before_later_queries(scenario, monkeypatch):
    searches = []
    original = launcher.shared._build_method

    def build(method, library, chunks, model):
        retriever = original(method, library, chunks, model)

        def search(_question, top_k):
            searches.append(top_k)
            socket.getaddrinfo("example.invalid", 443)

        retriever.search = search
        return retriever

    monkeypatch.setattr(launcher.shared, "_build_method", build)
    with pytest.raises(launcher.shared.FatalNetworkAbort):
        launcher.run(scenario.args)
    assert searches == [10]
    assert scenario.calls == ["corpus", "keyword"]
    assert not Path(scenario.args.output).exists()
