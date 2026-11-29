from pathlib import Path
from fastapi.testclient import TestClient

from core.contracts import UpsertRequest
from core.ingestion.indexer import InMemoryInvertedIndex
from core.ingestion.pipeline import process_and_ingest
from core.runtime import init_runtime, reset_runtime
from core.storage.snapshot_store import LocalSnapshotStore
from main import app


def _setup_test_runtime(tmp_path: Path, monkeypatch, ping_ok: bool = True) -> None:
    seed_root = tmp_path / "seed_storage"
    seed_docs = {
        "vietnam_tourism": [
            UpsertRequest(doc_id="0", content="vinh ha long quang ninh dep"),
            UpsertRequest(doc_id="1", content="pho co hoi an da nang"),
        ],
        "shopee_reviews": [
            UpsertRequest(doc_id="0", content="san pham chat luong giao nhanh"),
        ],
    }
    for name, docs in seed_docs.items():
        d = seed_root / name
        d.mkdir(parents=True, exist_ok=True)
        idx = InMemoryInvertedIndex()
        try:
            process_and_ingest(docs, index=idx, storage_dir=str(d))
        finally:
            idx.close()

    store = LocalSnapshotStore(str(tmp_path / "remote"))
    if not ping_ok:
        monkeypatch.setattr(store, "ping", lambda timeout_sec=5.0: False)

    monkeypatch.setenv("MAINTENANCE_TOKEN", "secret-token-123")
    init_runtime(
        snapshot_store=store,
        storage_root=str(tmp_path / "runtime_storage"),
        seed_root=str(seed_root),
    )


def test_collections_ingestion_search_smart_and_limits(tmp_path: Path, monkeypatch):
    _setup_test_runtime(tmp_path, monkeypatch)
    try:
        client = TestClient(app)

        # 1. Health & seed list
        res = client.get("/health")
        assert res.status_code == 200
        assert res.json()["status"] == "ok"

        res = client.get("/collections")
        assert res.status_code == 200
        names = [c["name"] for c in res.json()["collections"]]
        assert sorted(names) == ["shopee_reviews", "vietnam_tourism"]

        # 2. Chặn ghi vào seed READONLY và route cũ
        assert client.post(
            "/ingestion/collections/vietnam_tourism/bulk",
            json=[{"doc_id": "1", "content": "hack"}],
        ).status_code == 403
        assert client.post("/ingestion/bulk", json=[{"doc_id": "1", "content": "old"}]).status_code == 403
        assert client.delete("/ingestion/clear").status_code == 403

        # 3. Tạo workspace mới, search khi rỗng không lỗi
        res = client.post("/collections")
        assert res.status_code == 201
        ws_name = res.json()["name"]
        assert ws_name.startswith("ws-")

        info_res = client.get(f"/collections/{ws_name}")
        assert info_res.status_code == 200
        assert info_res.json()["name"] == ws_name
        assert info_res.json()["is_seed"] is False

        assert client.get("/collections/ws-00000000").status_code == 404
        assert client.get("/collections/invalid_name!").status_code == 400

        empty_search = client.post("/smart/search", json={"query": "hello", "collection_name": ws_name})
        assert empty_search.status_code == 200
        assert empty_search.json()["total_found"] == 0

        # 4. Nạp dữ liệu vào workspace riêng và tìm kiếm
        res = client.post(
            f"/ingestion/collections/{ws_name}/bulk",
            json=[{"doc_id": "1", "content": "tim kiem thong tin bang vector thua"}],
        )
        assert res.status_code == 200
        assert res.json()["success_count"] == 1

        res = client.post(
            "/smart/search",
            json={"query": "vector thua", "collection_name": ws_name, "ranker": "bm25"},
        )
        assert res.status_code == 200
        assert res.json()["total_found"] == 1

        # 5. Chặn payload vượt 5 MB (413)
        oversized = [{"doc_id": "2", "content": "a" * (5 * 1024 * 1024 + 100)}]
        res = client.post(f"/ingestion/collections/{ws_name}/bulk", json=oversized)
        assert res.status_code == 413

        # 6. Clear & Delete workspace
        clear_res = client.delete(f"/ingestion/collections/{ws_name}/clear")
        assert clear_res.status_code == 200
        assert client.post("/smart/search", json={"query": "vector", "collection_name": ws_name}).json()["total_found"] == 0

        assert client.delete("/collections/vietnam_tourism").status_code == 403
        del_res = client.delete(f"/collections/{ws_name}")
        assert del_res.status_code == 200
        assert del_res.json()["deleted"] is True
        assert client.get(f"/collections/{ws_name}").status_code == 404

        # 7. Maintenance cleanup kiểm tra token
        assert client.post("/maintenance/cleanup").status_code == 403
        res = client.post("/maintenance/cleanup", headers={"X-Maintenance-Token": "secret-token-123"})
        assert res.status_code == 200
        assert res.json()["deleted_count"] == 0
    finally:
        reset_runtime()


def test_health_degraded_still_serves_seed_collections(tmp_path: Path, monkeypatch):
    _setup_test_runtime(tmp_path, monkeypatch, ping_ok=False)
    try:
        client = TestClient(app)
        res = client.get("/health")
        assert res.status_code == 200
        assert res.json()["status"] == "degraded"
        assert res.json()["supabase_connected"] is False

        search_res = client.get("/search/collections/vietnam_tourism", params={"q": "ha long"})
        assert search_res.status_code == 200
        assert search_res.json()["total_found"] == 1

        doc_res = client.get("/search/collections/vietnam_tourism/documents/0")
        assert doc_res.status_code == 200
        assert doc_res.json()["doc_id"] == "0"

        stats_res = client.get("/search/collections/vietnam_tourism/debug/stats")
        assert stats_res.status_code == 200
        assert stats_res.json()["collection_name"] == "vietnam_tourism"
        assert stats_res.json()["total_documents"] == 2

        postings_res = client.get("/search/collections/vietnam_tourism/debug/postings/long")
        assert postings_res.status_code == 200
        assert postings_res.json()["term"] == "long"

        legacy_stats = client.get("/search/debug/stats")
        assert legacy_stats.status_code == 200
        assert legacy_stats.json()["collection_name"] == "vietnam_tourism"

        legacy_postings = client.get("/search/debug/postings/long")
        assert legacy_postings.status_code == 200
        assert legacy_postings.json()["term"] == "long"
    finally:
        reset_runtime()
