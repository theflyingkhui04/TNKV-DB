from pathlib import Path

from core.contracts import Document, UpsertRequest
from core.ingestion.indexer import InMemoryInvertedIndex
from core.ingestion.pipeline import process_and_ingest


def _make_doc(doc_id: str, text: str) -> Document:
    tokens = text.lower().split()
    tf = {}
    for token in tokens:
        tf[token] = tf.get(token, 0) + 1
    return Document(
        doc_id=doc_id,
        content=text,
        tokenized_content=tokens,
        term_frequencies=tf,
        metadata={},
    )


def test_version_increments_on_mutations(tmp_path: Path):
    idx = InMemoryInvertedIndex()
    assert idx.version == 0

    idx.add_document(_make_doc("1", "ha noi dep"))
    assert idx.version == 1

    idx.save_to_disk(str(tmp_path))
    idx.load_from_disk(str(tmp_path))
    assert idx.version == 2

    idx.clear()
    assert idx.version == 3
    assert idx.get_total_documents() == 0


def test_multi_batch_save_preserves_previous_disk_postings(tmp_path: Path):
    idx = InMemoryInvertedIndex()
    try:
        process_and_ingest(
            [UpsertRequest(doc_id="1", content="pho ha noi ngon")],
            index=idx,
            storage_dir=str(tmp_path),
        )
        process_and_ingest(
            [UpsertRequest(doc_id="2", content="bun bo hue ngon")],
            index=idx,
            storage_dir=str(tmp_path),
        )

        reloaded = InMemoryInvertedIndex()
        try:
            reloaded.load_from_disk(str(tmp_path))
            assert reloaded.get_total_documents() == 2

            pho_postings = reloaded.get_postings("pho")
            assert pho_postings is not None
            assert [p.doc_id for p in pho_postings.postings] == ["1"]

            hue_postings = reloaded.get_postings("hue")
            assert hue_postings is not None
            assert [p.doc_id for p in hue_postings.postings] == ["2"]

            ngon_postings = reloaded.get_postings("ngon")
            assert ngon_postings is not None
            assert sorted(p.doc_id for p in ngon_postings.postings) == ["1", "2"]
            assert ngon_postings.document_frequency == 2
        finally:
            reloaded.close()
    finally:
        idx.close()


def test_upsert_duplicate_doc_id_replaces_without_inflating_count(tmp_path: Path):
    idx = InMemoryInvertedIndex()
    try:
        idx.add_document(_make_doc("1", "tu cu"))
        idx.save_to_disk(str(tmp_path))

        idx.add_document(_make_doc("1", "tu moi"))
        idx.save_to_disk(str(tmp_path))

        assert idx.get_total_documents() == 1
        assert idx.get_postings("cu") is None
        moi = idx.get_postings("moi")
        assert moi is not None
        assert [p.doc_id for p in moi.postings] == ["1"]
    finally:
        idx.close()
