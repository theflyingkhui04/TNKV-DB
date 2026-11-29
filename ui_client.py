import os
from typing import Any, Dict, List, Mapping, Optional
import requests

REQUEST_TIMEOUT = 60
MAX_UPLOAD_BYTES = 5 * 1024 * 1024


class TNKVClientError(Exception):
    """Lỗi thân thiện hiển thị trực tiếp lên Streamlit UI."""


def resolve_api_url(secrets: Optional[Mapping[str, Any]] = None) -> str:
    """Ưu tiên lấy API_URL từ Streamlit secrets, sau đó env var, mặc định localhost."""
    if secrets and secrets.get("API_URL"):
        return str(secrets["API_URL"]).rstrip("/")
    env_url = os.getenv("API_URL")
    if env_url:
        return env_url.rstrip("/")
    return "http://localhost:8000"


def validate_upload_bytes(raw_bytes: bytes) -> None:
    """Từ chối tệp tải lên vượt quá giới hạn 5 MB."""
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        mb = len(raw_bytes) / (1024 * 1024)
        raise TNKVClientError(f"Tệp tải lên nặng {mb:.2f} MB, vượt giới hạn 5 MB mỗi lần nạp.")


class TNKVClient:
    """HTTP client gọi API backend TNKV-DB và chuẩn hóa lỗi cold start / HTTP."""

    def __init__(self, base_url: str, timeout: int = REQUEST_TIMEOUT) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _call(self, method: str, path: str, **kwargs) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        try:
            res = requests.request(method, url, timeout=self.timeout, **kwargs)
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            raise TNKVClientError(
                "Server backend trên Hugging Face Spaces đang khởi động lại (thường mất 15–40 giây sau khi ngủ). "
                "Vui lòng bấm thử lại."
            ) from exc

        if res.status_code >= 400:
            try:
                detail = res.json().get("detail", res.text)
            except Exception:
                detail = res.text
            raise TNKVClientError(f"Lỗi {res.status_code}: {detail}")
        return res.json()

    def list_collections(self) -> List[Dict[str, Any]]:
        return self._call("GET", "/collections").get("collections", [])

    def create_workspace(self, description: str = "") -> Dict[str, Any]:
        return self._call("POST", "/collections", json={"description": description})

    def get_collection(self, name: str) -> Dict[str, Any]:
        return self._call("GET", f"/collections/{name}")

    def smart_search(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._call("POST", "/smart/search", json=payload)

    def bulk_ingest(self, collection_name: str, docs: List[Dict[str, Any]]) -> Dict[str, Any]:
        return self._call("POST", f"/ingestion/collections/{collection_name}/bulk", json=docs)

    def clear_collection(self, collection_name: str) -> Dict[str, Any]:
        return self._call("DELETE", f"/ingestion/collections/{collection_name}/clear")

    def get_debug_stats(self, collection_name: str) -> Dict[str, Any]:
        return self._call("GET", f"/search/collections/{collection_name}/debug/stats")

    def get_term_postings(self, collection_name: str, term: str) -> Dict[str, Any]:
        return self._call("GET", f"/search/collections/{collection_name}/debug/postings/{term}")
