"""Offline tests for B28 preparation; placeholders are not benchmark annotations."""

import json
from pathlib import Path

import pytest

from eval import b28
from eval.benchmark import load_benchmark


IDS = {"fixture::0", "fixture::1"}
PROMPT_HASH = "a" * 64


def draft(index=0):
    record = {field: None for field in b28.FIELDS}
    record.update({
        "scenario_id": f"fixture-{index}",
        "language": ("es", "en", "ru")[index % 3],
        "category": sorted(b28.CATEGORIES)[index % len(b28.CATEGORIES)],
        "case_type": "normal",
        "profile": "fixture",
        "query_text": f"placeholder-{index}",
        "generator_model": "fixture-generator",
        "generator_date": "2026-01-01",
        "generator_intended_targets": ["fixture::0"],
        "generator_prompt_sha256": PROMPT_HASH,
        "agreement": "n/a",
        "source": "synthetic_llm",
        "review_status": "borrador",
    })
    return record


def decided(index=0):
    record = draft(index)
    record.update({
        "blind_reviewer_model": "fixture-reviewer",
        "blind_reviewer_date": "2026-01-02",
        "blind_reviewer_targets": ["fixture::0"],
        "blind_reviewer_prompt_sha256": PROMPT_HASH,
        "agreement": "acuerdo",
        "final_targets": ["fixture::0"],
        "final_decision_by": "usuario",
        "final_decision_date": "2026-01-03",
        "review_status": "decidido",
    })
    return record


def test_snapshot_manifest_and_referenced_ids():
    corpus, manifest = b28.load_snapshot()
    reviewed = b28._read_jsonl(b28.REVIEWED)
    assert manifest["fragment_count"] == 45
    assert {item for row in reviewed for item in row["reviewed_relevant_fragments"]} <= {
        row["id"] for row in corpus
    }


def test_snapshot_rejects_modified_bytes(tmp_path):
    corpus, manifest = b28.load_snapshot()
    snapshot = tmp_path / "snapshot.jsonl"
    snapshot.write_text(b28._jsonl(corpus) + "\n", encoding="utf-8", newline="\n")
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="SHA-256"):
        b28.load_snapshot(snapshot, manifest_path)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("language", [], "idioma"),
        ("category", "not-a-category", "categoría"),
        ("case_type", "negativo", "case_type"),
        ("profile", [], "profile"),
        ("profile", "   ", "profile"),
        ("generator_intended_targets", ["missing::0"], "IDs"),
        ("generator_intended_targets", [], "IDs"),
        ("generator_date", "2026-02-30", "fecha"),
    ],
)
def test_validator_rejects_invalid_record(field, value, message):
    record = draft()
    record[field] = value
    with pytest.raises(ValueError, match=message):
        b28.validate_records([record], IDS, set())


def test_validator_checks_normalized_queries_and_ids():
    record = draft()
    record["query_text"] = "  Placeholder-A  "
    with pytest.raises(ValueError, match="query_text duplicado"):
        b28.validate_records([record], IDS, {"placeholder-a"})
    with pytest.raises(ValueError, match="scenario_id"):
        b28.validate_records([draft(), draft()], IDS, set())
    with pytest.raises(ValueError, match="query_text duplicado"):
        duplicate = draft(1)
        duplicate["query_text"] = draft()["query_text"].upper()
        b28.validate_records([draft(), duplicate], IDS, set())


def test_validator_collects_errors_across_records():
    first, second = draft(), draft(1)
    first.update({"profile": "", "generator_intended_targets": ["missing::0"]})
    second.update({"profile": "", "query_text": first["query_text"]})
    with pytest.raises(ValueError) as exc:
        b28.validate_records([first, second], IDS, set())
    message = str(exc.value)
    assert "fixture-0" in message and "fixture-1" in message
    assert message.count("profile") == 2
    assert "generator_intended_targets" in message and "query_text duplicado" in message


