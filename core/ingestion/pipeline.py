from typing import List, Optional

from core.contracts import Document, UpsertRequest
from core.ingestion.indexer import InMemoryInvertedIndex, global_index
from core.search.utils import tokenize


def process_and_ingest(
    requests: List[UpsertRequest],
    index: Optional[InMemoryInvertedIndex] = None,
    storage_dir: Optional[str] = "storage",
) -> int:
    target_index = index if index is not None else global_index
    success_count = 0

    for req in requests:
        tokens = tokenize(req.content)
        term_frequencies = {}
        for token in tokens:
            term_frequencies[token] = term_frequencies.get(token, 0) + 1

        doc = Document(
            doc_id=req.doc_id,
            content=req.content,
            tokenized_content=tokens,
            term_frequencies=term_frequencies,
            metadata=req.metadata or {},
        )
        target_index.add_document(doc)
        success_count += 1

    if storage_dir:
        target_index.save_to_disk(storage_dir)

    return success_count
