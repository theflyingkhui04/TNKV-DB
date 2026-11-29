from dataclasses import dataclass
import os
import threading
from typing import Optional

from core.search.vectorizer_cache import VectorizerCache
from core.storage.collection_manager import CollectionManager
from core.storage.snapshot_store import BaseSnapshotStore, create_snapshot_store_from_env


@dataclass
class AppRuntime:
    """Chứa các thành phần runtime dùng chung của TNKV-DB."""

    snapshot_store: BaseSnapshotStore
    vectorizer_cache: VectorizerCache
    collection_manager: CollectionManager


_runtime: Optional[AppRuntime] = None
_runtime_lock = threading.RLock()


def init_runtime(
    snapshot_store: Optional[BaseSnapshotStore] = None,
    storage_root: Optional[str] = None,
    seed_root: Optional[str] = None,
) -> AppRuntime:
    """Khởi tạo hoặc tái khởi tạo runtime toàn cục cho ứng dụng."""
    global _runtime
    with _runtime_lock:
        if _runtime is not None:
            _runtime.collection_manager.close_all()

        resolved_storage = storage_root or os.getenv("STORAGE_ROOT", "storage")
        resolved_seed = seed_root or os.getenv("SEED_STORAGE_ROOT", "seed_storage")
        store = snapshot_store or create_snapshot_store_from_env(
            local_dir=os.path.join(resolved_storage, "_local_store")
        )
        cache = VectorizerCache()
        manager = CollectionManager(
            snapshot_store=store,
            vectorizer_cache=cache,
            storage_root=resolved_storage,
            seed_root=resolved_seed,
        )
        manager.initialize_seeds()
        _runtime = AppRuntime(
            snapshot_store=store,
            vectorizer_cache=cache,
            collection_manager=manager,
        )
        return _runtime


def get_runtime() -> AppRuntime:
    """Lấy runtime hiện tại hoặc khởi tạo mặc định nếu chưa có."""
    with _runtime_lock:
        if _runtime is None:
            return init_runtime()
        return _runtime


def reset_runtime() -> None:
    """Đóng toàn bộ tài nguyên và đặt lại runtime về trạng thái rỗng."""
    global _runtime
    with _runtime_lock:
        if _runtime is not None:
            _runtime.collection_manager.close_all()
            _runtime = None
