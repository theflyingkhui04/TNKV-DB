from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi.testclient import TestClient

from core.contracts import UpsertRequest
from core.ingestion.indexer import InMemoryInvertedIndex
from core.ingestion.pipeline import process_and_ingest
import core.runtime as runtime_mod
from core.runtime import get_runtime, init_runtime, reset_runtime
from core.storage.snapshot_store import LocalSnapshotStore
from main import app


def _create_seed_storage(seed_root: Path) -> None:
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


def _setup_test_runtime(tmp_path: Path, monkeypatch, ping_ok: bool = True) -> LocalSnapshotStore:
    seed_root = tmp_path / "seed_storage"
    _create_seed_storage(seed_root)

    store = LocalSnapshotStore(str(tmp_path / "remote"))
    if not ping_ok:
        monkeypatch.setattr(store, "ping", lambda timeout_sec=5.0: False)

    monkeypatch.setenv("MAINTENANCE_TOKEN", "secret-token-123")
    init_runtime(
        snapshot_store=store,
        storage_root=str(tmp_path / "runtime_storage"),
        seed_root=str(seed_root),
    )
    return store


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


def test_ingestion_validation_and_error_cases(tmp_path: Path, monkeypatch):
    _setup_test_runtime(tmp_path, monkeypatch)
    try:
        client = TestClient(app)
        ws_name = client.post("/collections").json()["name"]

        # 1. Non-UTF-8 bytes -> 422
        res = client.post(
            f"/ingestion/collections/{ws_name}/bulk",
            content=b"\xff\xfe\xfd",
            headers={"Content-Type": "application/json"},
        )
        assert res.status_code == 422

        # 2. Malformed JSON -> 422
        res = client.post(
            f"/ingestion/collections/{ws_name}/bulk",
            content=b"{not valid json",
            headers={"Content-Type": "application/json"},
        )
        assert res.status_code == 422

        # 3. Invalid schema payload -> 422
        res = client.post(
            f"/ingestion/collections/{ws_name}/bulk",
            json=[{"doc_id": "1"}],
        )
        assert res.status_code == 422

        # 4. Invalid Content-Length header -> 400
        res = client.post(
            f"/ingestion/collections/{ws_name}/bulk",
            content=b"[]",
            headers={"Content-Type": "application/json", "Content-Length": "not-an-int"},
        )
        assert res.status_code == 400

        # 5. DocumentLimitExceededError -> 400
        monkeypatch.setattr(get_runtime().collection_manager, "max_user_documents", 2)
        res = client.post(
            f"/ingestion/collections/{ws_name}/bulk",
            json=[
                {"doc_id": "1", "content": "mot"},
                {"doc_id": "2", "content": "hai"},
                {"doc_id": "3", "content": "ba"},
            ],
        )
        assert res.status_code == 400
    finally:
        reset_runtime()


def test_search_algorithms_and_empty_workspace(tmp_path: Path, monkeypatch):
    _setup_test_runtime(tmp_path, monkeypatch)
    try:
        client = TestClient(app)
        ws_name = client.post("/collections").json()["name"]

        empty_res = client.get(f"/search/collections/{ws_name}", params={"q": "ha long"})
        assert empty_res.status_code == 200
        assert empty_res.json()["total_found"] == 0
        assert empty_res.json()["results"] == []

        for algo in ("bm25", "bm25+", "sklearn"):
            res = client.get(
                "/search/collections/vietnam_tourism",
                params={"q": "ha long", "algorithm": algo},
            )
            assert res.status_code == 200
            assert res.json()["total_found"] >= 1

        bad_algo = client.get(
            "/search/collections/vietnam_tourism",
            params={"q": "ha long", "algorithm": "invalid_algo"},
        )
        assert bad_algo.status_code == 400
    finally:
        reset_runtime()


def test_smart_search_spell_check_rocchio_and_rankers(tmp_path: Path, monkeypatch):
    _setup_test_runtime(tmp_path, monkeypatch)
    try:
        client = TestClient(app)
        ws_name = client.post("/collections").json()["name"]

        ingest_res = client.post(
            f"/ingestion/collections/{ws_name}/bulk",
            json=[
                {"doc_id": "1", "content": "tim kiem thong tin bang vector thua"},
                {"doc_id": "2", "content": "co so du lieu do thi"},
            ],
        )
        assert ingest_res.status_code == 200

        spell_res = client.post(
            "/smart/search",
            json={
                "query": "vectro",
                "collection_name": ws_name,
                "ranker": "tfidf",
                "use_spell_check": True,
            },
        )
        assert spell_res.status_code == 200
        assert spell_res.json()["corrected_query"] == "vector"
        assert spell_res.json()["total_found"] >= 1

        rocchio_res = client.post(
            "/smart/search",
            json={
                "query": "tim kiem",
                "collection_name": ws_name,
                "ranker": "tfidf",
                "use_rocchio": True,
                "positive_feedback_ids": ["1"],
            },
        )
        assert rocchio_res.status_code == 200
        assert rocchio_res.json()["total_found"] >= 1

        bad_ranker = client.post(
            "/smart/search",
            json={
                "query": "vector",
                "collection_name": ws_name,
                "ranker": "unknown_ranker",
            },
        )
        assert bad_ranker.status_code == 400
    finally:
        reset_runtime()


def test_maintenance_cleanup_deletes_expired_and_checks_unset_token(tmp_path: Path, monkeypatch):
    store = _setup_test_runtime(tmp_path, monkeypatch)
    try:
        client = TestClient(app)
        ws_expired = client.post("/collections").json()["name"]
        ws_fresh = client.post("/collections").json()["name"]

        meta = store.get_collection_meta(ws_expired)
        assert meta is not None
        meta["last_accessed_at"] = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
        store.upsert_collection_meta(meta)

        res = client.post("/maintenance/cleanup", headers={"X-Maintenance-Token": "secret-token-123"})
        assert res.status_code == 200
        assert res.json()["deleted_count"] == 1
        assert res.json()["deleted_workspaces"] == [ws_expired]

        assert client.get(f"/collections/{ws_expired}").status_code == 404
        assert client.get(f"/collections/{ws_fresh}").status_code == 200

        monkeypatch.delenv("MAINTENANCE_TOKEN", raising=False)
        unset_res = client.post("/maintenance/cleanup", headers={"X-Maintenance-Token": "secret-token-123"})
        assert unset_res.status_code == 403
    finally:
        reset_runtime()


def test_app_lifespan_initializes_and_resets_runtime(tmp_path: Path, monkeypatch):
    seed_root = tmp_path / "seed_storage"
    _create_seed_storage(seed_root)

    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path / "runtime_storage"))
    monkeypatch.setenv("SEED_STORAGE_ROOT", str(seed_root))
    reset_runtime()

    try:
        with TestClient(app) as client:
            health_res = client.get("/health")
            assert health_res.status_code == 200
            assert health_res.json()["status"] == "ok"

            cols_res = client.get("/collections")
            assert cols_res.status_code == 200
            names = sorted(c["name"] for c in cols_res.json()["collections"])
            assert names == ["shopee_reviews", "vietnam_tourism"]

            search_res = client.get("/search/collections/vietnam_tourism", params={"q": "ha long"})
            assert search_res.status_code == 200
            assert search_res.json()["total_found"] == 1

        assert runtime_mod._runtime is None
    finally:
        reset_runtime()