def test_validator_reports_missing_fields_and_other_errors():
    record = draft()
    del record["profile"]
    record["generator_intended_targets"] = ["missing::0"]
    with pytest.raises(ValueError) as exc:
        b28.validate_records([record], IDS, set())
    message = str(exc.value)
    assert "campos ausentes" in message
    assert "profile" in message and "generator_intended_targets" in message


def test_validator_rejects_queries_from_both_existing_sets():
    previous = b28.existing_queries()
    for path, field in (
        (b28.EXTENDED, "query_text"),
        (b28.REVIEWED, "reviewed_query_text"),
    ):
        record = draft()
        record["query_text"] = b28._read_jsonl(path)[0][field]
        with pytest.raises(ValueError, match="query_text duplicado"):
            b28.validate_records([record], IDS, previous)


def test_validation_demands_independent_review_and_tiebreak():
    record = decided()
    record["blind_reviewer_model"] = record["generator_model"]
    with pytest.raises(ValueError, match="revisión ciega"):
        b28.validate_records([record], IDS, set())
    record = decided()
    record.update({
        "blind_reviewer_targets": ["fixture::1"],
        "agreement": "desacuerdo",
    })
    with pytest.raises(ValueError, match="falta desempate o motivo"):
        b28.validate_records([record], IDS, set())
    record["disagreement_reason"] = "motivo del usuario"
    b28.validate_records([record], IDS, set())
    record["disagreement_reason"] = None
    record.update({
        "tiebreak_model": "fixture-tiebreak",
        "tiebreak_date": "2026-01-03",
        "tiebreak_targets": ["fixture::1"],
        "tiebreak_prompt_sha256": PROMPT_HASH,
        "tiebreak_reason": "fixture",
    })
    b28.validate_records([record], IDS, set())


def test_final_decision_date_and_user_selected_targets_are_validated():
    record = decided()
    record.update({
        "blind_reviewer_targets": ["fixture::1"], "agreement": "desacuerdo",
        "tiebreak_model": "fixture-tiebreak", "tiebreak_date": "2026-01-02",
        "tiebreak_targets": ["fixture::0"], "tiebreak_prompt_sha256": PROMPT_HASH,
        "tiebreak_reason": "fixture",
        "final_targets": ["fixture::1"], "final_decision_date": "2026-12-15",
    })
    b28.validate_records([record], IDS, set())
    record["final_decision_date"] = "2026-02-30"
    with pytest.raises(ValueError, match="fecha de decisión"):
        b28.validate_records([record], IDS, set())
    record["final_decision_date"] = None
    with pytest.raises(ValueError, match="fecha de decisión"):
        b28.validate_records([record], IDS, set())


def test_reviewed_disagreement_does_not_require_a_tiebreak_or_reason():
    record = decided()
    record.update({
        "blind_reviewer_targets": ["fixture::1"], "agreement": "desacuerdo",
        "review_status": "revisado", "final_targets": None, "final_decision_by": None,
        "final_decision_date": None,
    })
    b28.validate_records([record], IDS, set())
    record["review_status"] = "borrador"
    with pytest.raises(ValueError, match="borrador no puede contener revisión"):
        b28.validate_records([record], IDS, set())


def test_tiebreak_reason_requires_complete_tiebreak_and_nonempty_text():
    record = decided()
    record.update({
        "blind_reviewer_targets": ["fixture::1"], "agreement": "desacuerdo",
        "review_status": "revisado", "final_targets": None, "final_decision_by": None,
        "final_decision_date": None,
    })
    record["tiebreak_reason"] = "fixture"
    with pytest.raises(ValueError, match="desempate incompleto"):
        b28.validate_records([record], IDS, set())
    record.update({
        "tiebreak_model": "fixture-tiebreak", "tiebreak_date": "2026-01-03",
        "tiebreak_targets": ["fixture::1"], "tiebreak_prompt_sha256": PROMPT_HASH,
        "tiebreak_reason": "  ",
    })
    with pytest.raises(ValueError, match="desempate incompleto"):
        b28.validate_records([record], IDS, set())
    record["tiebreak_reason"] = "fixture"
    b28.validate_records([record], IDS, set())


