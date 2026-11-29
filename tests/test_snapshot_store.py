from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from core.storage.errors import (
    CollectionNotFoundError,
    DocumentLimitExceededError,
    InvalidCollectionNameError,
    ReadOnlyCollectionError,
    StorageUnavailableError,
    TNKVStorageError,
)
from core.storage.snapshot_store import (
    LocalSnapshotStore,
    SupabaseSnapshotStore,
    create_snapshot_store_from_env,
)


def test_local_snapshot_store_upload_download_and_ttl(tmp_path: Path):
    store = LocalSnapshotStore(str(tmp_path / "remote_store"))
    src = tmp_path / "src_ws"
    src.mkdir()
    (src / "index.pkl").write_bytes(b"fake-index")
    (src / "postings.bin").write_bytes(b"fake-postings")

    now = datetime.now(timezone.utc)
    old_ts = (now - timedelta(days=20)).isoformat()
    fresh_ts = now.isoformat()

    store.upsert_collection_meta(
        {
            "name": "ws-aaaaaaaa",
            "description": "old",
            "status": "active",
            "is_seed": False,
            "total_documents": 1,
            "vocabulary_size": 2,
            "storage_bytes": 0,
            "created_at": old_ts,
            "last_accessed_at": old_ts,
        }
    )
    store.upsert_collection_meta(
        {
            "name": "ws-bbbbbbbb",
            "description": "fresh",
            "status": "active",
            "is_seed": False,
            "total_documents": 1,
            "vocabulary_size": 2,
            "storage_bytes": 0,
            "created_at": fresh_ts,
            "last_accessed_at": fresh_ts,
        }
    )

    uploaded_bytes = store.upload_snapshot("ws-aaaaaaaa", str(src))
    assert uploaded_bytes == len(b"fake-index") + len(b"fake-postings")

    dst = tmp_path / "dst_ws"
    assert store.download_snapshot("ws-aaaaaaaa", str(dst)) is True
    assert (dst / "index.pkl").read_bytes() == b"fake-index"
    assert (dst / "postings.bin").read_bytes() == b"fake-postings"

    expired = store.list_expired_workspaces(ttl_days=14)
    assert expired == ["ws-aaaaaaaa"]

    store.delete_snapshot("ws-aaaaaaaa")
    store.delete_collection_meta("ws-aaaaaaaa")
    assert store.get_collection_meta("ws-aaaaaaaa") is None
    assert store.download_snapshot("ws-aaaaaaaa", str(tmp_path / "dst2")) is False
    assert store.ping() is True


def test_supabase_snapshot_store_ping_and_upload_with_mock_client(tmp_path: Path):
    mock_client = MagicMock()
    mock_table = MagicMock()
    mock_client.table.return_value = mock_table
    mock_table.select.return_value.limit.return_value.execute.return_value = MagicMock(data=[])

    mock_bucket = MagicMock()
    mock_client.storage.from_.return_value = mock_bucket

    store = SupabaseSnapshotStore(client=mock_client, bucket="tnkv-snapshots")
    assert store.ping() is True

    src = tmp_path / "ws"
    src.mkdir()
    (src / "index.pkl").write_bytes(b"1234")
    (src / "postings.bin").write_bytes(b"56789")

    total_bytes = store.upload_snapshot("ws-12345678", str(src))
    assert total_bytes == 9
    assert mock_bucket.upload.call_count == 2

    mock_table.select.side_effect = RuntimeError("connection refused")
    assert store.ping() is False


