from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import threading
from typing import Any, Dict, List, Optional

from core.storage.errors import StorageUnavailableError

SNAPSHOT_FILES = ("postings.bin", "index.pkl")


def _copy_file_atomic(src: str, dst: str) -> None:
    """Sao chép tệp nguyên tử qua tệp tạm rồi thay thế bằng os.replace."""
    tmp_dst = dst + ".tmp"
    shutil.copy2(src, tmp_dst)
    os.replace(tmp_dst, dst)


def _is_not_found_error(exc: Exception) -> bool:
    """Kiểm tra lỗi tải từ Supabase Storage có phải lỗi không tìm thấy (404) hay không."""
    if getattr(exc, "status_code", None) == 404:
        return True
    msg = str(exc).lower()
    return "404" in msg or "not found" in msg


class BaseSnapshotStore(ABC):
    """Giao diện trừu tượng cho việc lưu trữ metadata và snapshot nhị phân."""

    @abstractmethod
    def get_collection_meta(self, name: str) -> Optional[Dict[str, Any]]:
        pass

    @abstractmethod
    def upsert_collection_meta(self, meta: Dict[str, Any]) -> None:
        pass

    @abstractmethod
    def delete_collection_meta(self, name: str) -> None:
        pass

    @abstractmethod
    def list_seed_collections(self) -> List[Dict[str, Any]]:
        pass

    @abstractmethod
    def touch_last_accessed(self, name: str) -> None:
        pass

    @abstractmethod
    def list_expired_workspaces(self, ttl_days: int = 14) -> List[str]:
        pass

    @abstractmethod
    def upload_snapshot(self, name: str, local_dir: str) -> int:
        pass

    @abstractmethod
    def download_snapshot(self, name: str, local_dir: str) -> bool:
        pass

    @abstractmethod
    def delete_snapshot(self, name: str) -> None:
        pass

    @abstractmethod
    def ping(self, timeout_sec: float = 5.0) -> bool:
        pass


