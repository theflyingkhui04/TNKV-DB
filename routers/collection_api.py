from typing import Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from core.contracts import Collection, CollectionInfoResponse, ListCollectionsResponse
from core.runtime import get_runtime
from core.storage.errors import (
    CollectionNotFoundError,
    InvalidCollectionNameError,
    ReadOnlyCollectionError,
    StorageUnavailableError,
)

router = APIRouter(prefix="/collections", tags=["collections"])


class CreateWorkspacePayload(BaseModel):
    """Payload tùy chọn khi tạo workspace mới."""

    description: str = ""


def _to_info(col: Collection) -> CollectionInfoResponse:
    return CollectionInfoResponse(
        name=col.name,
        description=col.description,
        status=col.status.value,
        is_seed=bool(col.metadata.get("is_seed", False)),
        default_ranker=col.config.default_ranker,
        language=col.config.language,
        total_documents=col.stats.total_documents,
        total_terms=col.stats.total_terms,
        avg_document_length=col.stats.avg_document_length,
        index_size_bytes=col.stats.index_size_bytes,
        max_documents=col.config.max_documents,
        last_updated=col.stats.last_updated.isoformat() if col.stats.last_updated else None,
        created_at=col.created_at.isoformat(),
    )


@router.get("", response_model=ListCollectionsResponse)
def list_public_collections():
    runtime = get_runtime()
    cols = [_to_info(c) for c in runtime.collection_manager.list_collections()]
    return ListCollectionsResponse(total=len(cols), collections=cols)


@router.post("", response_model=CollectionInfoResponse, status_code=201)
def create_workspace(payload: Optional[CreateWorkspacePayload] = None):
    runtime = get_runtime()
    try:
        desc = payload.description if payload else ""
        col = runtime.collection_manager.create_workspace(description=desc)
        return _to_info(col)
    except StorageUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/{name}", response_model=CollectionInfoResponse)
def get_collection_info(name: str):
    runtime = get_runtime()
    try:
        col = runtime.collection_manager.get_collection(name)
    except InvalidCollectionNameError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except StorageUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    if col is None:
        raise HTTPException(
            status_code=404,
            detail=f"Workspace '{name}' không tồn tại hoặc đã hết hạn sau 14 ngày.",
        )
    return _to_info(col)


@router.delete("/{name}")
def delete_workspace(name: str):
    runtime = get_runtime()
    try:
        runtime.collection_manager.delete_collection(name)
        return {"deleted": True, "name": name}
    except InvalidCollectionNameError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ReadOnlyCollectionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except CollectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StorageUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
