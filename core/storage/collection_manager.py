from collections import OrderedDict
from datetime import datetime, timezone
import os
import re
import secrets
import shutil
import threading
from typing import Any, Dict, List, Optional

from core.contracts import (
    BaseCollectionManager,
    Collection,
    CollectionConfig,
    CollectionStats,
    CollectionStatus,
    CreateCollectionRequest,
    UpsertRequest,
)
from core.ingestion.indexer import InMemoryInvertedIndex
from core.ingestion.pipeline import process_and_ingest
from core.search.vectorizer_cache import VectorizerCache
from core.storage.errors import (
    CollectionNotFoundError,
    DocumentLimitExceededError,
    InvalidCollectionNameError,
    ReadOnlyCollectionError,
    StorageUnavailableError,
)
from core.storage.snapshot_store import BaseSnapshotStore

SEED_COLLECTIONS: Dict[str, str] = {
    "vietnam_tourism": "Bộ dữ liệu mẫu 1.386 đoạn văn du lịch Việt Nam (chỉ đọc)",
    "shopee_reviews": "Bộ dữ liệu mẫu 9.599 đánh giá Shopee tiếng Việt (chỉ đọc)",
}

VALID_COLLECTION_RE = re.compile(r"^(vietnam_tourism|shopee_reviews|ws-[0-9a-f]{8})$")


