import os
from pathlib import Path
import pickle
import pytest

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


def test_zero_padded_and_unicode_digit_doc_ids_preserve_exact_id(tmp_path: Path):
    idx = InMemoryInvertedIndex()
    try:
        idx.add_document(_make_doc("01", "ha noi"))
        idx.add_document(_make_doc("²", "sai gon"))
        idx.save_to_disk(str(tmp_path))

        reloaded = InMemoryInvertedIndex()
        try:
            reloaded.load_from_disk(str(tmp_path))
            ha = reloaded.get_postings("ha")
            assert ha is not None
            assert [p.doc_id for p in ha.postings] == ["01"]

            sai = reloaded.get_postings("sai")
            assert sai is not None
            assert [p.doc_id for p in sai.postings] == ["²"]
        finally:
            reloaded.close()
    finally:
        idx.close()


def test_duplicate_upsert_cleans_in_memory_trigram_index():
    idx = InMemoryInvertedIndex()
    idx.add_document(_make_doc("1", "abcdef"))
    assert "abc" in idx.trigram_index
    assert "abcdef" in idx.trigram_index["abc"]

    idx.add_document(_make_doc("1", "xyzuvw"))
    assert "abc" not in idx.trigram_index
    assert all("abcdef" not in bucket for bucket in idx.trigram_index.values())
    assert "xyz" in idx.trigram_index
    assert "xyzuvw" in idx.trigram_index["xyz"]


def test_load_from_disk_resets_state_when_index_pkl_missing(tmp_path: Path):
    idx = InMemoryInvertedIndex()
    try:
        idx.add_document(_make_doc("1", "ha noi"))
        assert idx.get_total_documents() == 1
        assert idx.get_postings("ha") is not None

        empty_dir = tmp_path / "empty_collection"
        empty_dir.mkdir()
        idx.load_from_disk(str(empty_dir))

        assert idx.get_total_documents() == 0
        assert idx.documents == {}
        assert idx.index == {}
        assert idx.dictionary == {}
        assert idx.trigram_index == {}
        assert idx.get_postings("ha") is None
        assert idx.version == 2
    finally:
        idx.close()


def test_save_to_disk_rlock_closed_handle_guard_and_tmp_cleanup(tmp_path: Path, monkeypatch):
    idx = InMemoryInvertedIndex()
    try:
        # Lock must be reentrant so save_to_disk/add_document can safely call get_postings under lock
        with idx.postings_lock:
            acquired = idx.postings_lock.acquire(blocking=False)
            assert acquired, "postings_lock must be a reentrant lock (RLock)"
            idx.postings_lock.release()

        idx.add_document(_make_doc("1", "pho ha noi"))
        idx.save_to_disk(str(tmp_path))

        # Guard against silent data loss if dictionary is non-empty while postings_file is closed
        idx.close()
        idx.add_document(_make_doc("2", "bun bo"))
        with pytest.raises(RuntimeError):
            idx.save_to_disk(str(tmp_path))

        # Reopen cleanly and verify temp files are cleaned up on write failure
        idx.load_from_disk(str(tmp_path))
        idx.add_document(_make_doc("2", "bun bo"))

        def fail_dump(*args, **kwargs):
            raise OSError("simulated disk failure")

        monkeypatch.setattr(pickle, "dump", fail_dump)
        with pytest.raises(OSError):
            idx.save_to_disk(str(tmp_path))

        assert not (tmp_path / "postings.bin.tmp").exists()
        assert not (tmp_path / "index.pkl.tmp").exists()
    finally:
        idx.close()


def test_save_to_disk_rolls_back_postings_and_reopens_handle_on_second_replace_failure(
    tmp_path: Path, monkeypatch
):
    idx = InMemoryInvertedIndex()
    try:
        idx.add_document(_make_doc("1", "pho ha noi"))
        idx.save_to_disk(str(tmp_path))

        idx.add_document(_make_doc("2", "bun bo hue"))

        real_replace = os.replace

        def fail_index_replace(src, dst):
            if str(dst).endswith("index.pkl"):
                raise OSError("simulated replace failure on index.pkl")
            return real_replace(src, dst)

        monkeypatch.setattr(os, "replace", fail_index_replace)

        with pytest.raises(OSError, match="simulated replace failure"):
            idx.save_to_disk(str(tmp_path))

        monkeypatch.undo()

        # Live handle was reopened and previous persisted term is still readable
        pho = idx.get_postings("pho")
        assert pho is not None
        assert [p.doc_id for p in pho.postings] == ["1"]

        # No .tmp or .bak files left on disk
        assert not (tmp_path / "postings.bin.tmp").exists()
        assert not (tmp_path / "index.pkl.tmp").exists()
        assert not (tmp_path / "postings.bin.bak").exists()

        # Previous postings.bin and index.pkl on disk remain intact and consistent
        reloaded = InMemoryInvertedIndex()
        try:
            reloaded.load_from_disk(str(tmp_path))
            assert reloaded.get_total_documents() == 1
            reloaded_pho = reloaded.get_postings("pho")
            assert reloaded_pho is not None
            assert [p.doc_id for p in reloaded_pho.postings] == ["1"]
            assert reloaded.get_postings("bun") is None
        finally:
            reloaded.close()
    finally:
        idx.close()


def test_save_to_disk_ignores_postings_bak_unlink_failure_after_commit(
    tmp_path: Path, monkeypatch
):
    idx = InMemoryInvertedIndex()
    try:
        idx.add_document(_make_doc("1", "pho ha noi"))
        idx.save_to_disk(str(tmp_path))

        idx.add_document(_make_doc("2", "bun bo hue"))

        real_unlink = os.unlink

        def fail_bak_unlink(path, *args, **kwargs):
            if str(path).endswith("postings.bin.bak"):
                raise PermissionError("simulated transient lock on postings.bin.bak")
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(os, "unlink", fail_bak_unlink)

        # Must succeed cleanly without rolling back postings.bin or raising
        idx.save_to_disk(str(tmp_path))

        monkeypatch.undo()

        # In-memory state is updated and newly saved terms are readable from disk
        assert idx.index == {}
        assert idx.get_total_documents() == 2
        bun = idx.get_postings("bun")
        assert bun is not None
        assert [p.doc_id for p in bun.postings] == ["2"]

        pho = idx.get_postings("pho")
        assert pho is not None
        assert [p.doc_id for p in pho.postings] == ["1"]

        # Reloading from disk confirms postings.bin and index.pkl are both the new committed versions
        reloaded = InMemoryInvertedIndex()
        try:
            reloaded.load_from_disk(str(tmp_path))
            assert reloaded.get_total_documents() == 2
            reloaded_bun = reloaded.get_postings("bun")
            assert reloaded_bun is not None
            assert [p.doc_id for p in reloaded_bun.postings] == ["2"]
        finally:
            reloaded.close()
    finally:
        idx.close()