def test_import_migrates_legacy_records_and_preserves_review(tmp_path):
    record = decided()
    record.update({
        "blind_reviewer_targets": ["fixture::1"], "agreement": "desacuerdo",
        "review_status": "revisado", "final_targets": None, "final_decision_by": None,
    })
    del record["tiebreak_reason"]
    del record["final_decision_date"]
    master, response = tmp_path / "master.jsonl", tmp_path / "response.json"
    master.write_text(b28._jsonl([record]), encoding="utf-8", newline="\n")
    update = {
        "scenario_id": record["scenario_id"], "tiebreak_model": "fixture-tiebreak",
        "tiebreak_date": "2026-01-03", "tiebreak_targets": ["fixture::1"],
        "tiebreak_prompt_sha256": PROMPT_HASH, "tiebreak_reason": "fixture",
    }
    response.write_text(json.dumps([update]), encoding="utf-8", newline="\n")
    assert b28.import_json(response, master, IDS, set()) == 1
    result, = b28._read_jsonl(master)
    assert result == {**record, "tiebreak_reason": None, "final_decision_date": None, **update}
    assert result["review_status"] == "revisado" and result["final_targets"] is None


def test_export_loads_with_real_benchmark_loader(tmp_path):
    records = [decided(index) for index in range(30)]
    output = tmp_path / "export.jsonl"
    assert b28.export_benchmark(records, IDS, set(), PROMPT_HASH, output) == 30
    loaded = load_benchmark(output)
    assert len(loaded) == 30
    assert loaded[0].relevant_chunk_ids == ["fixture::0"]
    assert loaded[0].metadata["b28"]["review_status"] == "decidido"
    assert loaded[0].metadata["official_evaluation_eligible"] is False
    with pytest.raises(FileExistsError):
        b28.export_benchmark(records, IDS, set(), PROMPT_HASH, output)


def test_export_rejects_incomplete_or_unbalanced(tmp_path):
    output = tmp_path / "export.jsonl"
    with pytest.raises(ValueError, match="30 escenarios decididos"):
        b28.export_benchmark([decided()], IDS, set(), PROMPT_HASH, output)
    records = [decided(index) for index in range(30)]
    records[0]["language"] = "en"
    with pytest.raises(ValueError, match="10 escenarios"):
        b28.export_benchmark(records, IDS, set(), PROMPT_HASH, output)
    assert not output.exists()


def test_blind_packet_contains_full_corpus_without_proposal_or_labels():
    corpus, _ = b28.load_snapshot()
    packets = b28.blind_packets("placeholder-only", corpus)
    assert len(packets) == 1
    packet = packets[0]
    assert len(packet) <= b28.MAX_PACKET
    assert "placeholder-only" in packet
    assert all(record["id"] in packet for record in corpus)
    assert "generator_intended_targets" not in packet
    assert "case_type" not in packet
    assert "category" not in packet
    assert "fixture-generator" not in packet
    generated = b28.generation_packets(corpus)
    assert len(generated) == 1 and len(generated[0]) <= b28.MAX_PACKET
    assert all(record["id"] in generated[0] for record in corpus)


def test_packet_split_is_by_source_and_preserves_every_fragment():
    corpus = [
        {"id": f"source-{i}::0", "source": f"source-{i}", "title": "x", "content": "x" * 35000}
        for i in range(2)
    ]
    packets = b28.blind_packets("placeholder", corpus)
    assert len(packets) == 2
    assert all(len(packet) <= b28.MAX_PACKET for packet in packets)
    assert all(sum(item["id"] in packet for packet in packets) == 1 for item in corpus)


def test_blind_batch_has_only_queries_and_complete_corpus():
    corpus, _ = b28.load_snapshot()
    records = [draft(i) for i in range(30)]
    packets = b28.blind_batch_packets(records, corpus)
    assert len(packets) == 1 and len(packets[0]) <= b28.MAX_PACKET
    prefix, serialized = packets[0].split("\nFRAGMENTOS:\n", 1)
    queries = prefix.split("\nCONSULTAS:\n", 1)[1]
    assert [json.loads(line) for line in queries.splitlines()] == [
        {"scenario_id": r["scenario_id"], "query_text": r["query_text"]} for r in records
    ]
    assert [json.loads(line) for line in serialized.splitlines()] == corpus
    assert all(field not in prefix for field in ("generator_intended_targets", "category", "case_type", "profile"))