class CollectionManager(BaseCollectionManager):
    """Quản lý 2 collection seed chỉ đọc và LRU cache cho các workspace người dùng."""

    def __init__(
        self,
        snapshot_store: BaseSnapshotStore,
        vectorizer_cache: VectorizerCache,
        storage_root: str = "storage",
        seed_root: str = "seed_storage",
        max_active_workspaces: int = 10,
        max_user_documents: int = 5000,
    ) -> None:
        self.snapshot_store = snapshot_store
        self.vectorizer_cache = vectorizer_cache
        self.storage_root = storage_root
        self.seed_root = seed_root
        self.max_active_workspaces = max_active_workspaces
        self.max_user_documents = max_user_documents

        self._lock = threading.RLock()
        self._seed_indices: Dict[str, InMemoryInvertedIndex] = {}
        self._seed_meta: Dict[str, Collection] = {}
        self._user_indices: OrderedDict[str, InMemoryInvertedIndex] = OrderedDict()

        os.makedirs(self.storage_root, exist_ok=True)

    @staticmethod
    def validate_name(name: str) -> None:
        if not VALID_COLLECTION_RE.match(name):
            raise InvalidCollectionNameError(
                f"Tên collection '{name}' không hợp lệ. Chỉ chấp nhận bộ mẫu hoặc mã ws-<8 hex>."
            )

    def _workspace_dir(self, name: str) -> str:
        return os.path.join(self.storage_root, name)

    @staticmethod
    def _dir_size_bytes(directory: str) -> int:
        total = 0
        for filename in ("index.pkl", "postings.bin"):
            path = os.path.join(directory, filename)
            if os.path.exists(path):
                total += os.path.getsize(path)
        return total

    def initialize_seeds(self) -> None:
        with self._lock:
            for existing_idx in self._seed_indices.values():
                existing_idx.close()
            self._seed_indices.clear()
            self._seed_meta.clear()

            now = datetime.now(timezone.utc)
            for name, desc in SEED_COLLECTIONS.items():
                seed_dir = os.path.join(self.seed_root, name)
                idx = InMemoryInvertedIndex()
                try:
                    if os.path.exists(os.path.join(seed_dir, "index.pkl")):
                        idx.load_from_disk(seed_dir)
                except Exception:
                    idx.close()
                    raise
                self._seed_indices[name] = idx

                size_bytes = self._dir_size_bytes(seed_dir)
                col = Collection(
                    name=name,
                    description=desc,
                    config=CollectionConfig(max_documents=None),
                    stats=CollectionStats(
                        total_documents=idx.get_total_documents(),
                        total_terms=len(idx.get_vocabulary()),
                        index_size_bytes=size_bytes,
                        last_updated=now,
                    ),
                    status=CollectionStatus.READONLY,
                    created_at=now,
                    metadata={"is_seed": True},
                )
                self._seed_meta[name] = col

                # Đồng bộ metadata seed sang Supabase nếu sẵn sàng (fail-safe nếu lỗi)
                try:
                    self.snapshot_store.upsert_collection_meta(
                        {
                            "name": name,
                            "description": desc,
                            "status": CollectionStatus.READONLY.value,
                            "is_seed": True,
                            "total_documents": col.stats.total_documents,
                            "vocabulary_size": col.stats.total_terms,
                            "storage_bytes": size_bytes,
                            "created_at": now.isoformat(),
                            "last_accessed_at": now.isoformat(),
                        }
                    )
                except StorageUnavailableError:
                    pass

    def _evict_if_needed(self) -> None:
        while len(self._user_indices) > self.max_active_workspaces:
            evicted_name, evicted_idx = self._user_indices.popitem(last=False)
            evicted_idx.close()
            self.vectorizer_cache.invalidate_collection(evicted_name)

    def create_workspace(self, description: str = "") -> Collection:
        with self._lock:
            name = ""
            for _ in range(10):
                candidate = f"ws-{secrets.token_hex(4)}"
                if candidate not in self._user_indices and self.snapshot_store.get_collection_meta(candidate) is None:
                    name = candidate
                    break
            if not name:
                raise StorageUnavailableError("Không thể sinh mã workspace duy nhất.")

            now = datetime.now(timezone.utc)
            meta = {
                "name": name,
                "description": description or "Workspace riêng của người dùng",
                "status": CollectionStatus.ACTIVE.value,
                "is_seed": False,
                "total_documents": 0,
                "vocabulary_size": 0,
                "storage_bytes": 0,
                "created_at": now.isoformat(),
                "last_accessed_at": now.isoformat(),
            }
            self.snapshot_store.upsert_collection_meta(meta)

            idx = InMemoryInvertedIndex()
            self._user_indices[name] = idx
            self._user_indices.move_to_end(name)
            self._evict_if_needed()

            return self._meta_to_collection(meta)

    def create_collection(self, request: CreateCollectionRequest) -> Collection:
        return self.create_workspace(description=request.description)

    def _meta_to_collection(self, meta: Dict[str, Any]) -> Collection:
        created_raw = meta.get("created_at") or datetime.now(timezone.utc).isoformat()
        updated_raw = meta.get("last_accessed_at") or created_raw
        is_seed = bool(meta.get("is_seed", False))
        return Collection(
            name=meta["name"],
            description=meta.get("description", ""),
            config=CollectionConfig(max_documents=None if is_seed else self.max_user_documents),
            stats=CollectionStats(
                total_documents=int(meta.get("total_documents", 0)),
                total_terms=int(meta.get("vocabulary_size", 0)),
                index_size_bytes=int(meta.get("storage_bytes", 0)),
                last_updated=datetime.fromisoformat(updated_raw.replace("Z", "+00:00")),
            ),
            status=CollectionStatus(meta.get("status", "active")),
            created_at=datetime.fromisoformat(created_raw.replace("Z", "+00:00")),
            metadata={"is_seed": is_seed},
        )

    def get_collection(self, name: str) -> Optional[Collection]:
        self.validate_name(name)
        with self._lock:
            if name in self._seed_meta:
                return self._seed_meta[name]
            meta = self.snapshot_store.get_collection_meta(name)
            if meta is None:
                return None
            return self._meta_to_collection(meta)

    def list_collections(self) -> List[Collection]:
        with self._lock:
            return [self._seed_meta[k] for k in sorted(self._seed_meta.keys())]

    def collection_exists(self, name: str) -> bool:
        try:
            return self.get_collection(name) is not None
        except InvalidCollectionNameError:
            return False

    def update_stats(self, name: str, stats: CollectionStats) -> None:
        with self._lock:
            meta = self.snapshot_store.get_collection_meta(name)
            if meta is None:
                return
            meta["total_documents"] = stats.total_documents
            meta["vocabulary_size"] = stats.total_terms
            meta["storage_bytes"] = stats.index_size_bytes
            meta["last_accessed_at"] = datetime.now(timezone.utc).isoformat()
            self.snapshot_store.upsert_collection_meta(meta)

    def get_index(self, name: str) -> InMemoryInvertedIndex:
        self.validate_name(name)
        with self._lock:
            if name in self._seed_indices:
                return self._seed_indices[name]

            if name in self._user_indices:
                self._user_indices.move_to_end(name)
                self.snapshot_store.touch_last_accessed(name)
                return self._user_indices[name]

            meta = self.snapshot_store.get_collection_meta(name)
            if meta is None:
                raise CollectionNotFoundError(
                    f"Workspace '{name}' không tồn tại hoặc đã hết hạn sau 14 ngày."
                )

            idx = InMemoryInvertedIndex()
            local_dir = self._workspace_dir(name)
            try:
                if self.snapshot_store.download_snapshot(name, local_dir):
                    idx.load_from_disk(local_dir)
            except Exception:
                idx.close()
                raise

            self._user_indices[name] = idx
            self._user_indices.move_to_end(name)
            self._evict_if_needed()
            self.snapshot_store.touch_last_accessed(name)
            return idx

    def ingest_documents(self, name: str, requests: List[UpsertRequest]) -> int:
        self.validate_name(name)
        if name in SEED_COLLECTIONS:
            raise ReadOnlyCollectionError(f"Collection '{name}' ở chế độ chỉ đọc.")

        with self._lock:
            idx = self.get_index(name)
            if not requests:
                return 0

            existing_ids = set(idx.documents.keys())
            incoming_ids = {r.doc_id for r in requests}
            projected_total = len(existing_ids | incoming_ids)
            if projected_total > self.max_user_documents:
                raise DocumentLimitExceededError(
                    f"Vượt giới hạn {self.max_user_documents} tài liệu mỗi workspace "
                    f"(hiện có {len(existing_ids)}, sau khi nạp sẽ là {projected_total})."
                )

            local_dir = self._workspace_dir(name)
            try:
                count = process_and_ingest(requests, index=idx, storage_dir=local_dir)
                storage_bytes = self.snapshot_store.upload_snapshot(name, local_dir)
                self.update_stats(
                    name,
                    CollectionStats(
                        total_documents=idx.get_total_documents(),
                        total_terms=len(idx.get_vocabulary()),
                        index_size_bytes=storage_bytes,
                    ),
                )
                return count
            except Exception:
                evicted = self._user_indices.pop(name, None)
                if evicted is not None:
                    evicted.close()
                self.vectorizer_cache.invalidate_collection(name)
                raise

    def clear_collection(self, name: str) -> None:
        self.validate_name(name)
        if name in SEED_COLLECTIONS:
            raise ReadOnlyCollectionError(f"Collection '{name}' ở chế độ chỉ đọc.")

        with self._lock:
            idx = self.get_index(name)
            idx.clear()
            self.vectorizer_cache.invalidate_collection(name)

            local_dir = self._workspace_dir(name)
            if os.path.exists(local_dir):
                shutil.rmtree(local_dir, ignore_errors=True)

            self.snapshot_store.delete_snapshot(name)
            self.update_stats(
                name,
                CollectionStats(total_documents=0, total_terms=0, index_size_bytes=0),
            )

    def delete_collection(self, name: str) -> bool:
        self.validate_name(name)
        if name in SEED_COLLECTIONS:
            raise ReadOnlyCollectionError(f"Collection '{name}' ở chế độ chỉ đọc.")

        with self._lock:
            if name not in self._user_indices and self.snapshot_store.get_collection_meta(name) is None:
                raise CollectionNotFoundError(f"Workspace '{name}' không tồn tại.")

            idx = self._user_indices.pop(name, None)
            if idx is not None:
                idx.close()
            self.vectorizer_cache.invalidate_collection(name)

            local_dir = self._workspace_dir(name)
            if os.path.exists(local_dir):
                shutil.rmtree(local_dir, ignore_errors=True)

            self.snapshot_store.delete_snapshot(name)
            self.snapshot_store.delete_collection_meta(name)
            return True

    def cleanup_expired_workspaces(self, ttl_days: int = 14) -> List[str]:
        expired = self.snapshot_store.list_expired_workspaces(ttl_days=ttl_days)
        deleted: List[str] = []
        for name in expired:
            try:
                self.delete_collection(name)
                deleted.append(name)
            except CollectionNotFoundError:
                continue
        return deleted

    def health_status(self) -> Dict[str, Any]:
        supabase_ok = self.snapshot_store.ping()
        with self._lock:
            return {
                "status": "ok" if supabase_ok else "degraded",
                "supabase_connected": supabase_ok,
                "seed_collections": sorted(self._seed_indices.keys()),
                "active_user_workspaces": len(self._user_indices),
            }

    def close_all(self) -> None:
        with self._lock:
            for idx in self._seed_indices.values():
                idx.close()
            for idx in self._user_indices.values():
                idx.close()
            self._user_indices.clear()
            self.vectorizer_cache.clear_all()
