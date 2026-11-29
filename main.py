from contextlib import asynccontextmanager
import hmac
import os
from typing import Optional

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from core.runtime import get_runtime, init_runtime, reset_runtime
from core.storage.errors import StorageUnavailableError
from routers import collection_api, ingestion_api, search_api, smart_api


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_runtime()
    yield
    reset_runtime()


def _parse_allowed_origins() -> list[str]:
    raw = os.getenv("ALLOWED_ORIGINS", "*").strip()
    if not raw or raw == "*":
        return ["*"]
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


app = FastAPI(
    title="TNKV DB",
    description="Cơ sở dữ liệu Vector thưa đa collection với Disk-based Inverted Index, VByte, BM25 và Rocchio",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_parse_allowed_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(collection_api.router)
app.include_router(ingestion_api.router)
app.include_router(search_api.router)
app.include_router(smart_api.router)


@app.get("/")
def read_root():
    return {"message": "TNKV-DB API v2 đang hoạt động.", "docs": "/docs"}


@app.get("/health")
def health_check():
    return get_runtime().collection_manager.health_status()


@app.post("/maintenance/cleanup")
def cleanup_expired(x_maintenance_token: Optional[str] = Header(default=None)):
    expected = os.getenv("MAINTENANCE_TOKEN", "")
    if not expected or not x_maintenance_token or not hmac.compare_digest(x_maintenance_token, expected):
        raise HTTPException(status_code=403, detail="Token bảo trì không hợp lệ.")

    try:
        deleted = get_runtime().collection_manager.cleanup_expired_workspaces(ttl_days=14)
        return {"deleted_count": len(deleted), "deleted_workspaces": deleted}
    except StorageUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