class LocalSnapshotStore(BaseSnapshotStore):
    """Cài đặt lưu trữ cục bộ dùng cho phát triển và kiểm thử offline."""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.meta_path = os.path.join(base_dir, "collections_meta.json")
        self.snapshots_dir = os.path.join(base_dir, "snapshots")
        self._lock = threading.RLock()
        os.makedirs(self.snapshots_dir, exist_ok=True)

    def _read_all_meta(self) -> Dict[str, Dict[str, Any]]:
        if not os.path.exists(self.meta_path):
            return {}
        with open(self.meta_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _write_all_meta(self, data: Dict[str, Dict[str, Any]]) -> None:
        os.makedirs(self.base_dir, exist_ok=True)
        tmp_path = self.meta_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.meta_path)

    def get_collection_meta(self, name: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._read_all_meta().get(name)

    def upsert_collection_meta(self, meta: Dict[str, Any]) -> None:
        with self._lock:
            all_meta = self._read_all_meta()
            all_meta[meta["name"]] = dict(meta)
            self._write_all_meta(all_meta)

    def delete_collection_meta(self, name: str) -> None:
        with self._lock:
            all_meta = self._read_all_meta()
            if name in all_meta:
                del all_meta[name]
                self._write_all_meta(all_meta)

    def list_seed_collections(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [m for m in self._read_all_meta().values() if m.get("is_seed")]

    def touch_last_accessed(self, name: str) -> None:
        with self._lock:
            all_meta = self._read_all_meta()
            if name in all_meta:
                all_meta[name]["last_accessed_at"] = datetime.now(timezone.utc).isoformat()
                self._write_all_meta(all_meta)

    def list_expired_workspaces(self, ttl_days: int = 14) -> List[str]:
        cutoff = datetime.now(timezone.utc) - timedelta(days=ttl_days)
        expired: List[str] = []
        with self._lock:
            for name, meta in self._read_all_meta().items():
                if meta.get("is_seed"):
                    continue
                raw_ts = meta.get("last_accessed_at") or meta.get("created_at")
                if not raw_ts:
                    continue
                parsed = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                if parsed < cutoff:
                    expired.append(name)
        return sorted(expired)

    def upload_snapshot(self, name: str, local_dir: str) -> int:
        if not os.path.exists(os.path.join(local_dir, "index.pkl")):
            raise FileNotFoundError(f"Missing index.pkl in {local_dir}")
        with self._lock:
            target_dir = os.path.join(self.snapshots_dir, name)
            os.makedirs(target_dir, exist_ok=True)
            total_bytes = 0
            for filename in SNAPSHOT_FILES:
                src = os.path.join(local_dir, filename)
                if os.path.exists(src):
                    dst = os.path.join(target_dir, filename)
                    _copy_file_atomic(src, dst)
                    total_bytes += os.path.getsize(dst)
            return total_bytes

    def download_snapshot(self, name: str, local_dir: str) -> bool:
        with self._lock:
            src_dir = os.path.join(self.snapshots_dir, name)
            index_src = os.path.join(src_dir, "index.pkl")
            if not os.path.exists(index_src):
                return False
            os.makedirs(local_dir, exist_ok=True)
            for filename in SNAPSHOT_FILES:
                src = os.path.join(src_dir, filename)
                if os.path.exists(src):
                    _copy_file_atomic(src, os.path.join(local_dir, filename))
            return True

    def delete_snapshot(self, name: str) -> None:
        with self._lock:
            target_dir = os.path.join(self.snapshots_dir, name)
            if os.path.exists(target_dir):
                shutil.rmtree(target_dir, ignore_errors=True)

    def ping(self, timeout_sec: float = 5.0) -> bool:
        return True


class SupabaseSnapshotStore(BaseSnapshotStore):
    """Lưu metadata vào Supabase Postgres và snapshot nhị phân vào Supabase Storage."""

    def __init__(
        self,
        url: Optional[str] = None,
        service_key: Optional[str] = None,
        bucket: str = "tnkv-snapshots",
        client: Any = None,
    ) -> None:
        self.bucket = bucket
        if client is not None:
            self._client = client
        else:
            if not url or not service_key:
                raise StorageUnavailableError("Thiếu SUPABASE_URL hoặc SUPABASE_SERVICE_KEY.")
            from supabase import create_client

            self._client = create_client(url, service_key)

    def get_collection_meta(self, name: str) -> Optional[Dict[str, Any]]:
        try:
            res = self._client.table("collections").select("*").eq("name", name).limit(1).execute()
            rows = res.data or []
            return rows[0] if rows else None
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi đọc metadata từ Supabase: {exc}") from exc

    def upsert_collection_meta(self, meta: Dict[str, Any]) -> None:
        try:
            self._client.table("collections").upsert(meta, on_conflict="name").execute()
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi ghi metadata lên Supabase: {exc}") from exc

    def delete_collection_meta(self, name: str) -> None:
        try:
            self._client.table("collections").delete().eq("name", name).execute()
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi xóa metadata trên Supabase: {exc}") from exc

    def list_seed_collections(self) -> List[Dict[str, Any]]:
        try:
            res = self._client.table("collections").select("*").eq("is_seed", True).execute()
            return res.data or []
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi đọc danh sách seed trên Supabase: {exc}") from exc

    def touch_last_accessed(self, name: str) -> None:
        try:
            now_iso = datetime.now(timezone.utc).isoformat()
            self._client.table("collections").update({"last_accessed_at": now_iso}).eq("name", name).execute()
        except Exception:
            # Không chặn luồng tìm kiếm nếu chỉ lỗi cập nhật dấu thời gian
            return

    def list_expired_workspaces(self, ttl_days: int = 14) -> List[str]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=ttl_days)).isoformat()
        try:
            res = (
                self._client.table("collections")
                .select("name")
                .eq("is_seed", False)
                .lt("last_accessed_at", cutoff)
                .execute()
            )
            return sorted(row["name"] for row in (res.data or []))
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi truy vấn workspace quá hạn: {exc}") from exc

    def upload_snapshot(self, name: str, local_dir: str) -> int:
        if not os.path.exists(os.path.join(local_dir, "index.pkl")):
            raise FileNotFoundError(f"Missing index.pkl in {local_dir}")
        bucket_api = self._client.storage.from_(self.bucket)
        total_bytes = 0
        try:
            for filename in SNAPSHOT_FILES:
                local_path = os.path.join(local_dir, filename)
                if not os.path.exists(local_path):
                    continue
                with open(local_path, "rb") as f:
                    payload = f.read()
                total_bytes += len(payload)
                remote_path = f"{name}/{filename}"
                bucket_api.upload(
                    path=remote_path,
                    file=payload,
                    file_options={"upsert": "true", "content-type": "application/octet-stream"},
                )
            return total_bytes
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi upload snapshot lên Supabase Storage: {exc}") from exc

    def download_snapshot(self, name: str, local_dir: str) -> bool:
        bucket_api = self._client.storage.from_(self.bucket)

        try:
            index_payload = bucket_api.download(f"{name}/index.pkl")
        except Exception as exc:
            if _is_not_found_error(exc):
                return False
            raise StorageUnavailableError(f"Lỗi tải index.pkl từ Supabase Storage: {exc}") from exc

        if index_payload is None or len(index_payload) == 0:
            return False

        try:
            postings_payload = bucket_api.download(f"{name}/postings.bin")
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi tải postings.bin từ Supabase Storage: {exc}") from exc

        if postings_payload is None:
            raise StorageUnavailableError("Thiếu dữ liệu postings.bin từ Supabase Storage.")

        os.makedirs(local_dir, exist_ok=True)
        postings_path = os.path.join(local_dir, "postings.bin")
        index_path = os.path.join(local_dir, "index.pkl")
        postings_tmp = postings_path + ".tmp"
        index_tmp = index_path + ".tmp"
        try:
            with open(postings_tmp, "wb") as f:
                f.write(postings_payload)
            with open(index_tmp, "wb") as f:
                f.write(index_payload)
            os.replace(postings_tmp, postings_path)
            os.replace(index_tmp, index_path)
        except Exception:
            for tmp_file in (postings_tmp, index_tmp):
                if os.path.exists(tmp_file):
                    try:
                        os.unlink(tmp_file)
                    except OSError:
                        pass
            raise
        return True

    def delete_snapshot(self, name: str) -> None:
        bucket_api = self._client.storage.from_(self.bucket)
        paths = [f"{name}/{filename}" for filename in SNAPSHOT_FILES]
        try:
            bucket_api.remove(paths)
        except Exception:
            return

    def ping(self, timeout_sec: float = 5.0) -> bool:
        try:
            self._client.table("collections").select("name").limit(1).execute()
            return True
        except Exception:
            return False


def create_snapshot_store_from_env(local_dir: str = "storage/_local_store") -> BaseSnapshotStore:
    """Khởi tạo SnapshotStore phù hợp dựa trên biến môi trường STORAGE_BACKEND."""
    backend = os.getenv("STORAGE_BACKEND", "local").strip().lower()
    if backend == "supabase":
        return SupabaseSnapshotStore(
            url=os.getenv("SUPABASE_URL"),
            service_key=os.getenv("SUPABASE_SERVICE_KEY"),
            bucket=os.getenv("SUPABASE_BUCKET", "tnkv-snapshots"),
        )
    return LocalSnapshotStore(local_dir)
