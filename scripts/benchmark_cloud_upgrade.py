from pathlib import Path
import pickle
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.ingestion.indexer import InMemoryInvertedIndex
from core.search.ranker import search as ranker_search
from core.search.utils import tokenize
from core.search.vectorizer import get_vectorizer
from core.search.vectorizer_cache import VectorizerCache


def measure_vbyte_doc_id_savings(seed_dir: Path) -> None:
    """Đo tỷ lệ tiết kiệm dung lượng doc_id nhờ nén VByte + Gap Encoding."""
    with open(seed_dir / "index.pkl", "rb") as f:
        meta = pickle.load(f)
    raw_int32_bytes = 0
    vbyte_bytes = 0
    with open(seed_dir / "postings.bin", "rb") as pf:
        for entry in meta["dictionary"].values():
            pf.seek(entry.offset)
            payload = pickle.loads(pf.read(entry.length))
            if payload.get("doc_ids_bytes") is not None:
                raw_int32_bytes += payload["df"] * 4
                vbyte_bytes += len(payload["doc_ids_bytes"])
    saving_pct = (1 - vbyte_bytes / raw_int32_bytes) * 100 if raw_int32_bytes else 0.0
    print(f"VByte doc_id size: {raw_int32_bytes:,} B -> {vbyte_bytes:,} B (giảm {saving_pct:.1f}%)")


def measure_cache_speedup(seed_dir: Path, algo: str = "bm25", runs: int = 20) -> None:
    """Đo độ trễ tìm kiếm có và không có VectorizerCache trên snapshot mẫu."""
    idx = InMemoryInvertedIndex()
    idx.load_from_disk(str(seed_dir))
    queries = [tokenize(q) for q in ["giao hang nhanh", "dong goi dep", "san pham chat luong", "giao hang cham"]]

    try:
        # Không cache (hành vi cũ)
        t0 = time.perf_counter()
        for i in range(runs):
            vec = get_vectorizer(algo)
            vec.build_vectors(idx)
            ranker_search(vec, queries[i % len(queries)], top_k=10)
        uncached_ms = (time.perf_counter() - t0) * 1000 / runs

        # Có VectorizerCache (làm ấm 1 lần)
        cache = VectorizerCache()
        cache.get_or_build("shopee_reviews", algo, idx)
        t1 = time.perf_counter()
        for i in range(runs):
            vec = cache.get_or_build("shopee_reviews", algo, idx)
            ranker_search(vec, queries[i % len(queries)], top_k=10)
        cached_ms = (time.perf_counter() - t1) * 1000 / runs

        speedup = uncached_ms / cached_ms if cached_ms > 0 else 0.0
        print(f"Latency ({algo}, {idx.get_total_documents()} docs): {uncached_ms:.2f} ms -> {cached_ms:.2f} ms ({speedup:.1f}x nhanh hơn)")
    finally:
        idx.close()


if __name__ == "__main__":
    shopee_dir = Path("seed_storage/shopee_reviews")
    measure_vbyte_doc_id_savings(shopee_dir)
    for algorithm in ("manual", "bm25"):
        measure_cache_speedup(shopee_dir, algo=algorithm)
