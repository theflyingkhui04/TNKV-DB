from core.contracts import Document
from core.ingestion.indexer import InMemoryInvertedIndex
from core.search.tfidf_manual import ManualTfIdfVectorizer
from core.search.vectorizer_cache import VectorizerCache


def _doc(doc_id: str, text: str) -> Document:
    tokens = text.lower().split()
    tf = {}
    for t in tokens:
        tf[t] = tf.get(t, 0) + 1
    return Document(doc_id=doc_id, content=text, tokenized_content=tokens, term_frequencies=tf)


def test_cache_hits_when_index_version_unchanged(monkeypatch):
    idx = InMemoryInvertedIndex()
    idx.add_document(_doc("0", "du lich ha long"))

    build_calls = {"count": 0}
    orig_build = ManualTfIdfVectorizer.build_vectors

    def spy_build(self, index):
        build_calls["count"] += 1
        return orig_build(self, index)

    monkeypatch.setattr(ManualTfIdfVectorizer, "build_vectors", spy_build)

    cache = VectorizerCache()
    v1 = cache.get_or_build("vietnam_tourism", "manual", idx)
    v2 = cache.get_or_build("vietnam_tourism", "manual", idx)

    assert v1 is v2
    assert build_calls["count"] == 1


def test_cache_rebuilds_after_index_mutation(monkeypatch):
    idx = InMemoryInvertedIndex()
    idx.add_document(_doc("0", "du lich ha long"))

    build_calls = {"count": 0}
    orig_build = ManualTfIdfVectorizer.build_vectors

    def spy_build(self, index):
        build_calls["count"] += 1
        return orig_build(self, index)

    monkeypatch.setattr(ManualTfIdfVectorizer, "build_vectors", spy_build)

    cache = VectorizerCache()
    v1 = cache.get_or_build("ws-11111111", "manual", idx)
    idx.add_document(_doc("1", "am thuc hue"))
    v2 = cache.get_or_build("ws-11111111", "manual", idx)

    assert v1 is not v2
    assert build_calls["count"] == 2
    assert len(v2.doc_ids) == 2


def test_cache_separates_algorithms_and_invalidates_collection():
    idx = InMemoryInvertedIndex()
    idx.add_document(_doc("0", "dien thoai pin trau"))

    cache = VectorizerCache()
    v_manual = cache.get_or_build("shopee_reviews", "manual", idx)
    v_bm25 = cache.get_or_build("shopee_reviews", "bm25", idx)

    assert v_manual is not v_bm25
    assert v_manual.algorithm_name == "tf-idf"
    assert v_bm25.algorithm_name == "bm25"

    cache.invalidate_collection("shopee_reviews")
    v_manual_after = cache.get_or_build("shopee_reviews", "manual", idx)
    assert v_manual_after is not v_manual
