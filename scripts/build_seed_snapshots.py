import gzip
import json
import os
from pathlib import Path
import sys
from typing import Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.contracts import UpsertRequest
from core.ingestion.indexer import InMemoryInvertedIndex
from core.ingestion.pipeline import process_and_ingest


def load_tourism_requests(gz_path: Path) -> List[UpsertRequest]:
    """Đọc tập dữ liệu Vietnam Tourism (.json.gz) thành danh sách UpsertRequest với doc_id số."""
    with gzip.open(gz_path, "rt", encoding="utf-8") as f:
        articles = json.load(f)["data"]
    requests: List[UpsertRequest] = []
    idx = 0
    for article in articles:
        title = article.get("title", "")
        for para in article.get("paragraphs", []):
            context = para.get("context", "").strip()
            if not context:
                continue
            requests.append(
                UpsertRequest(doc_id=str(idx), content=context, metadata={"title": title})
            )
            idx += 1
    return requests


def load_shopee_requests(gz_path: Path) -> List[UpsertRequest]:
    """Đọc tập dữ liệu Shopee Reviews (.jsonl.gz) thành danh sách UpsertRequest với doc_id số."""
    requests: List[UpsertRequest] = []
    with gzip.open(gz_path, "rt", encoding="utf-8") as f:
        for idx, line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            content = str(item.get("review", "")).strip()
            if not content:
                continue
            requests.append(
                UpsertRequest(
                    doc_id=str(idx),
                    content=content,
                    metadata={
                        "original_id": item.get("id"),
                        "rating": item.get("rating"),
                        "label": item.get("label"),
                    },
                )
            )
    return requests


def build_all_seeds(
    seed_data_dir: str = "seed_data",
    output_dir: str = "seed_storage",
) -> Dict[str, Dict[str, int]]:
    """Dựng các snapshot seed trên đĩa với doc_id số để kích hoạt nén VByte."""
    data_root = Path(seed_data_dir)
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    datasets = {
        "vietnam_tourism": load_tourism_requests(data_root / "train_vietnam_tourism.json.gz"),
        "shopee_reviews": load_shopee_requests(data_root / "shopee_reviews_dataset.jsonl.gz"),
    }

    summary: Dict[str, Dict[str, int]] = {}
    for name, requests in datasets.items():
        target = out_root / name
        idx = InMemoryInvertedIndex()
        try:
            process_and_ingest(requests, index=idx, storage_dir=str(target))
            summary[name] = {
                "total_documents": idx.get_total_documents(),
                "vocabulary_size": len(idx.get_vocabulary()),
                "index_pkl_bytes": os.path.getsize(target / "index.pkl"),
                "postings_bin_bytes": os.path.getsize(target / "postings.bin"),
            }
        finally:
            idx.close()
    return summary


if __name__ == "__main__":
    report = build_all_seeds()
    for name, stats in report.items():
        print(
            f"[Seed] {name}: {stats['total_documents']} docs | "
            f"{stats['vocabulary_size']} terms | "
            f"index.pkl={stats['index_pkl_bytes'] / 1024 / 1024:.2f} MB | "
            f"postings.bin={stats['postings_bin_bytes'] / 1024 / 1024:.2f} MB"
        )