def test_local_snapshot_store_seeds_and_touch_last_accessed(tmp_path: Path):
    store = LocalSnapshotStore(str(tmp_path / "remote_store"))
    old_ts = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()

    store.upsert_collection_meta(
        {
            "name": "vietnam_tourism",
            "description": "seed",
            "status": "readonly",
            "is_seed": True,
            "total_documents": 1386,
            "vocabulary_size": 100,
            "storage_bytes": 1024,
            "created_at": old_ts,
            "last_accessed_at": old_ts,
        }
    )
    store.upsert_collection_meta(
        {
            "name": "ws-cccccccc",
            "description": "user",
            "status": "active",
            "is_seed": False,
            "total_documents": 5,
            "vocabulary_size": 10,
            "storage_bytes": 256,
            "created_at": old_ts,
            "last_accessed_at": old_ts,
        }
    )

    seeds = store.list_seed_collections()
    assert [s["name"] for s in seeds] == ["vietnam_tourism"]
    assert store.list_expired_workspaces(ttl_days=14) == ["ws-cccccccc"]

    store.touch_last_accessed("ws-cccccccc")
    assert store.list_expired_workspaces(ttl_days=14) == []


def test_supabase_snapshot_store_crud_download_delete_and_errors(tmp_path: Path):
    mock_client = MagicMock()
    mock_table = MagicMock()
    mock_bucket = MagicMock()
    mock_client.table.return_value = mock_table
    mock_client.storage.from_.return_value = mock_bucket

    store = SupabaseSnapshotStore(client=mock_client, bucket="tnkv-snapshots")

    # get_collection_meta
    mock_table.select.return_value.eq.return_value.limit.return_value.execute.return_value = MagicMock(
        data=[{"name": "ws-11111111", "is_seed": False}]
    )
    assert store.get_collection_meta("ws-11111111") == {"name": "ws-11111111", "is_seed": False}

    # list_seed_collections
    mock_table.select.return_value.eq.return_value.execute.return_value = MagicMock(
        data=[{"name": "vietnam_tourism", "is_seed": True}]
    )
    assert len(store.list_seed_collections()) == 1

    # list_expired_workspaces
    mock_table.select.return_value.eq.return_value.lt.return_value.execute.return_value = MagicMock(
        data=[{"name": "ws-22222222"}, {"name": "ws-11111111"}]
    )
    assert store.list_expired_workspaces(ttl_days=14) == ["ws-11111111", "ws-22222222"]

    # upsert, delete meta, touch_last_accessed
    store.upsert_collection_meta({"name": "ws-11111111"})
    mock_table.upsert.assert_called_once()
    store.delete_collection_meta("ws-11111111")
    mock_table.delete.assert_called_once()
    store.touch_last_accessed("ws-11111111")
    mock_table.update.assert_called_once()

    # download_snapshot success
    mock_bucket.download.side_effect = [b"idx-bytes", b"postings-bytes"]
    dst = tmp_path / "dl"
    assert store.download_snapshot("ws-11111111", str(dst)) is True
    assert (dst / "index.pkl").read_bytes() == b"idx-bytes"
    assert (dst / "postings.bin").read_bytes() == b"postings-bytes"

    # download_snapshot missing index.pkl
    mock_bucket.download.side_effect = RuntimeError("404 not found")
    assert store.download_snapshot("ws-missing", str(tmp_path / "dl2")) is False

    # delete_snapshot ignores errors gracefully
    store.delete_snapshot("ws-11111111")
    mock_bucket.remove.assert_called_once_with(
        ["ws-11111111/index.pkl", "ws-11111111/postings.bin"]
    )

    # error wrapping
    mock_table.select.side_effect = RuntimeError("db down")
    with pytest.raises(StorageUnavailableError):
        store.get_collection_meta("ws-11111111")


def test_storage_errors_hierarchy_and_factory_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for exc_cls in (
        InvalidCollectionNameError,
        CollectionNotFoundError,
        ReadOnlyCollectionError,
        DocumentLimitExceededError,
        StorageUnavailableError,
    ):
        assert issubclass(exc_cls, TNKVStorageError)

    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    local_store = create_snapshot_store_from_env(str(tmp_path / "local"))
    assert isinstance(local_store, LocalSnapshotStore)

    monkeypatch.setenv("STORAGE_BACKEND", "supabase")
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_KEY", raising=False)
    with pytest.raises(StorageUnavailableError):
        create_snapshot_store_from_env(str(tmp_path / "local"))
