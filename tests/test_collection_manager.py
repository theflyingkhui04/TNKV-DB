from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

from core.contracts import UpsertRequest
from core.ingestion.indexer import InMemoryInvertedIndex
from core.ingestion.pipeline import process_and_ingest
from core.search.vectorizer_cache import VectorizerCache
from core.storage.collection_manager import CollectionManager
from core.storage.errors import (
    CollectionNotFoundError,
    DocumentLimitExceededError,
    InvalidCollectionNameError,
    ReadOnlyCollectionError,
    StorageUnavailableError,
)
from core.storage.snapshot_store import LocalSnapshotStore


def _prepare_seed(seed_root: Path, name: str, docs: list[tuple[str, str]]) -> None:
    target = seed_root / name
    target.mkdir(parents=True, exist_ok=True)
    idx = InMemoryInvertedIndex()
    try:
        process_and_ingest(
            [UpsertRequest(doc_id=d, content=c) for d, c in docs],
            index=idx,
            storage_dir=str(target),
        )
    finally:
        idx.close()


def _make_manager(tmp_path: Path, max_active: int = 10, max_docs: int = 5000) -> CollectionManager:
    seed_root = tmp_path / "seed_storage"
    _prepare_seed(seed_root, "vietnam_tourism", [("0", "vinh ha long quang ninh")])
    _prepare_seed(seed_root, "shopee_reviews", [("0", "giao hang nhanh dong goi dep")])
    store = LocalSnapshotStore(str(tmp_path / "remote_store"))
    cache = VectorizerCache()
    mgr = CollectionManager(
        snapshot_store=store,
        vectorizer_cache=cache,
        storage_root=str(tmp_path / "runtime_storage"),
        seed_root=str(seed_root),
        max_active_workspaces=max_active,
        max_user_documents=max_docs,
    )
    mgr.initialize_seeds()
    return mgr


def test_seed_collections_are_readonly_and_hidden_workspaces(tmp_path: Path):
    mgr = _make_manager(tmp_path)
    try:
        seeds = mgr.list_collections()
        assert sorted(c.name for c in seeds) == ["shopee_reviews", "vietnam_tourism"]

        with pytest.raises(ReadOnlyCollectionError):
            mgr.ingest_documents("vietnam_tourism", [UpsertRequest(doc_id="99", content="test")])
        with pytest.raises(ReadOnlyCollectionError):
            mgr.clear_collection("shopee_reviews")
        with pytest.raises(ReadOnlyCollectionError):
            mgr.delete_collection("vietnam_tourism")

        ws = mgr.create_workspace()
        assert ws.name.startswith("ws-") and len(ws.name) == 11
        # Workspace riêng không lộ ra trong list_collections công khai
        assert [c.name for c in mgr.list_collections()] == [c.name for c in seeds]
    finally:
        mgr.close_all()


def test_workspace_multi_batch_ingest_reloads_after_lru_eviction(tmp_path: Path):
    mgr = _make_manager(tmp_path, max_active=2, max_docs=5000)
    try:
        ws1 = mgr.create_workspace()
        mgr.ingest_documents(ws1.name, [UpsertRequest(doc_id="1", content="hoc may co ban")])
        mgr.ingest_documents(ws1.name, [UpsertRequest(doc_id="2", content="truy xuat thong tin")])

        # Tạo thêm 2 workspace để ép ws1 bị đẩy khỏi LRU (max_active=2)
        ws2 = mgr.create_workspace()
        mgr.ingest_documents(ws2.name, [UpsertRequest(doc_id="1", content="du lieu hai")])
        ws3 = mgr.create_workspace()
        mgr.ingest_documents(ws3.name, [UpsertRequest(doc_id="1", content="du lieu ba")])

        assert ws1.name not in mgr._user_indices

        # Truy cập lại ws1 -> tự tải từ SnapshotStore và còn đủ cả 2 đợt nạp
        reloaded_idx = mgr.get_index(ws1.name)
        assert reloaded_idx.get_total_documents() == 2
        assert reloaded_idx.get_postings("may") is not None
        assert reloaded_idx.get_postings("truy") is not None
    finally:
        mgr.close_all()


def test_document_limit_name_validation_and_ttl_cleanup(tmp_path: Path):
    mgr = _make_manager(tmp_path, max_docs=2)
    try:
        with pytest.raises(InvalidCollectionNameError):
            mgr.get_index("../etc/passwd")
        with pytest.raises(CollectionNotFoundError):
            mgr.get_index("ws-deadbeef")

        ws = mgr.create_workspace()
        with pytest.raises(DocumentLimitExceededError):
            mgr.ingest_documents(
                ws.name,
                [
                    UpsertRequest(doc_id="1", content="a"),
                    UpsertRequest(doc_id="2", content="b"),
                    UpsertRequest(doc_id="3", content="c"),
                ],
            )
        # Lỗi vượt hạn mức không được làm hỏng trạng thái workspace
        assert mgr.get_index(ws.name).get_total_documents() == 0

        # Giả lập workspace hết hạn 20 ngày
        meta = mgr.snapshot_store.get_collection_meta(ws.name)
        assert meta is not None
        meta["last_accessed_at"] = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
        mgr.snapshot_store.upsert_collection_meta(meta)

        deleted = mgr.cleanup_expired_workspaces(ttl_days=14)
        assert deleted == [ws.name]
        assert mgr.collection_exists(ws.name) is False
    finally:
        mgr.close_all()


def test_empty_ingest_batch_is_noop_and_validates_workspace(tmp_path: Path):
    mgr = _make_manager(tmp_path)
    try:
        ws = mgr.create_workspace()
        assert mgr.ingest_documents(ws.name, []) == 0
        assert mgr.get_index(ws.name).get_total_documents() == 0

        with pytest.raises(CollectionNotFoundError):
            mgr.ingest_documents("ws-deadbeef", [])
    finally:
        mgr.close_all()


def test_ingest_failure_evicts_uncommitted_index_and_invalidates_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mgr = _make_manager(tmp_path)
    try:
        ws = mgr.create_workspace()
        assert mgr.ingest_documents(ws.name, [UpsertRequest(doc_id="1", content="du lieu dot mot")]) == 1

        idx = mgr.get_index(ws.name)
        mgr.vectorizer_cache.get_or_build(ws.name, "manual", idx)
        assert (ws.name, "manual") in mgr.vectorizer_cache._entries

        def _failing_upload(name: str, local_dir: str) -> int:
            raise StorageUnavailableError("simulated upload failure")

        monkeypatch.setattr(mgr.snapshot_store, "upload_snapshot", _failing_upload)

        with pytest.raises(StorageUnavailableError):
            mgr.ingest_documents(ws.name, [UpsertRequest(doc_id="2", content="du lieu dot hai")])

        assert ws.name not in mgr._user_indices
        assert (ws.name, "manual") not in mgr.vectorizer_cache._entries

        monkeypatch.undo()
        reloaded = mgr.get_index(ws.name)
        assert reloaded.get_total_documents() == 1
        assert "1" in reloaded.documents
        assert "2" not in reloaded.documents
        assert reloaded.get_postings("hai") is None
    finally:
        mgr.close_all()
