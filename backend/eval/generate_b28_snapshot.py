r"""Generate the B28 corpus snapshot in an isolated copy, never in tests or CI.

Run under the unmodified B26c guard; no network or device exceptions were used.
The guard.py must be in B26C_TEMP and the copy must be inside B26C_TEMP. In
PowerShell, from the isolated copy, reproduce the run with:

    $env:B26C_TEMP = '<absolute-temporary-directory>'
    $env:B28_SOURCE_COMMIT = '809c6e9332fe128507f8344ae7b12bac17adbb5b'
    $env:PYTHONPATH = "$env:B26C_TEMP;$PWD\backend"
    $env:PYTHONIOENCODING = 'utf-8'; $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:ENABLE_SEMANTIC_SEARCH = '0'; $env:HF_HUB_OFFLINE = '1'
    $env:TRANSFORMERS_OFFLINE = '1'; $env:HF_HUB_DISABLE_TELEMETRY = '1'
    $env:TEMP = $env:B26C_TEMP; $env:TMP = $env:B26C_TEMP
    & '<absolute-original-repository>\venv311\Scripts\python.exe' -c "import guard, runpy; runpy.run_path(r'backend\eval\generate_b28_snapshot.py', run_name='__main__')"
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
from datetime import datetime, timezone


def main() -> None:
    ROOT = Path(__file__).resolve().parents[2]
    TEMP = Path(os.environ["B26C_TEMP"]).resolve()
    if not ROOT.is_relative_to(TEMP) or ROOT == TEMP:
        raise RuntimeError("The snapshot generator must run inside an isolated copy in B26C_TEMP")
    if os.environ.get("ENABLE_SEMANTIC_SEARCH") != "0":
        raise RuntimeError("ENABLE_SEMANTIC_SEARCH must be 0")

    sys.path.insert(0, str(ROOT / "backend"))
    from enhanced_rag import OfficialDocumentLibrary

    spec = importlib.util.spec_from_file_location(
        "b28_snapshot_chunks", ROOT / "backend" / "retrieval" / "chunks.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load the corpus chunk builder")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    chunks = module.build_chunks_from_library(OfficialDocumentLibrary(project_root=ROOT))
    records = sorted(
        ({"id": c.id, "source": c.source, "title": c.title, "content": c.content}
         for c in chunks),
        key=lambda record: record["id"],
    )
    ids = [record["id"] for record in records]
    if len(ids) != len(set(ids)):
        raise ValueError("Corpus contains duplicate fragment IDs")
    reviewed = ROOT / "data" / "eval" / "benchmark_extended_reviewed_114.jsonl"
    referenced = {
        item
        for line in reviewed.read_text(encoding="utf-8").splitlines()
        if line.strip()
        for item in json.loads(line)["reviewed_relevant_fragments"]
    }
    unknown = referenced - set(ids)
    if unknown:
        raise ValueError(f"Reviewed benchmark references missing corpus IDs: {sorted(unknown)}")
    payload = "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        for record in records
    ).encode("utf-8")
    manifest = {
        "fragment_count": len(records),
        "content_characters": sum(len(record["content"]) for record in records),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "source_commit": os.environ["B28_SOURCE_COMMIT"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    out = ROOT / "data" / "eval" / "b28"
    out.mkdir(parents=True, exist_ok=True)
    (out / "corpus_snapshot.jsonl").write_bytes(payload)
    (out / "corpus_snapshot.manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(json.dumps(manifest, ensure_ascii=False))
    print("Reviewed IDs:", len(referenced), "all present")
    print("Heavy imports:", sorted(
        name for name in ("torch", "sentence_transformers", "transformers", "requests")
        if name in sys.modules
    ))


if __name__ == "__main__":
    main()
