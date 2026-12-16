"""Synthetic, offline tests of the B28 trace postprocessor."""

import csv
import hashlib
import json
import math

import pytest

from eval import b28_postprocess as post


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    snapshot = tmp_path / "snapshot.jsonl"
    snapshot.write_text('{"id":"fixture"}\n', encoding="utf-8")
    snapshot_hash = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    benchmark = tmp_path / "benchmark.jsonl"
    registry = tmp_path / "registry.jsonl"
    definitions = [
        ("S1", ["a"], ["a"], "normal", "perfil1"),
        ("S2", ["a", "b"], ["a", "x", "y", "b"], "ambiguo", "perfil2"),
        ("S3", ["a", "b", "c"], ["x", "b"], "ambiguo", "perfil2"),
    ]
    items, scenarios, queries = [], [], []
    for sid, targets, ranking, case_type, profile in definitions:
        question = f"synthetic {sid}"
        scenarios.append({
            "scenario_id": sid, "language": "es", "category": "fixture",
            "query_text": question, "final_targets": targets,
            "case_type": case_type, "profile": profile, "review_status": "decidido",
        })
        items.append({
            "id": sid, "question": question, "lang": "es", "category": "fixture",
            "relevant_chunk_ids": targets,
            "metadata": {
                "official_evaluation_eligible": False, "used_for_official_metrics": False,
                "snapshot_sha256": snapshot_hash,
            },
        })
        queries.append({
            "id": sid, "question": question, "language": "es", "category": "fixture",
            "relevant_chunk_ids": targets,
            "ranking": [{"rank": i, "chunk_id": value, "score": 1.0}
                        for i, value in enumerate(ranking, 1)],
            "status": "evaluated", "error": None,
        })
    for path, rows in ((benchmark, items), (registry, scenarios)):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    commit = "a" * 40
    result = {
        "run": {"git_commit": commit, "seed": 42, "k": [3, 5, 10],
                "requested_methods": ["bm25"]},
        "benchmark": {"sha256": hashlib.sha256(benchmark.read_bytes()).hexdigest()},
        "corpus": {"sha256": "b" * 64},
        "results": [{"method": "bm25", "status": "completed", "errors": [],
                     "retrieval_error_count": 0, "queries": queries}],
    }
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    report_file = results_dir / "run.json"
    report_file.write_text(json.dumps(result), encoding="utf-8")
    monkeypatch.setenv("B28_COMMIT", commit)
    return {
        "benchmark": benchmark, "registry": registry, "snapshot": snapshot,
        "results_dir": results_dir, "report_file": report_file, "result": result,
        "output": tmp_path / "out", "commit": commit,
    }


def build(inputs):
    return post.build_report(inputs["results_dir"], inputs["benchmark"], inputs["registry"],
                             inputs["snapshot"], inputs["commit"])


def save_report(inputs):
    inputs["report_file"].write_text(json.dumps(inputs["result"]), encoding="utf-8")


def cli(inputs):
    return post.main([
        "--results-dir", str(inputs["results_dir"]), "--benchmark", str(inputs["benchmark"]),
        "--registry", str(inputs["registry"]), "--snapshot", str(inputs["snapshot"]),
        "--output-dir", str(inputs["output"]),
    ])


def test_metrics_coverage_ranks_and_groups(inputs):
    report = build(inputs)
    method = report["methods"]["bm25"]
    first, second, third = method["scenarios"]
    assert first["metrics"]["Recall@3"] == first["metrics"]["FullCoverage@3"] == 1
    assert second["metrics"]["Recall@3"] == 0.5
    assert second["metrics"]["FullCoverage@3"] == 0
    assert second["metrics"]["Recall@5"] == second["metrics"]["FullCoverage@5"] == 1
    assert third["metrics"]["Recall@3"] == pytest.approx(1 / 3)
    assert third["metrics"]["Hit@3"] == 1
    assert third["metrics"]["FullCoverage@3"] == 0
    assert third["metrics"]["MRR@3"] == 0.5
    assert third["metrics"]["nDCG@3"] == pytest.approx(
        (1 / math.log2(3)) / (1 + 1 / math.log2(3) + 1 / math.log2(4))
    )
    assert third["target_ranks"] == {"a": "ausente", "b": 2, "c": "ausente"}
    assert third["missing_targets"] == ["a", "c"]
    assert method["groups"]["case_type"]["ambiguo"]["query_count"] == 2
    assert method["groups"]["profile"]["perfil2"]["metrics"]["FullCoverage@3"] == 0
    assert method["groups"]["profile"]["perfil2"]["metrics"]["FullCoverage@5"] == 0.5
    for k in (3, 5, 10):
        assert f"nDCG@{k}" in third["metrics"]


