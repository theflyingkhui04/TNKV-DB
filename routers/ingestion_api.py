import json
import time
from typing import List
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, TypeAdapter, ValidationError
from starlette.concurrency import run_in_threadpool

from core.contracts import UpsertRequest
from core.runtime import get_runtime
from core.storage.errors import (
    CollectionNotFoundError,
    DocumentLimitExceededError,
    InvalidCollectionNameError,
    ReadOnlyCollectionError,
    StorageUnavailableError,
)

router = APIRouter(prefix="/ingestion", tags=["ingestion"])

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
_UPSERT_LIST_ADAPTER = TypeAdapter(List[UpsertRequest])


class IngestionResponse(BaseModel):
    """Schema phản hồi cho các API nạp hoặc xóa dữ liệu workspace."""

    success_count: int
    execution_time_ms: float
    message: str


def _raise_http_for_storage_error(exc: Exception) -> None:
    if isinstance(exc, (InvalidCollectionNameError, DocumentLimitExceededError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, ReadOnlyCollectionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, CollectionNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, StorageUnavailableError):
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    raise exc


def _parse_and_ingest(name: str, raw_body: bytes) -> int:
    """Giải mã UTF-8, xác thực JSON/schema và nạp dữ liệu đồng bộ ngoài event loop."""
    try:
        parsed_json = json.loads(raw_body.decode("utf-8"))
        documents = _UPSERT_LIST_ADAPTER.validate_python(parsed_json)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail=f"Dữ liệu JSON không hợp lệ: {exc}") from exc

    runtime = get_runtime()
    try:
        return runtime.collection_manager.ingest_documents(name, documents)
    except (
        InvalidCollectionNameError,
        DocumentLimitExceededError,
        ReadOnlyCollectionError,
        CollectionNotFoundError,
        StorageUnavailableError,
    ) as exc:
        _raise_http_for_storage_error(exc)


@router.post("/collections/{name}/bulk", response_model=IngestionResponse)
async def bulk_ingest_collection(name: str, request: Request):
    start_time = time.time()

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="Dung lượng nạp vượt giới hạn 5 MB mỗi lần.")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Header Content-Length không hợp lệ.") from exc

    raw_body = await request.body()
    if len(raw_body) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Dung lượng nạp vượt giới hạn 5 MB mỗi lần.")

    success_count = await run_in_threadpool(_parse_and_ingest, name, raw_body)

    elapsed = (time.time() - start_time) * 1000
    return IngestionResponse(
        success_count=success_count,
        execution_time_ms=round(elapsed, 2),
        message=f"Đã nạp và đồng bộ {success_count} tài liệu vào '{name}'.",
    )


@router.delete("/collections/{name}/clear", response_model=IngestionResponse)
def clear_collection_data(name: str):
    start_time = time.time()
    runtime = get_runtime()
    try:
        runtime.collection_manager.clear_collection(name)
    except (
        InvalidCollectionNameError,
        ReadOnlyCollectionError,
        CollectionNotFoundError,
        StorageUnavailableError,
    ) as exc:
        _raise_http_for_storage_error(exc)

    elapsed = (time.time() - start_time) * 1000
    return IngestionResponse(
        success_count=0,
        execution_time_ms=round(elapsed, 2),
        message=f"Đã xóa sạch dữ liệu của workspace '{name}'.",
    )


@router.post("/bulk")
def legacy_bulk_disabled():
    raise HTTPException(
        status_code=403,
        detail="Collection mặc định ở chế độ chỉ đọc. Hãy tạo workspace qua POST /collections rồi dùng POST /ingestion/collections/{name}/bulk.",
    )


@router.delete("/clear")
def legacy_clear_disabled():
    raise HTTPException(
        status_code=403,
        detail="Collection mặc định ở chế độ chỉ đọc. Hãy dùng DELETE /ingestion/collections/{name}/clear trên workspace riêng.",
    )
