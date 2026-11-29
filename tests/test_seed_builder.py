import gzip
import json
import pickle
from pathlib import Path

from scripts.build_seed_snapshots import build_all_seeds


def test_build_all_seeds_generates_numeric_doc_ids_and_vbyte_compressed_postings(tmp_path: Path):
    seed_data = tmp_path / "seed_data"
    seed_data.mkdir()

    tourism = {
        "data": [
            {
                "title": "Vịnh Hạ Long",
                "paragraphs": [
                    {"context": "Vịnh Hạ Long là di sản thiên nhiên thế giới.", "qas": []},
                    {"context": "Du lịch vịnh Hạ Long thu hút khách quốc tế.", "qas": []},
                ],
            }
        ]
    }
    with gzip.open(seed_data / "train_vietnam_tourism.json.gz", "wt", encoding="utf-8") as f:
        json.dump(tourism, f, ensure_ascii=False)

    shopee_rows = [
        {"id": "101", "review": "Giao hàng nhanh đóng gói đẹp", "rating": 5, "label": "positive"},
        {"id": "102", "review": "Giao hàng hơi chậm nhưng hàng đẹp", "rating": 4, "label": "positive"},
    ]
    with gzip.open(seed_data / "shopee_reviews_dataset.jsonl.gz", "wt", encoding="utf-8") as f:
        for row in shopee_rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    out_dir = tmp_path / "seed_storage"
    summary = build_all_seeds(seed_data_dir=str(seed_data), output_dir=str(out_dir))

    assert summary["vietnam_tourism"]["total_documents"] == 2
    assert summary["shopee_reviews"]["total_documents"] == 2

    # Xác minh thực sự có nén VByte trong postings.bin
    with open(out_dir / "shopee_reviews" / "index.pkl", "rb") as f:
        meta = pickle.load(f)
    entry = meta["dictionary"]["giao"]
    with open(out_dir / "shopee_reviews" / "postings.bin", "rb") as pf:
        pf.seek(entry.offset)
        payload = pickle.loads(pf.read(entry.length))
    assert payload["doc_ids_bytes"] is not None
    assert payload["uncompressed_doc_ids"] == []
