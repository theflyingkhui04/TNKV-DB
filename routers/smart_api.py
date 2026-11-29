import time
from fastapi import APIRouter, HTTPException

from core.contracts import SearchResponse, SearchResultItem, SmartSearchRequest
from core.runtime import get_runtime
from core.search.ranker import cosine_similarity, top_k_minheap
from core.search.utils import extract_snippet, tokenize
from core.smart.rocchio import expand_query
from core.smart.spell_checker import correct_query
from core.storage.errors import (
    CollectionNotFoundError,
    InvalidCollectionNameError,
    StorageUnavailableError,
)

router = APIRouter(prefix="/smart", tags=["smart"])

VALID_RANKERS = {"tfidf", "manual", "sklearn", "bm25", "bm25+"}


@router.post("/search", response_model=SearchResponse)
def smart_search(req: SmartSearchRequest):
    start_time = time.time()

    if req.ranker not in VALID_RANKERS:
        raise HTTPException(status_code=400, detail=f"Thuật toán không hợp lệ: '{req.ranker}'.")

    runtime = get_runtime()
    try:
        index = runtime.collection_manager.get_index(req.collection_name)
    except InvalidCollectionNameError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CollectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StorageUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    ranker_algo = req.ranker if req.ranker != "tfidf" else "manual"

    if index.get_total_documents() == 0:
        return SearchResponse(
            query=req.query,
            algorithm=ranker_algo,
            total_found=0,
            results=[],
            execution_time_ms=round((time.time() - start_time) * 1000, 2),
            corrected_query=None,
        )

    vectorizer = runtime.vectorizer_cache.get_or_build(req.collection_name, ranker_algo, index)
    query_tokens = tokenize(req.query)
    corrected_query_str = None

    if req.use_spell_check:
        vocab = set(vectorizer.vocabulary.keys())
        corrected_tokens, was_corrected = correct_query(query_tokens, vocab, index.trigram_index)
        if was_corrected:
            query_tokens = corrected_tokens
            corrected_query_str = " ".join(corrected_tokens)

    if req.use_rocchio and req.positive_feedback_ids:
        q_vector = expand_query(query_tokens, req.positive_feedback_ids, vectorizer)
    else:
        q_vector = vectorizer.vectorize_query(query_tokens)

    scores = cosine_similarity(vectorizer.tfidf_matrix, q_vector)
    results = top_k_minheap(scores, vectorizer.doc_ids, k=req.top_k)

    items = []
    for doc_id, score in results:
        doc = index.documents.get(doc_id)
        content = doc.content if doc else None
        snippet = extract_snippet(content, query_tokens) if content else None
        items.append(SearchResultItem(doc_id=doc_id, score=round(score, 4), content=content, snippet=snippet))

    elapsed = (time.time() - start_time) * 1000
    return SearchResponse(
        query=req.query,
        algorithm=vectorizer.algorithm_name,
        total_found=len(results),
        results=items,
        execution_time_ms=round(elapsed, 2),
        corrected_query=corrected_query_str,
    )
