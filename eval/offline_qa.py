"""Evaluate BM25 fallback on repository documents, without touching the live index."""

import os
from unittest.mock import patch

import requests
import yaml

from app.knowledge import local_kb
from eval.run_qa_eval import QA_SPEC_PATH, run_case


def main():
    spec = yaml.safe_load(QA_SPEC_PATH.read_text(encoding="utf-8"))
    with patch.dict(os.environ, KB_HYBRID="1"):
        chunks = local_kb.build_chunks()
        if not chunks:
            raise RuntimeError("No documents")
        with (
            patch.object(local_kb, "load_index", return_value=(None, chunks)),
            patch.object(
                local_kb.EmbeddingClient, "embed", side_effect=requests.Timeout
            ),
        ):
            rows = [run_case(case, 5) for case in spec["cases"]]
    print(
        f"chunks={len(chunks)} n={len(rows)} "
        f"top1={sum(r['top1'] for r in rows)} top5={sum(r['hit'] for r in rows)}"
    )
    print("misses", [r["id"] for r in rows if not r["hit"]])


if __name__ == "__main__":
    main()