def test_all_formats_include_provenance_and_scenario_table(inputs):
    assert cli(inputs) == 0
    out = inputs["output"]
    payload = json.loads((out / "b28_summary.json").read_text(encoding="utf-8"))
    assert payload["provenance"]["live_corpus_sha256"] == "b" * 64
    with (out / "b28_summary.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert any(row["scope"] == "profile" and row["group"] == "perfil2" for row in rows)
    s3 = next(row for row in rows if row["scenario_id"] == "S3")
    assert json.loads(s3["target_ranks"])["a"] == "ausente"
    assert all(json.loads(row["provenance"]) == payload["provenance"] for row in rows)
    markdown = (out / "b28_summary.md").read_text(encoding="utf-8")
    assert "Resultados exploratorios, no oficiales" in markdown
    assert '"official_evaluation_eligible": false' in markdown
    assert "a: ausente" in markdown and "perfil2" in markdown


@pytest.mark.parametrize("failure", [
    "not_completed", "missing", "duplicate", "hash", "method_errors", "query_error",
    "missing_method", "short_cutoff", "inconsistent_targets", "duplicate_ranking",
])
def test_invalid_results_fail_before_writing(inputs, failure, capsys):
    result = inputs["result"]
    method = result["results"][0]
    if failure == "not_completed":
        method["status"] = "not_executed"
    elif failure == "missing":
        method["queries"].pop()
    elif failure == "duplicate":
        method["queries"].append(method["queries"][0])
    elif failure == "hash":
        result["benchmark"]["sha256"] = "0" * 64
    elif failure == "method_errors":
        method["errors"] = ["synthetic failure"]
    elif failure == "query_error":
        method["queries"][0]["error"] = "synthetic failure"
    elif failure == "missing_method":
        result["run"]["requested_methods"].append("dense")
    elif failure == "short_cutoff":
        result["run"]["k"] = [3, 5]
    elif failure == "inconsistent_targets":
        method["queries"][0]["relevant_chunk_ids"] = ["other"]
    elif failure == "duplicate_ranking":
        method["queries"][1]["ranking"][1]["chunk_id"] = "a"
    save_report(inputs)
    assert cli(inputs) != 0
    assert "Error de posproceso B28" in capsys.readouterr().err
    assert not inputs["output"].exists()


def test_rejects_existing_output_and_protected_directory(inputs):
    report = build(inputs)
    inputs["output"].mkdir()
    with pytest.raises(FileExistsError):
        post.write_report(report, inputs["output"])
    with pytest.raises(ValueError, match="data/eval/b28"):
        post.write_report(report, post.B28_DIR / "not-created")


def test_commit_and_snapshot_integrity_are_required(inputs, monkeypatch):
    monkeypatch.delenv("B28_COMMIT")
    assert cli(inputs) != 0
    monkeypatch.setenv("B28_COMMIT", inputs["commit"])
    inputs["snapshot"].write_text("different", encoding="utf-8")
    assert cli(inputs) != 0
    assert not inputs["output"].exists()


def test_multiple_reports_are_rejected(inputs):
    (inputs["results_dir"] / "second.json").write_text(json.dumps(inputs["result"]), encoding="utf-8")
    with pytest.raises(ValueError, match="único informe"):
        build(inputs)


def test_multiple_methods_are_reported_independently(inputs):
    result = inputs["result"]
    other = json.loads(json.dumps(result["results"][0]))
    other["method"] = "keyword"
    other["queries"][0].update({"ranking": [], "status": "empty_results"})
    result["results"].append(other)
    result["run"]["requested_methods"].append("keyword")
    save_report(inputs)
    report = build(inputs)
    assert report["provenance"]["methods"] == {"bm25": "completed", "keyword": "completed"}
    assert report["methods"]["bm25"]["scenarios"][0]["metrics"]["Hit@3"] == 1
    assert report["methods"]["keyword"]["scenarios"][0]["metrics"]["Hit@3"] == 0


def test_duplicate_registry_id_fails(inputs):
    with inputs["registry"].open("a", encoding="utf-8") as handle:
        handle.write(inputs["registry"].read_text(encoding="utf-8").splitlines()[0] + "\n")
    with pytest.raises(ValueError, match="duplicado"):
        build(inputs)