def test_blind_batch_splits_by_scenario():
    corpus = [{"id": "fixture::0", "source": "fixture", "title": "x", "content": "x" * 59000}]
    records = [dict(draft(i), query_text=f"{i}:" + "q" * 600) for i in range(3)]
    packets = b28.blind_batch_packets(records, corpus)
    assert len(packets) == 3 and all(len(packet) <= b28.MAX_PACKET for packet in packets)
    assert all(packet.count('"id":"fixture::0"') == 1 for packet in packets)


def test_tiebreak_requires_disagreement_and_exposes_only_proposals():
    record = decided()
    with pytest.raises(ValueError, match="desacuerdo"):
        b28.tiebreak_packets(record, [])
    record.update({
        "review_status": "revisado",
        "agreement": "desacuerdo",
        "blind_reviewer_targets": ["fixture::1"],
        "final_targets": None,
        "final_decision_by": None,
        "disagreement_reason": "fixture",
    })
    packet = b28.tiebreak_packets(record, [])[0]
    assert "fixture::0" in packet and "fixture::1" in packet
    assert "fixture-generator" not in packet and "case_type" not in packet


def test_tiebreak_batch_is_blind_alternating_and_selects_disagreements():
    corpus, _ = b28.load_snapshot()
    records = []
    for i in range(4):
        record = draft(i)
        record.update({
            "review_status": "revisado", "agreement": "desacuerdo",
            "blind_reviewer_targets": ["fixture::1"],
        })
        records.append(record)
    records[2]["agreement"] = "acuerdo"
    packet, = b28.tiebreak_batch_packets(records[::-1], corpus)
    assert len(packet) <= b28.MAX_PACKET
    prefix, serialized = packet.split("\nFRAGMENTOS:\n", 1)
    scenarios = [json.loads(line) for line in prefix.split("\nESCENARIOS:\n", 1)[1].splitlines()]
    assert [row["scenario_id"] for row in scenarios] == ["fixture-0", "fixture-1", "fixture-3"]
    assert all(set(row) == {"scenario_id", "query_text", "A", "B"} for row in scenarios)
    assert [(row["A"], row["B"]) for row in scenarios] == [
        (["fixture::0"], ["fixture::1"]), (["fixture::1"], ["fixture::0"]),
        (["fixture::0"], ["fixture::1"]),
    ]
    assert [json.loads(line) for line in serialized.splitlines()] == corpus
    assert all(field not in prefix for field in ("category", "case_type", "profile", "fixture-generator"))


def test_import_updates_draft_and_never_overwrites_decision(tmp_path):
    master = tmp_path / "master.jsonl"
    response = tmp_path / "response.json"
    response.write_text(json.dumps([draft()]), encoding="utf-8", newline="\n")
    assert b28.import_json(response, master, IDS, set()) == 1
    updated = decided()
    response.write_text(json.dumps([updated]), encoding="utf-8", newline="\n")
    assert b28.import_json(response, master, IDS, set()) == 1
    frozen = master.read_bytes()
    response.write_text(json.dumps([{"scenario_id": "fixture-0", "final_targets": ["fixture::1"]}]), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="no se puede sobrescribir"):
        b28.import_json(response, master, IDS, set())
    assert master.read_bytes() == frozen


def test_import_is_transactional_on_invalid_batch(tmp_path):
    master = tmp_path / "master.jsonl"
    response = tmp_path / "response.json"
    master.write_text(b28._jsonl([draft()]), encoding="utf-8", newline="\n")
    original = master.read_bytes()
    invalid = draft(2)
    invalid["generator_intended_targets"] = ["missing::0"]
    response.write_text(json.dumps([draft(1), invalid]), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="IDs"):
        b28.import_json(response, master, IDS, set())
    assert master.read_bytes() == original
