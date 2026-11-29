import time
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Query

from core.contracts import SearchResponse, SearchResultItem
from core.runtime import get_runtime
from core.search.ranker import search as ranker_search
from core.search.utils import extract_snippet, tokenize
from core.storage.errors import (
    CollectionNotFoundError,
    InvalidCollectionNameError,
    StorageUnavailableError,
)

router = APIRouter(prefix="/search", tags=["search"])

VALID_ALGORITHMS = {"manual", "sklearn", "bm25", "bm25+"}
DEFAULT_COLLECTION = "vietnam_tourism"


def _resolve_index(name: str):
    runtime = get_runtime()
    try:
        return runtime, runtime.collection_manager.get_index(name)
    except InvalidCollectionNameError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CollectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StorageUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/collections/{name}", response_model=SearchResponse)
def search_documents(
    name: str,
    q: str = Query(..., description="Câu truy vấn tìm kiếm"),
    top_k: int = Query(10, ge=1, le=100, description="Số kết quả trả về"),
    algorithm: str = Query("manual", description=f"Thuật toán xếp hạng: {', '.join(sorted(VALID_ALGORITHMS))}"),
):
    """Tìm kiếm tài liệu theo TF-IDF/BM25 + Cosine Similarity, trả về Top-K."""
    if algorithm not in VALID_ALGORITHMS:
        raise HTTPException(400, f"Invalid algorithm '{algorithm}'. Use one of: {VALID_ALGORITHMS}")

    start = time.time()
    runtime, index = _resolve_index(name)

    if index.get_total_documents() == 0:
        return SearchResponse(
            query=q,
            algorithm=algorithm,
            total_found=0,
            results=[],
            execution_time_ms=round((time.time() - start) * 1000, 2),
        )

    vectorizer = runtime.vectorizer_cache.get_or_build(name, algorithm, index)
    query_tokens = tokenize(q)
    results = ranker_search(vectorizer, query_tokens, top_k=top_k)

    items = []
    for doc_id, score in results:
        doc = index.documents.get(doc_id)
        content = doc.content if doc else None
        snippet = extract_snippet(content, query_tokens) if content else None
        items.append(SearchResultItem(doc_id=doc_id, score=round(score, 4), content=content, snippet=snippet))

    elapsed = (time.time() - start) * 1000
    return SearchResponse(
        query=q,
        algorithm=vectorizer.algorithm_name,
        total_found=len(results),
        results=items,
        execution_time_ms=round(elapsed, 2),
    )


@router.get("/collections/{name}/documents/{doc_id}")
def get_document(name: str, doc_id: str) -> Dict[str, Any]:
    """Lấy nội dung gốc của tài liệu theo doc_id."""
    _, index = _resolve_index(name)
    doc = index.documents.get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found")
    return {"doc_id": doc.doc_id, "content": doc.content, "metadata": doc.metadata}


@router.get("/collections/{name}/debug/stats")
def get_collection_stats(name: str) -> Dict[str, Any]:
    """Lấy thống kê tổng quan của collection (dùng cho UI Khám phá)."""
    _, index = _resolve_index(name)
    vocab = sorted(index.get_vocabulary())
    return {
        "collection_name": name,
        "total_documents": index.get_total_documents(),
        "vocabulary_size": len(vocab),
        "vocabulary_sample": vocab[:50],
    }


@router.get("/collections/{name}/debug/postings/{term}")
def get_collection_term_postings(name: str, term: str) -> Dict[str, Any]:
    """Xem chi tiết Postings List và Dictionary Entry của một từ khóa trong collection."""
    _, index = _resolve_index(name)
    normalized = term.lower()
    postings_list = index.get_postings(normalized)
    if postings_list is None or not postings_list.postings:
        raise HTTPException(status_code=404, detail=f"Term '{normalized}' not found in index")

    entry = index.dictionary.get(normalized)
    disk_info = {"offset": entry.offset, "length_bytes": entry.length} if entry else None
    return {
        "collection_name": name,
        "term": normalized,
        "document_frequency": postings_list.document_frequency,
        "disk_storage": disk_info,
        "postings": [
            {"doc_id": p.doc_id, "frequency": p.frequency, "positions": p.positions}
            for p in postings_list.postings
        ],
    }


@router.get("/debug/stats")
def get_legacy_db_stats() -> Dict[str, Any]:
    """Lấy thống kê tổng quan mặc định trên collection vietnam_tourism."""
    return get_collection_stats(DEFAULT_COLLECTION)


@router.get("/debug/postings/{term}")
def get_legacy_term_postings(term: str) -> Dict[str, Any]:
    """Xem chi tiết Postings List mặc định trên collection vietnam_tourism."""
    return get_collection_term_postings(DEFAULT_COLLECTION, term)
