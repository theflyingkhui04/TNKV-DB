# Kế hoạch triển khai nâng cấp TNKV-DB lên cloud

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nâng cấp TNKV-DB với 4 hạng mục (cache vectorizer, phân tách đa collection kèm đồng bộ Supabase, đóng gói Docker cho Hugging Face Spaces cùng Streamlit Cloud, và keep-alive/dọn dẹp tự động) để triển khai công khai ổn định, an toàn dữ liệu và có số liệu đo hiệu năng thực tế.

**Architecture:** Tách rạch ròi tầng lưu trữ snapshot (`BaseSnapshotStore`: `LocalSnapshotStore` cho phát triển/test offline và `SupabaseSnapshotStore` cho production), tầng quản lý đa collection (`CollectionManager` giữ 2 collection mẫu chỉ đọc trên RAM cùng LRU cache tối đa 10 workspace người dùng `ws-<8 hex>`), và tầng cache vectorizer (`VectorizerCache` gắn chặt với `index.version`). Backend FastAPI đóng gói Docker non-root (UID 1000) chạy cổng 7860 trên HF Spaces với snapshot mẫu dựng sẵn lúc build image; Streamlit Community Cloud giao tiếp qua `ui_client.py` với timeout 60 giây; GitHub Actions chạy mỗi 24 giờ để giữ sống cả HF Spaces lẫn Supabase Free và dọn workspace quá hạn 14 ngày.

**Tech Stack:** Python 3.11+, FastAPI, Uvicorn, Pydantic v2, SciPy, NumPy, scikit-learn, supabase-py, Streamlit, Requests, Docker, GitHub Actions, pytest, httpx.

**Spec:** `docs/update/2026-11-29-cloud-upgrade-spec.md`

## Global Constraints

- Không triển khai đăng nhập người dùng (Supabase Auth / OAuth); tách workspace bằng mã ngẫu nhiên `ws-<8 ký tự hex>`.
- 2 collection mẫu chỉ đọc cố định: `vietnam_tourism` (1.386 đoạn văn, `doc_id` `"0".."1385"`) và `shopee_reviews` (9.599 đánh giá, `doc_id` `"0".."9598"`).
- Biểu thức chính quy tên collection hợp lệ: `^(vietnam_tourism|shopee_reviews|ws-[0-9a-f]{8})$`.
- Hạn mức workspace người dùng: `MAX_USER_DOCUMENTS = 5000`, `MAX_UPLOAD_BYTES = 5 * 1024 * 1024` (5 MB), `MAX_ACTIVE_WORKSPACES = 10` (LRU trên RAM), `WORKSPACE_TTL_DAYS = 14`.
- Ghi đĩa bắt buộc nguyên tử (`*.tmp` → `os.replace()`) và bảo toàn dữ liệu khi nạp nhiều đợt liên tiếp vào cùng workspace.
- Docker HF Spaces bắt buộc chạy bằng non-root user UID `1000`, lắng nghe `0.0.0.0:7860`, chế độ Public Space, dựng sẵn `seed_storage/` lúc build image.
- Tách 3 tệp phụ thuộc: `requirements.txt` (chỉ `streamlit` + `requests` cho Streamlit Cloud), `requirements-backend.txt` (cho HF Spaces Docker), `requirements-dev.txt` (local + `pytest` + `httpx`).
- Lịch keep-alive GitHub Actions dùng cron 5 trường chuẩn `0 3 * * *` (mỗi 24 giờ).
- Toàn bộ unit test và API test phải chạy được 100% offline không cần khóa Supabase thật.

---

## Cấu trúc tệp dự kiến

| Tệp | Hành động | Trách nhiệm duy nhất |
| :--- | :--- | :--- |
| `core/ingestion/indexer.py` | Sửa | Thêm `version`, gộp postings cũ từ `postings.bin` khi nạp nhiều đợt, ghi đĩa nguyên tử `.tmp` → `os.replace` |
| `core/ingestion/pipeline.py` | Sửa | Nhận `index` và `storage_dir` tường minh thay vì hardcode `global_index` |
| `core/search/vectorizer_cache.py` | Tạo mới | Quản lý cache `(collection_name, algorithm) -> (version, BaseVectorizer)` có khóa luồng theo collection |
| `core/storage/__init__.py` | Tạo mới | Export các lớp tầng storage |
| `core/storage/errors.py` | Tạo mới | Tập exception miền rõ ràng ánh xạ 1-1 sang mã HTTP (`400`, `403`, `404`, `503`) |
| `core/storage/snapshot_store.py` | Tạo mới | Giao diện `BaseSnapshotStore`, `LocalSnapshotStore` (offline) và `SupabaseSnapshotStore` (Postgres + Storage) |
| `core/storage/collection_manager.py` | Tạo mới | Thực thi `BaseCollectionManager`: 2 seed `READONLY`, workspace `ws-*`, LRU 10, hạn mức 5.000 docs, TTL 14 ngày |
| `core/contracts.py` | Sửa | Thêm `collection_name: str = "vietnam_tourism"` vào `SmartSearchRequest` và `is_seed`/`max_documents` cho response |
| `core/runtime.py` | Tạo mới | Khởi tạo và cung cấp `AppRuntime` (`snapshot_store`, `vectorizer_cache`, `collection_manager`) tránh vòng lặp import |
| `routers/collection_api.py` | Tạo mới | Các endpoint `GET/POST /collections`, `GET/DELETE /collections/{name}` |
| `routers/ingestion_api.py` | Sửa | Đa collection `/ingestion/collections/{name}/bulk`, `/clear`, kiểm tra payload <= 5 MB, chặn route cũ trả `403` |
| `routers/search_api.py` | Sửa | Dùng `CollectionManager` + `VectorizerCache`, hỗ trợ collection rỗng, route debug theo `{name}` + giữ tương thích cũ |
| `routers/smart_api.py` | Sửa | Dùng `CollectionManager` + `VectorizerCache` theo `req.collection_name`, hỗ trợ collection rỗng |
| `main.py` | Sửa | Khởi tạo `AppRuntime` trong `lifespan`, CORS theo `ALLOWED_ORIGINS`, thêm `GET /health` và `POST /maintenance/cleanup` |
| `scripts/prepare_seed_data.py` | Tạo mới | Nén 2 tệp dữ liệu gốc từ `tests/data/` vào `seed_data/*.gz` |
| `scripts/build_seed_snapshots.py` | Tạo mới | Dựng `seed_storage/vietnam_tourism/` và `seed_storage/shopee_reviews/` với `doc_id` số |
| `scripts/benchmark_cloud_upgrade.py` | Tạo mới | Đo latency trước/sau `VectorizerCache` và tỉ lệ nén VByte trên `shopee_reviews` |
| `ui_client.py` | Tạo mới | Client HTTP cho Streamlit (`API_URL`, timeout 60s, thông báo cold start, kiểm tra kích thước 5 MB) |
| `demo_ui.py` | Sửa | Sidebar chọn 2 bộ mẫu / tạo hoặc mở workspace `ws-*`, khóa ghi trên `READONLY`, dùng `ui_client.py` |
| `.streamlit/config.toml` | Tạo mới | Giới hạn `maxUploadSize = 5` và cấu hình UI Streamlit Cloud |
| `requirements.txt`, `requirements-backend.txt`, `requirements-dev.txt` | Sửa / Tạo mới | Tách phụ thuộc gọn cho Streamlit Cloud, Docker HF Spaces và dev/test |
| `Dockerfile`, `.dockerignore` | Tạo mới | Đóng gói backend non-root UID `1000`, dựng sẵn `seed_storage/`, chạy cổng `7860` |
| `docs/deploy/supabase_schema.sql`, `docs/deploy/HF_SPACE_README.md` | Tạo mới | Migration SQL bảng `collections` và mẫu metadata YAML cho HF Space |
| `.github/workflows/keepalive.yml` | Tạo mới | Cron `0 3 * * *` gọi `/health` và `/maintenance/cleanup` |
| `.gitignore` | Sửa | Bỏ qua `seed_storage/`, giữ lại `!seed_data/*.gz` |
| `tests/test_*.py` | Tạo mới | 6 bộ kiểm thử tự động chạy offline hoàn toàn |

---

### Task 1: Nâng cấp `InMemoryInvertedIndex` — versioning, gộp postings đa đợt và ghi đĩa nguyên tử

**Files:**
- Modify: `core/ingestion/indexer.py:1-240`
- Modify: `core/ingestion/pipeline.py:1-33`
- Test: `tests/test_indexer_persistence.py`

**Interfaces:**
- Consumes: `core.contracts.Document`, `core.contracts.Posting`, `core.contracts.PostingsList`, `core.contracts.DictionaryEntry`, `core.ingestion.compression.{gap_encode,gap_decode,vb_encode,vb_decode}`
- Produces:
  - `InMemoryInvertedIndex.version: int` (tăng lên 1 mỗi khi `add_document`, `load_from_disk`, `clear`)
  - `InMemoryInvertedIndex.save_to_disk(directory_path: str) -> None` (gộp postings đĩa + RAM, ghi nguyên tử `*.tmp` → `os.replace`)
  - `process_and_ingest(requests: List[UpsertRequest], index: Optional[InMemoryInvertedIndex] = None, storage_dir: Optional[str] = "storage") -> int`

- [ ] **Step 1: Viết bộ test thất bại cho versioning, upsert trùng `doc_id` và nạp nhiều đợt liên tiếp**

Tạo tệp `tests/test_indexer_persistence.py`:

```python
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
```

- [ ] **Step 2: Chạy test để xác nhận thất bại đúng nguyên nhân**

Run: `pytest tests/test_indexer_persistence.py -v`
Expected: FAIL với `AttributeError: 'InMemoryInvertedIndex' object has no attribute 'version'` và `TypeError: process_and_ingest() got an unexpected keyword argument 'index'`.

- [ ] **Step 3: Cập nhật `core/ingestion/indexer.py` và `core/ingestion/pipeline.py`**

Thay toàn bộ nội dung `core/ingestion/indexer.py`:

```python
import os
import pickle
import threading
from typing import Dict, Optional

from core.contracts import BaseInvertedIndex, Document, PostingsList, Posting, DictionaryEntry
from core.ingestion.compression import gap_encode, gap_decode, vb_encode, vb_decode


def _word_trigrams(term: str) -> list[str]:
    if len(term) == 1:
        return [f"${term}$"]
    if len(term) > 1:
        padded = f"${term}$"
        return [padded[i : i + 3] for i in range(len(padded) - 2)]
    return []


class InMemoryInvertedIndex(BaseInvertedIndex):
    def __init__(self):
        self.documents: Dict[str, Document] = {}
        self.index: Dict[str, PostingsList] = {}
        self.dictionary: Dict[str, DictionaryEntry] = {}
        self.total_documents: int = 0
        self.trigram_index: Dict[str, set] = {}
        self.postings_file = None
        self.postings_lock = threading.Lock()
        self.version: int = 0

    def _remove_doc_from_postings(self, doc_id: str, old_terms: set[str]) -> None:
        for term in old_terms:
            postings_list = self.index.get(term)
            if postings_list is None and term in self.dictionary:
                loaded = self.get_postings(term)
                if loaded is not None:
                    self.index[term] = loaded
                    postings_list = loaded
            if postings_list is None:
                continue
            postings_list.postings = [p for p in postings_list.postings if p.doc_id != doc_id]
            postings_list.document_frequency = len(postings_list.postings)
            if postings_list.document_frequency == 0:
                self.index.pop(term, None)
                self.dictionary.pop(term, None)

    def clear(self) -> None:
        with self.postings_lock:
            self.documents.clear()
            self.index.clear()
            self.dictionary.clear()
            self.total_documents = 0
            self.trigram_index.clear()
            if self.postings_file:
                self.postings_file.close()
                self.postings_file = None
            self.version += 1

    def add_document(self, doc: Document) -> None:
        existing_doc = self.documents.get(doc.doc_id)
        if existing_doc is not None:
            self._remove_doc_from_postings(doc.doc_id, set(existing_doc.tokenized_content))

        self.documents[doc.doc_id] = doc
        self.total_documents = len(self.documents)

        for position, term in enumerate(doc.tokenized_content):
            if term not in self.index:
                if term in self.dictionary and self.postings_file is not None:
                    loaded = self.get_postings(term)
                    self.index[term] = loaded if loaded is not None else PostingsList(term=term)
                else:
                    self.index[term] = PostingsList(term=term)

            postings_list = self.index[term]
            existing_posting = next(
                (p for p in postings_list.postings if p.doc_id == doc.doc_id),
                None,
            )

            if existing_posting:
                existing_posting.frequency += 1
                existing_posting.positions.append(position)
            else:
                new_posting = Posting(doc_id=doc.doc_id, frequency=1, positions=[position])
                postings_list.postings.append(new_posting)
                postings_list.document_frequency = len(postings_list.postings)

            for tg in _word_trigrams(term):
                if tg not in self.trigram_index:
                    self.trigram_index[tg] = set()
                self.trigram_index[tg].add(term)

        self.version += 1

    def get_postings(self, term: str) -> Optional[PostingsList]:
        if term in self.index:
            return self.index[term]

        if term in self.dictionary and self.postings_file is not None:
            entry = self.dictionary[term]
            with self.postings_lock:
                self.postings_file.seek(entry.offset)
                payload = self.postings_file.read(entry.length)

            try:
                data = pickle.loads(payload)
                if isinstance(data, dict):
                    postings = []
                    if "doc_ids_bytes" in data and data["doc_ids_bytes"] is not None:
                        gaps = vb_decode(data["doc_ids_bytes"])
                        doc_ids = gap_decode(gaps)
                        for i in range(len(doc_ids)):
                            postings.append(
                                Posting(
                                    doc_id=str(doc_ids[i]),
                                    frequency=data["frequencies"][i],
                                    positions=data["positions_list"][i],
                                )
                            )
                    else:
                        for i in range(len(data["uncompressed_doc_ids"])):
                            postings.append(
                                Posting(
                                    doc_id=data["uncompressed_doc_ids"][i],
                                    frequency=data["frequencies"][i],
                                    positions=data["positions_list"][i],
                                )
                            )

                    return PostingsList(
                        term=data["term"],
                        document_frequency=data["df"],
                        postings=postings,
                    )
                return data
            except Exception:
                return None

        return None

    def get_document_frequency(self, term: str) -> int:
        if term in self.index:
            return self.index[term].document_frequency
        if term in self.dictionary:
            return self.dictionary[term].document_frequency
        return 0

    def get_total_documents(self) -> int:
        return self.total_documents

    def get_vocabulary(self) -> list:
        vocab = set(self.index.keys())
        vocab.update(self.dictionary.keys())
        return list(vocab)

    def compress_postings_vbyte(self, index: Dict[str, PostingsList]) -> Dict[str, bytes]:
        compressed_index = {}
        for term, postings_list in index.items():
            doc_ids = []
            frequencies = []
            positions_list = []
            uncompressed_doc_ids = []

            can_compress = bool(postings_list.postings) and all(
                p.doc_id.isdigit() for p in postings_list.postings
            )

            if can_compress:
                sorted_postings = sorted(postings_list.postings, key=lambda p: int(p.doc_id))
            else:
                sorted_postings = sorted(postings_list.postings, key=lambda p: p.doc_id)

            for p in sorted_postings:
                if can_compress:
                    doc_ids.append(int(p.doc_id))
                uncompressed_doc_ids.append(p.doc_id)
                frequencies.append(p.frequency)
                positions_list.append(p.positions)

            doc_ids_bytes = None
            if can_compress:
                gaps = gap_encode(doc_ids)
                doc_ids_bytes = vb_encode(gaps)

            payload = pickle.dumps(
                {
                    "term": term,
                    "df": postings_list.document_frequency,
                    "doc_ids_bytes": doc_ids_bytes,
                    "uncompressed_doc_ids": [] if can_compress else uncompressed_doc_ids,
                    "frequencies": frequencies,
                    "positions_list": positions_list,
                }
            )
            compressed_index[term] = payload

        return compressed_index

    def decompress_postings_vbyte(self, compressed_data: Dict) -> Dict[str, PostingsList]:
        return {}

    def _rebuild_trigram_index(self, terms: set[str]) -> Dict[str, set]:
        rebuilt: Dict[str, set] = {}
        for term in terms:
            for tg in _word_trigrams(term):
                if tg not in rebuilt:
                    rebuilt[tg] = set()
                rebuilt[tg].add(term)
        return rebuilt

    def save_to_disk(self, directory_path: str) -> None:
        if not self.index and not self.dictionary and self.total_documents == 0:
            return

        os.makedirs(directory_path, exist_ok=True)

        # Gộp postings đang nằm trên đĩa (chưa được sửa trong RAM) với self.index
        merged_index: Dict[str, PostingsList] = {}
        for term in list(self.dictionary.keys()):
            if term not in self.index:
                loaded = self.get_postings(term)
                if loaded is not None and loaded.postings:
                    merged_index[term] = loaded
        for term, postings_list in self.index.items():
            if postings_list.postings:
                merged_index[term] = postings_list

        compressed_index = self.compress_postings_vbyte(merged_index)
        new_trigram_index = self._rebuild_trigram_index(set(merged_index.keys()))

        postings_path = os.path.join(directory_path, "postings.bin")
        postings_tmp = postings_path + ".tmp"
        index_path = os.path.join(directory_path, "index.pkl")
        index_tmp = index_path + ".tmp"

        new_dictionary: Dict[str, DictionaryEntry] = {}
        offset = 0
        with open(postings_tmp, "wb") as pf:
            for term, payload in compressed_index.items():
                if not isinstance(payload, bytes):
                    payload = pickle.dumps(payload)
                length = len(payload)
                pf.write(payload)
                new_dictionary[term] = DictionaryEntry(
                    term=term,
                    document_frequency=merged_index[term].document_frequency,
                    offset=offset,
                    length=length,
                )
                offset += length

        with open(index_tmp, "wb") as f:
            pickle.dump(
                {
                    "documents": self.documents,
                    "dictionary": new_dictionary,
                    "total_documents": self.total_documents,
                    "trigram_index": new_trigram_index,
                },
                f,
            )

        with self.postings_lock:
            if self.postings_file:
                self.postings_file.close()
                self.postings_file = None
            os.replace(postings_tmp, postings_path)
            os.replace(index_tmp, index_path)
            self.dictionary = new_dictionary
            self.trigram_index = new_trigram_index
            self.index.clear()
            self.postings_file = open(postings_path, "rb")

    def load_from_disk(self, directory_path: str) -> None:
        with self.postings_lock:
            if self.postings_file:
                self.postings_file.close()
                self.postings_file = None

            file_path = os.path.join(directory_path, "index.pkl")
            if os.path.exists(file_path):
                with open(file_path, "rb") as f:
                    data = pickle.load(f)
                    self.documents = data.get("documents", {})
                    self.total_documents = data.get("total_documents", len(self.documents))
                    self.dictionary = data.get("dictionary", {})
                    self.trigram_index = data.get("trigram_index", {})
                self.index.clear()

            postings_path = os.path.join(directory_path, "postings.bin")
            if os.path.exists(postings_path):
                self.postings_file = open(postings_path, "rb")

            self.version += 1

    def close(self) -> None:
        with self.postings_lock:
            if self.postings_file:
                self.postings_file.close()
                self.postings_file = None


global_index = InMemoryInvertedIndex()
```

Cập nhật `core/ingestion/pipeline.py`:

```python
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
```

- [ ] **Step 4: Chạy test để xác nhận vượt qua toàn bộ**

Run: `pytest tests/test_indexer_persistence.py -v`
Expected: `3 passed`.

- [ ] **Step 5: Commit**

```bash
git add core/ingestion/indexer.py core/ingestion/pipeline.py tests/test_indexer_persistence.py
git commit -m "feat(indexer): them version, gop postings da dot va ghi dia nguyen tu"
```

---

### Task 2: Xây dựng `VectorizerCache` gắn với phiên bản chỉ mục

**Files:**
- Create: `core/search/vectorizer_cache.py`
- Test: `tests/test_vectorizer_cache.py`

**Interfaces:**
- Consumes: `core.search.vectorizer.{BaseVectorizer,get_vectorizer}`, `core.ingestion.indexer.InMemoryInvertedIndex` (thuộc tính `.version`)
- Produces:
  - `VectorizerCache.get_or_build(collection_name: str, algorithm: str, index: InMemoryInvertedIndex) -> BaseVectorizer`
  - `VectorizerCache.invalidate_collection(collection_name: str) -> None`
  - `VectorizerCache.clear_all() -> None`

- [ ] **Step 1: Viết bài test thất bại cho cache hit, invalidation và tách cache theo thuật toán**

Tạo tệp `tests/test_vectorizer_cache.py`:

```python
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
```

- [ ] **Step 2: Chạy test để xác nhận thất bại**

Run: `pytest tests/test_vectorizer_cache.py -v`
Expected: FAIL với `ModuleNotFoundError: No module named 'core.search.vectorizer_cache'`.

- [ ] **Step 3: Triển khai `core/search/vectorizer_cache.py`**

Tạo tệp `core/search/vectorizer_cache.py`:

```python
import threading
from typing import Dict, Tuple

from core.ingestion.indexer import InMemoryInvertedIndex
from core.search.vectorizer import BaseVectorizer, get_vectorizer


class VectorizerCache:
    """Cache vectorizer theo (collection_name, algorithm) gắn với index.version."""

    def __init__(self) -> None:
        self._entries: Dict[Tuple[str, str], Tuple[int, BaseVectorizer]] = {}
        self._global_lock = threading.Lock()
        self._collection_locks: Dict[str, threading.Lock] = {}

    def _get_collection_lock(self, collection_name: str) -> threading.Lock:
        with self._global_lock:
            lock = self._collection_locks.get(collection_name)
            if lock is None:
                lock = threading.Lock()
                self._collection_locks[collection_name] = lock
            return lock

    def get_or_build(
        self,
        collection_name: str,
        algorithm: str,
        index: InMemoryInvertedIndex,
    ) -> BaseVectorizer:
        lock = self._get_collection_lock(collection_name)
        key = (collection_name, algorithm)
        with lock:
            cached = self._entries.get(key)
            if cached is not None and cached[0] == index.version:
                return cached[1]

            vectorizer = get_vectorizer(algorithm)
            vectorizer.build_vectors(index)
            self._entries[key] = (index.version, vectorizer)
            return vectorizer

    def invalidate_collection(self, collection_name: str) -> None:
        lock = self._get_collection_lock(collection_name)
        with lock:
            keys_to_delete = [k for k in self._entries if k[0] == collection_name]
            for key in keys_to_delete:
                self._entries.pop(key, None)

    def clear_all(self) -> None:
        with self._global_lock:
            self._entries.clear()
            self._collection_locks.clear()
```

- [ ] **Step 4: Chạy test để xác nhận vượt qua**

Run: `pytest tests/test_vectorizer_cache.py -v`
Expected: `3 passed`.

- [ ] **Step 5: Commit**

```bash
git add core/search/vectorizer_cache.py tests/test_vectorizer_cache.py
git commit -m "feat(search): them VectorizerCache gan voi phien ban chi muc"
```

---

### Task 3: Xây dựng tầng `SnapshotStore` (Local & Supabase) và SQL schema

**Files:**
- Create: `core/storage/__init__.py`
- Create: `core/storage/errors.py`
- Create: `core/storage/snapshot_store.py`
- Create: `docs/deploy/supabase_schema.sql`
- Test: `tests/test_snapshot_store.py`

**Interfaces:**
- Consumes: stdlib (`os`, `json`, `shutil`, `datetime`), optional `supabase.create_client` (chỉ import khi khởi tạo `SupabaseSnapshotStore`)
- Produces:
  - `core.storage.errors`: `TNKVStorageError`, `InvalidCollectionNameError`, `CollectionNotFoundError`, `ReadOnlyCollectionError`, `DocumentLimitExceededError`, `StorageUnavailableError`
  - `BaseSnapshotStore` (ABC) với các phương thức:
    - `get_collection_meta(name: str) -> Optional[Dict[str, Any]]`
    - `upsert_collection_meta(meta: Dict[str, Any]) -> None`
    - `delete_collection_meta(name: str) -> None`
    - `list_seed_collections() -> List[Dict[str, Any]]`
    - `touch_last_accessed(name: str) -> None`
    - `list_expired_workspaces(ttl_days: int = 14) -> List[str]`
    - `upload_snapshot(name: str, local_dir: str) -> int`
    - `download_snapshot(name: str, local_dir: str) -> bool`
    - `delete_snapshot(name: str) -> None`
    - `ping(timeout_sec: float = 5.0) -> bool`
  - `LocalSnapshotStore`, `SupabaseSnapshotStore`, `create_snapshot_store_from_env(local_dir: str) -> BaseSnapshotStore`

- [ ] **Step 1: Viết bài test thất bại cho `LocalSnapshotStore` và `SupabaseSnapshotStore` (mock client)**

Tạo tệp `tests/test_snapshot_store.py`:

```python
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

from core.storage.snapshot_store import LocalSnapshotStore, SupabaseSnapshotStore


def test_local_snapshot_store_upload_download_and_ttl(tmp_path: Path):
    store = LocalSnapshotStore(str(tmp_path / "remote_store"))
    src = tmp_path / "src_ws"
    src.mkdir()
    (src / "index.pkl").write_bytes(b"fake-index")
    (src / "postings.bin").write_bytes(b"fake-postings")

    now = datetime.now(timezone.utc)
    old_ts = (now - timedelta(days=20)).isoformat()
    fresh_ts = now.isoformat()

    store.upsert_collection_meta(
        {
            "name": "ws-aaaaaaaa",
            "description": "old",
            "status": "active",
            "is_seed": False,
            "total_documents": 1,
            "vocabulary_size": 2,
            "storage_bytes": 0,
            "created_at": old_ts,
            "last_accessed_at": old_ts,
        }
    )
    store.upsert_collection_meta(
        {
            "name": "ws-bbbbbbbb",
            "description": "fresh",
            "status": "active",
            "is_seed": False,
            "total_documents": 1,
            "vocabulary_size": 2,
            "storage_bytes": 0,
            "created_at": fresh_ts,
            "last_accessed_at": fresh_ts,
        }
    )

    uploaded_bytes = store.upload_snapshot("ws-aaaaaaaa", str(src))
    assert uploaded_bytes == len(b"fake-index") + len(b"fake-postings")

    dst = tmp_path / "dst_ws"
    assert store.download_snapshot("ws-aaaaaaaa", str(dst)) is True
    assert (dst / "index.pkl").read_bytes() == b"fake-index"
    assert (dst / "postings.bin").read_bytes() == b"fake-postings"

    expired = store.list_expired_workspaces(ttl_days=14)
    assert expired == ["ws-aaaaaaaa"]

    store.delete_snapshot("ws-aaaaaaaa")
    store.delete_collection_meta("ws-aaaaaaaa")
    assert store.get_collection_meta("ws-aaaaaaaa") is None
    assert store.download_snapshot("ws-aaaaaaaa", str(tmp_path / "dst2")) is False
    assert store.ping() is True


def test_supabase_snapshot_store_ping_and_upload_with_mock_client(tmp_path: Path):
    mock_client = MagicMock()
    mock_table = MagicMock()
    mock_client.table.return_value = mock_table
    mock_table.select.return_value.limit.return_value.execute.return_value = MagicMock(data=[])

    mock_bucket = MagicMock()
    mock_client.storage.from_.return_value = mock_bucket

    store = SupabaseSnapshotStore(client=mock_client, bucket="tnkv-snapshots")
    assert store.ping() is True

    src = tmp_path / "ws"
    src.mkdir()
    (src / "index.pkl").write_bytes(b"1234")
    (src / "postings.bin").write_bytes(b"56789")

    total_bytes = store.upload_snapshot("ws-12345678", str(src))
    assert total_bytes == 9
    assert mock_bucket.upload.call_count == 2

    mock_table.select.side_effect = RuntimeError("connection refused")
    assert store.ping() is False
```

- [ ] **Step 2: Chạy test để xác nhận thất bại**

Run: `pytest tests/test_snapshot_store.py -v`
Expected: FAIL với `ModuleNotFoundError: No module named 'core.storage'`.

- [ ] **Step 3: Tạo `core/storage/errors.py`, `core/storage/snapshot_store.py`, `core/storage/__init__.py` và `docs/deploy/supabase_schema.sql`**

Tạo `core/storage/errors.py`:

```python
class TNKVStorageError(Exception):
    """Lỗi nền tảng cho tầng quản lý collection và snapshot."""


class InvalidCollectionNameError(TNKVStorageError):
    """Tên collection không hợp lệ hoặc không đúng định dạng cho phép."""


class CollectionNotFoundError(TNKVStorageError):
    """Collection hoặc workspace không tồn tại."""


class ReadOnlyCollectionError(TNKVStorageError):
    """Không được phép ghi/xóa trên collection chỉ đọc."""


class DocumentLimitExceededError(TNKVStorageError):
    """Vượt giới hạn số lượng tài liệu tối đa của workspace."""


class StorageUnavailableError(TNKVStorageError):
    """Không thể kết nối tới backend lưu trữ bền vững (Supabase)."""
```

Tạo `core/storage/snapshot_store.py`:

```python
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import threading
from typing import Any, Dict, List, Optional

from core.storage.errors import StorageUnavailableError

SNAPSHOT_FILES = ("index.pkl", "postings.bin")


class BaseSnapshotStore(ABC):
    @abstractmethod
    def get_collection_meta(self, name: str) -> Optional[Dict[str, Any]]:
        pass

    @abstractmethod
    def upsert_collection_meta(self, meta: Dict[str, Any]) -> None:
        pass

    @abstractmethod
    def delete_collection_meta(self, name: str) -> None:
        pass

    @abstractmethod
    def list_seed_collections(self) -> List[Dict[str, Any]]:
        pass

    @abstractmethod
    def touch_last_accessed(self, name: str) -> None:
        pass

    @abstractmethod
    def list_expired_workspaces(self, ttl_days: int = 14) -> List[str]:
        pass

    @abstractmethod
    def upload_snapshot(self, name: str, local_dir: str) -> int:
        pass

    @abstractmethod
    def download_snapshot(self, name: str, local_dir: str) -> bool:
        pass

    @abstractmethod
    def delete_snapshot(self, name: str) -> None:
        pass

    @abstractmethod
    def ping(self, timeout_sec: float = 5.0) -> bool:
        pass


class LocalSnapshotStore(BaseSnapshotStore):
    """Cài đặt lưu trữ cục bộ dùng cho phát triển và kiểm thử offline."""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.meta_path = os.path.join(base_dir, "collections_meta.json")
        self.snapshots_dir = os.path.join(base_dir, "snapshots")
        self._lock = threading.RLock()
        os.makedirs(self.snapshots_dir, exist_ok=True)

    def _read_all_meta(self) -> Dict[str, Dict[str, Any]]:
        if not os.path.exists(self.meta_path):
            return {}
        with open(self.meta_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _write_all_meta(self, data: Dict[str, Dict[str, Any]]) -> None:
        os.makedirs(self.base_dir, exist_ok=True)
        tmp_path = self.meta_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.meta_path)

    def get_collection_meta(self, name: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._read_all_meta().get(name)

    def upsert_collection_meta(self, meta: Dict[str, Any]) -> None:
        with self._lock:
            all_meta = self._read_all_meta()
            all_meta[meta["name"]] = dict(meta)
            self._write_all_meta(all_meta)

    def delete_collection_meta(self, name: str) -> None:
        with self._lock:
            all_meta = self._read_all_meta()
            if name in all_meta:
                del all_meta[name]
                self._write_all_meta(all_meta)

    def list_seed_collections(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [m for m in self._read_all_meta().values() if m.get("is_seed")]

    def touch_last_accessed(self, name: str) -> None:
        with self._lock:
            all_meta = self._read_all_meta()
            if name in all_meta:
                all_meta[name]["last_accessed_at"] = datetime.now(timezone.utc).isoformat()
                self._write_all_meta(all_meta)

    def list_expired_workspaces(self, ttl_days: int = 14) -> List[str]:
        cutoff = datetime.now(timezone.utc) - timedelta(days=ttl_days)
        expired: List[str] = []
        with self._lock:
            for name, meta in self._read_all_meta().items():
                if meta.get("is_seed"):
                    continue
                raw_ts = meta.get("last_accessed_at") or meta.get("created_at")
                if not raw_ts:
                    continue
                parsed = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                if parsed < cutoff:
                    expired.append(name)
        return sorted(expired)

    def upload_snapshot(self, name: str, local_dir: str) -> int:
        with self._lock:
            target_dir = os.path.join(self.snapshots_dir, name)
            os.makedirs(target_dir, exist_ok=True)
            total_bytes = 0
            for filename in SNAPSHOT_FILES:
                src = os.path.join(local_dir, filename)
                if os.path.exists(src):
                    dst = os.path.join(target_dir, filename)
                    shutil.copy2(src, dst)
                    total_bytes += os.path.getsize(dst)
            return total_bytes

    def download_snapshot(self, name: str, local_dir: str) -> bool:
        with self._lock:
            src_dir = os.path.join(self.snapshots_dir, name)
            index_src = os.path.join(src_dir, "index.pkl")
            if not os.path.exists(index_src):
                return False
            os.makedirs(local_dir, exist_ok=True)
            for filename in SNAPSHOT_FILES:
                src = os.path.join(src_dir, filename)
                if os.path.exists(src):
                    shutil.copy2(src, os.path.join(local_dir, filename))
            return True

    def delete_snapshot(self, name: str) -> None:
        with self._lock:
            target_dir = os.path.join(self.snapshots_dir, name)
            if os.path.exists(target_dir):
                shutil.rmtree(target_dir, ignore_errors=True)

    def ping(self, timeout_sec: float = 5.0) -> bool:
        return True


class SupabaseSnapshotStore(BaseSnapshotStore):
    """Lưu metadata vào Supabase Postgres và snapshot nhị phân vào Supabase Storage."""

    def __init__(
        self,
        url: Optional[str] = None,
        service_key: Optional[str] = None,
        bucket: str = "tnkv-snapshots",
        client: Any = None,
    ) -> None:
        self.bucket = bucket
        if client is not None:
            self._client = client
        else:
            if not url or not service_key:
                raise StorageUnavailableError("Thiếu SUPABASE_URL hoặc SUPABASE_SERVICE_KEY.")
            from supabase import create_client

            self._client = create_client(url, service_key)

    def get_collection_meta(self, name: str) -> Optional[Dict[str, Any]]:
        try:
            res = self._client.table("collections").select("*").eq("name", name).limit(1).execute()
            rows = res.data or []
            return rows[0] if rows else None
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi đọc metadata từ Supabase: {exc}") from exc

    def upsert_collection_meta(self, meta: Dict[str, Any]) -> None:
        try:
            self._client.table("collections").upsert(meta, on_conflict="name").execute()
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi ghi metadata lên Supabase: {exc}") from exc

    def delete_collection_meta(self, name: str) -> None:
        try:
            self._client.table("collections").delete().eq("name", name).execute()
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi xóa metadata trên Supabase: {exc}") from exc

    def list_seed_collections(self) -> List[Dict[str, Any]]:
        try:
            res = self._client.table("collections").select("*").eq("is_seed", True).execute()
            return res.data or []
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi đọc danh sách seed trên Supabase: {exc}") from exc

    def touch_last_accessed(self, name: str) -> None:
        try:
            now_iso = datetime.now(timezone.utc).isoformat()
            self._client.table("collections").update({"last_accessed_at": now_iso}).eq("name", name).execute()
        except Exception:
            # Không chặn luồng tìm kiếm nếu chỉ lỗi cập nhật dấu thời gian
            return

    def list_expired_workspaces(self, ttl_days: int = 14) -> List[str]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=ttl_days)).isoformat()
        try:
            res = (
                self._client.table("collections")
                .select("name")
                .eq("is_seed", False)
                .lt("last_accessed_at", cutoff)
                .execute()
            )
            return sorted(row["name"] for row in (res.data or []))
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi truy vấn workspace quá hạn: {exc}") from exc

    def upload_snapshot(self, name: str, local_dir: str) -> int:
        bucket_api = self._client.storage.from_(self.bucket)
        total_bytes = 0
        try:
            for filename in SNAPSHOT_FILES:
                local_path = os.path.join(local_dir, filename)
                if not os.path.exists(local_path):
                    continue
                with open(local_path, "rb") as f:
                    payload = f.read()
                total_bytes += len(payload)
                remote_path = f"{name}/{filename}"
                bucket_api.upload(
                    path=remote_path,
                    file=payload,
                    file_options={"upsert": "true", "content-type": "application/octet-stream"},
                )
            return total_bytes
        except Exception as exc:
            raise StorageUnavailableError(f"Lỗi upload snapshot lên Supabase Storage: {exc}") from exc

    def download_snapshot(self, name: str, local_dir: str) -> bool:
        bucket_api = self._client.storage.from_(self.bucket)
        os.makedirs(local_dir, exist_ok=True)
        downloaded_any = False
        for filename in SNAPSHOT_FILES:
            remote_path = f"{name}/{filename}"
            try:
                payload = bucket_api.download(remote_path)
            except Exception:
                if filename == "index.pkl":
                    return False
                continue
            if payload:
                tmp_path = os.path.join(local_dir, filename + ".tmp")
                final_path = os.path.join(local_dir, filename)
                with open(tmp_path, "wb") as f:
                    f.write(payload)
                os.replace(tmp_path, final_path)
                downloaded_any = True
        return downloaded_any

    def delete_snapshot(self, name: str) -> None:
        bucket_api = self._client.storage.from_(self.bucket)
        paths = [f"{name}/{filename}" for filename in SNAPSHOT_FILES]
        try:
            bucket_api.remove(paths)
        except Exception:
            return

    def ping(self, timeout_sec: float = 5.0) -> bool:
        try:
            self._client.table("collections").select("name").limit(1).execute()
            return True
        except Exception:
            return False


def create_snapshot_store_from_env(local_dir: str = "storage/_local_store") -> BaseSnapshotStore:
    backend = os.getenv("STORAGE_BACKEND", "local").strip().lower()
    if backend == "supabase":
        return SupabaseSnapshotStore(
            url=os.getenv("SUPABASE_URL"),
            service_key=os.getenv("SUPABASE_SERVICE_KEY"),
            bucket=os.getenv("SUPABASE_BUCKET", "tnkv-snapshots"),
        )
    return LocalSnapshotStore(local_dir)
```

Tạo `core/storage/__init__.py`:

```python
from core.storage.errors import (
    CollectionNotFoundError,
    DocumentLimitExceededError,
    InvalidCollectionNameError,
    ReadOnlyCollectionError,
    StorageUnavailableError,
    TNKVStorageError,
)
from core.storage.snapshot_store import (
    BaseSnapshotStore,
    LocalSnapshotStore,
    SupabaseSnapshotStore,
    create_snapshot_store_from_env,
)

__all__ = [
    "BaseSnapshotStore",
    "LocalSnapshotStore",
    "SupabaseSnapshotStore",
    "create_snapshot_store_from_env",
    "TNKVStorageError",
    "InvalidCollectionNameError",
    "CollectionNotFoundError",
    "ReadOnlyCollectionError",
    "DocumentLimitExceededError",
    "StorageUnavailableError",
]
```

Tạo `docs/deploy/supabase_schema.sql`:

```sql
CREATE TABLE IF NOT EXISTS public.collections (
    name TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('readonly', 'active')),
    is_seed BOOLEAN NOT NULL DEFAULT FALSE,
    total_documents INTEGER NOT NULL DEFAULT 0,
    vocabulary_size INTEGER NOT NULL DEFAULT 0,
    storage_bytes BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_accessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_collections_cleanup
    ON public.collections (is_seed, last_accessed_at)
    WHERE is_seed = FALSE;
```

- [ ] **Step 4: Chạy test để xác nhận vượt qua**

Run: `pytest tests/test_snapshot_store.py -v`
Expected: `2 passed`.

- [ ] **Step 5: Commit**

```bash
git add core/storage/__init__.py core/storage/errors.py core/storage/snapshot_store.py docs/deploy/supabase_schema.sql tests/test_snapshot_store.py
git commit -m "feat(storage): them BaseSnapshotStore (Local va Supabase) va SQL schema"
```

---

### Task 4: Xây dựng `CollectionManager` (2 seed chỉ đọc, workspace `ws-*`, LRU 10, hạn mức 5.000 docs và TTL 14 ngày)

**Files:**
- Modify: `core/contracts.py:104-123` và `core/contracts.py:184-189`
- Create: `core/storage/collection_manager.py`
- Test: `tests/test_collection_manager.py`

**Interfaces:**
- Consumes: `core.contracts.{BaseCollectionManager,Collection,CollectionConfig,CollectionStats,CollectionStatus,CreateCollectionRequest,UpsertRequest}`, `core.ingestion.indexer.InMemoryInvertedIndex`, `core.ingestion.pipeline.process_and_ingest`, `core.search.vectorizer_cache.VectorizerCache`, `core.storage.snapshot_store.BaseSnapshotStore`, `core.storage.errors.*`
- Produces:
  - `SmartSearchRequest.collection_name: str = "vietnam_tourism"`
  - `CollectionManager(snapshot_store, vectorizer_cache, storage_root, seed_root, max_active_workspaces=10, max_user_documents=5000)` với các phương thức:
    - `initialize_seeds() -> None`
    - `create_workspace(description: str = "") -> Collection`
    - `get_collection(name: str) -> Optional[Collection]`
    - `list_collections() -> List[Collection]` (chỉ trả 2 collection seed `READONLY`)
    - `delete_collection(name: str) -> bool`
    - `collection_exists(name: str) -> bool`
    - `get_index(name: str) -> InMemoryInvertedIndex`
    - `ingest_documents(name: str, requests: List[UpsertRequest]) -> int`
    - `clear_collection(name: str) -> None`
    - `cleanup_expired_workspaces(ttl_days: int = 14) -> List[str]`
    - `health_status() -> Dict[str, Any]`
    - `close_all() -> None`

- [ ] **Step 1: Viết bộ test thất bại cho `CollectionManager`**

Tạo `tests/test_collection_manager.py`:

```python
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

from core.contracts import UpsertRequest
from core.ingestion.indexer import InMemoryInvertedIndex
from core.ingestion.pipeline import process_and_ingest
from core.search.vectorizer_cache import VectorizerCache
from core.storage.collection_manager import CollectionManager
from core.storage.errors import (
    CollectionNotFoundError,
    DocumentLimitExceededError,
    InvalidCollectionNameError,
    ReadOnlyCollectionError,
)
from core.storage.snapshot_store import LocalSnapshotStore


def _prepare_seed(seed_root: Path, name: str, docs: list[tuple[str, str]]) -> None:
    target = seed_root / name
    target.mkdir(parents=True, exist_ok=True)
    idx = InMemoryInvertedIndex()
    try:
        process_and_ingest(
            [UpsertRequest(doc_id=d, content=c) for d, c in docs],
            index=idx,
            storage_dir=str(target),
        )
    finally:
        idx.close()


def _make_manager(tmp_path: Path, max_active: int = 10, max_docs: int = 5000) -> CollectionManager:
    seed_root = tmp_path / "seed_storage"
    _prepare_seed(seed_root, "vietnam_tourism", [("0", "vinh ha long quang ninh")])
    _prepare_seed(seed_root, "shopee_reviews", [("0", "giao hang nhanh dong goi dep")])
    store = LocalSnapshotStore(str(tmp_path / "remote_store"))
    cache = VectorizerCache()
    mgr = CollectionManager(
        snapshot_store=store,
        vectorizer_cache=cache,
        storage_root=str(tmp_path / "runtime_storage"),
        seed_root=str(seed_root),
        max_active_workspaces=max_active,
        max_user_documents=max_docs,
    )
    mgr.initialize_seeds()
    return mgr


def test_seed_collections_are_readonly_and_hidden_workspaces(tmp_path: Path):
    mgr = _make_manager(tmp_path)
    try:
        seeds = mgr.list_collections()
        assert sorted(c.name for c in seeds) == ["shopee_reviews", "vietnam_tourism"]

        with pytest.raises(ReadOnlyCollectionError):
            mgr.ingest_documents("vietnam_tourism", [UpsertRequest(doc_id="99", content="test")])
        with pytest.raises(ReadOnlyCollectionError):
            mgr.clear_collection("shopee_reviews")
        with pytest.raises(ReadOnlyCollectionError):
            mgr.delete_collection("vietnam_tourism")

        ws = mgr.create_workspace()
        assert ws.name.startswith("ws-") and len(ws.name) == 11
        # Workspace riêng không lộ ra trong list_collections công khai
        assert [c.name for c in mgr.list_collections()] == [c.name for c in seeds]
    finally:
        mgr.close_all()


def test_workspace_multi_batch_ingest_reloads_after_lru_eviction(tmp_path: Path):
    mgr = _make_manager(tmp_path, max_active=2, max_docs=5000)
    try:
        ws1 = mgr.create_workspace()
        mgr.ingest_documents(ws1.name, [UpsertRequest(doc_id="1", content="hoc may co ban")])
        mgr.ingest_documents(ws1.name, [UpsertRequest(doc_id="2", content="truy xuat thong tin")])

        # Tạo thêm 2 workspace để ép ws1 bị đẩy khỏi LRU (max_active=2)
        ws2 = mgr.create_workspace()
        mgr.ingest_documents(ws2.name, [UpsertRequest(doc_id="1", content="du lieu hai")])
        ws3 = mgr.create_workspace()
        mgr.ingest_documents(ws3.name, [UpsertRequest(doc_id="1", content="du lieu ba")])

        assert ws1.name not in mgr._user_indices

        # Truy cập lại ws1 -> tự tải từ SnapshotStore và còn đủ cả 2 đợt nạp
        reloaded_idx = mgr.get_index(ws1.name)
        assert reloaded_idx.get_total_documents() == 2
        assert reloaded_idx.get_postings("may") is not None
        assert reloaded_idx.get_postings("truy") is not None
    finally:
        mgr.close_all()


def test_document_limit_name_validation_and_ttl_cleanup(tmp_path: Path):
    mgr = _make_manager(tmp_path, max_docs=2)
    try:
        with pytest.raises(InvalidCollectionNameError):
            mgr.get_index("../etc/passwd")
        with pytest.raises(CollectionNotFoundError):
            mgr.get_index("ws-deadbeef")

        ws = mgr.create_workspace()
        with pytest.raises(DocumentLimitExceededError):
            mgr.ingest_documents(
                ws.name,
                [
                    UpsertRequest(doc_id="1", content="a"),
                    UpsertRequest(doc_id="2", content="b"),
                    UpsertRequest(doc_id="3", content="c"),
                ],
            )
        # Lỗi vượt hạn mức không được làm hỏng trạng thái workspace
        assert mgr.get_index(ws.name).get_total_documents() == 0

        # Giả lập workspace hết hạn 20 ngày
        meta = mgr.snapshot_store.get_collection_meta(ws.name)
        assert meta is not None
        meta["last_accessed_at"] = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
        mgr.snapshot_store.upsert_collection_meta(meta)

        deleted = mgr.cleanup_expired_workspaces(ttl_days=14)
        assert deleted == [ws.name]
        assert mgr.collection_exists(ws.name) is False
    finally:
        mgr.close_all()
```

- [ ] **Step 2: Chạy test để xác nhận thất bại**

Run: `pytest tests/test_collection_manager.py -v`
Expected: FAIL với `ModuleNotFoundError: No module named 'core.storage.collection_manager'`.

- [ ] **Step 3: Cập nhật `core/contracts.py` và triển khai `core/storage/collection_manager.py`**

Cập nhật `CollectionInfoResponse` (thêm `is_seed`, `max_documents`) và `SmartSearchRequest` (thêm `collection_name`) trong `core/contracts.py`:

```python
class CollectionInfoResponse(BaseModel):
    """Schema cho response thông tin một Collection."""
    name: str
    description: str
    status: str
    is_seed: bool = False
    default_ranker: str = "tfidf"
    language: str = "vi"
    total_documents: int
    total_terms: int
    avg_document_length: float = 0.0
    index_size_bytes: int = 0
    max_documents: Optional[int] = None
    last_updated: Optional[str] = None
    created_at: str
```

Và trong `SmartSearchRequest`:

```python
class SmartSearchRequest(SearchRequest):
    """Schema cho request tìm kiếm nâng cao (kế thừa SearchRequest)."""
    collection_name: str = Field("vietnam_tourism", description="Tên collection hoặc mã workspace")
    use_spell_check: bool = Field(False, description="Bật tính năng sửa lỗi chính tả truy vấn")
    use_rocchio: bool = Field(False, description="Bật tính năng mở rộng truy vấn (Rocchio)")
    positive_feedback_ids: List[str] = Field(default_factory=list, description="Danh sách ID tài liệu phản hồi tích cực")
```

Tạo `core/storage/collection_manager.py`:

```python
from collections import OrderedDict
from datetime import datetime, timezone
import os
import re
import secrets
import shutil
import threading
from typing import Any, Dict, List, Optional

from core.contracts import (
    BaseCollectionManager,
    Collection,
    CollectionConfig,
    CollectionStats,
    CollectionStatus,
    CreateCollectionRequest,
    UpsertRequest,
)
from core.ingestion.indexer import InMemoryInvertedIndex
from core.ingestion.pipeline import process_and_ingest
from core.search.vectorizer_cache import VectorizerCache
from core.storage.errors import (
    CollectionNotFoundError,
    DocumentLimitExceededError,
    InvalidCollectionNameError,
    ReadOnlyCollectionError,
    StorageUnavailableError,
)
from core.storage.snapshot_store import BaseSnapshotStore

SEED_COLLECTIONS: Dict[str, str] = {
    "vietnam_tourism": "Bộ dữ liệu mẫu 1.386 đoạn văn du lịch Việt Nam (chỉ đọc)",
    "shopee_reviews": "Bộ dữ liệu mẫu 9.599 đánh giá Shopee tiếng Việt (chỉ đọc)",
}

VALID_COLLECTION_RE = re.compile(r"^(vietnam_tourism|shopee_reviews|ws-[0-9a-f]{8})$")


class CollectionManager(BaseCollectionManager):
    """Quản lý 2 collection seed chỉ đọc và LRU cache cho các workspace người dùng."""

    def __init__(
        self,
        snapshot_store: BaseSnapshotStore,
        vectorizer_cache: VectorizerCache,
        storage_root: str = "storage",
        seed_root: str = "seed_storage",
        max_active_workspaces: int = 10,
        max_user_documents: int = 5000,
    ) -> None:
        self.snapshot_store = snapshot_store
        self.vectorizer_cache = vectorizer_cache
        self.storage_root = storage_root
        self.seed_root = seed_root
        self.max_active_workspaces = max_active_workspaces
        self.max_user_documents = max_user_documents

        self._lock = threading.RLock()
        self._seed_indices: Dict[str, InMemoryInvertedIndex] = {}
        self._seed_meta: Dict[str, Collection] = {}
        self._user_indices: OrderedDict[str, InMemoryInvertedIndex] = OrderedDict()

        os.makedirs(self.storage_root, exist_ok=True)

    @staticmethod
    def validate_name(name: str) -> None:
        if not VALID_COLLECTION_RE.match(name):
            raise InvalidCollectionNameError(
                f"Tên collection '{name}' không hợp lệ. Chỉ chấp nhận bộ mẫu hoặc mã ws-<8 hex>."
            )

    def _workspace_dir(self, name: str) -> str:
        return os.path.join(self.storage_root, name)

    @staticmethod
    def _dir_size_bytes(directory: str) -> int:
        total = 0
        for filename in ("index.pkl", "postings.bin"):
            path = os.path.join(directory, filename)
            if os.path.exists(path):
                total += os.path.getsize(path)
        return total

    def initialize_seeds(self) -> None:
        with self._lock:
            now = datetime.now(timezone.utc)
            for name, desc in SEED_COLLECTIONS.items():
                seed_dir = os.path.join(self.seed_root, name)
                idx = InMemoryInvertedIndex()
                if os.path.exists(os.path.join(seed_dir, "index.pkl")):
                    idx.load_from_disk(seed_dir)
                self._seed_indices[name] = idx

                size_bytes = self._dir_size_bytes(seed_dir)
                col = Collection(
                    name=name,
                    description=desc,
                    config=CollectionConfig(max_documents=None),
                    stats=CollectionStats(
                        total_documents=idx.get_total_documents(),
                        total_terms=len(idx.get_vocabulary()),
                        index_size_bytes=size_bytes,
                        last_updated=now,
                    ),
                    status=CollectionStatus.READONLY,
                    created_at=now,
                    metadata={"is_seed": True},
                )
                self._seed_meta[name] = col

                # Đồng bộ metadata seed sang Supabase nếu sẵn sàng (fail-safe nếu lỗi)
                try:
                    self.snapshot_store.upsert_collection_meta(
                        {
                            "name": name,
                            "description": desc,
                            "status": CollectionStatus.READONLY.value,
                            "is_seed": True,
                            "total_documents": col.stats.total_documents,
                            "vocabulary_size": col.stats.total_terms,
                            "storage_bytes": size_bytes,
                            "created_at": now.isoformat(),
                            "last_accessed_at": now.isoformat(),
                        }
                    )
                except StorageUnavailableError:
                    pass

    def _evict_if_needed(self) -> None:
        while len(self._user_indices) > self.max_active_workspaces:
            evicted_name, evicted_idx = self._user_indices.popitem(last=False)
            evicted_idx.close()
            self.vectorizer_cache.invalidate_collection(evicted_name)

    def create_workspace(self, description: str = "") -> Collection:
        with self._lock:
            name = ""
            for _ in range(10):
                candidate = f"ws-{secrets.token_hex(4)}"
                if candidate not in self._user_indices and self.snapshot_store.get_collection_meta(candidate) is None:
                    name = candidate
                    break
            if not name:
                raise StorageUnavailableError("Không thể sinh mã workspace duy nhất.")

            now = datetime.now(timezone.utc)
            meta = {
                "name": name,
                "description": description or "Workspace riêng của người dùng",
                "status": CollectionStatus.ACTIVE.value,
                "is_seed": False,
                "total_documents": 0,
                "vocabulary_size": 0,
                "storage_bytes": 0,
                "created_at": now.isoformat(),
                "last_accessed_at": now.isoformat(),
            }
            self.snapshot_store.upsert_collection_meta(meta)

            idx = InMemoryInvertedIndex()
            self._user_indices[name] = idx
            self._user_indices.move_to_end(name)
            self._evict_if_needed()

            return self._meta_to_collection(meta)

    def create_collection(self, request: CreateCollectionRequest) -> Collection:
        return self.create_workspace(description=request.description)

    def _meta_to_collection(self, meta: Dict[str, Any]) -> Collection:
        created_raw = meta.get("created_at") or datetime.now(timezone.utc).isoformat()
        updated_raw = meta.get("last_accessed_at") or created_raw
        is_seed = bool(meta.get("is_seed", False))
        return Collection(
            name=meta["name"],
            description=meta.get("description", ""),
            config=CollectionConfig(max_documents=None if is_seed else self.max_user_documents),
            stats=CollectionStats(
                total_documents=int(meta.get("total_documents", 0)),
                total_terms=int(meta.get("vocabulary_size", 0)),
                index_size_bytes=int(meta.get("storage_bytes", 0)),
                last_updated=datetime.fromisoformat(updated_raw.replace("Z", "+00:00")),
            ),
            status=CollectionStatus(meta.get("status", "active")),
            created_at=datetime.fromisoformat(created_raw.replace("Z", "+00:00")),
            metadata={"is_seed": is_seed},
        )

    def get_collection(self, name: str) -> Optional[Collection]:
        self.validate_name(name)
        with self._lock:
            if name in self._seed_meta:
                return self._seed_meta[name]
            meta = self.snapshot_store.get_collection_meta(name)
            if meta is None:
                return None
            return self._meta_to_collection(meta)

    def list_collections(self) -> List[Collection]:
        with self._lock:
            return [self._seed_meta[k] for k in sorted(self._seed_meta.keys())]

    def collection_exists(self, name: str) -> bool:
        try:
            return self.get_collection(name) is not None
        except InvalidCollectionNameError:
            return False

    def update_stats(self, name: str, stats: CollectionStats) -> None:
        with self._lock:
            meta = self.snapshot_store.get_collection_meta(name)
            if meta is None:
                return
            meta["total_documents"] = stats.total_documents
            meta["vocabulary_size"] = stats.total_terms
            meta["storage_bytes"] = stats.index_size_bytes
            meta["last_accessed_at"] = datetime.now(timezone.utc).isoformat()
            self.snapshot_store.upsert_collection_meta(meta)

    def get_index(self, name: str) -> InMemoryInvertedIndex:
        self.validate_name(name)
        with self._lock:
            if name in self._seed_indices:
                return self._seed_indices[name]

            if name in self._user_indices:
                self._user_indices.move_to_end(name)
                self.snapshot_store.touch_last_accessed(name)
                return self._user_indices[name]

            meta = self.snapshot_store.get_collection_meta(name)
            if meta is None:
                raise CollectionNotFoundError(
                    f"Workspace '{name}' không tồn tại hoặc đã hết hạn sau 14 ngày."
                )

            idx = InMemoryInvertedIndex()
            local_dir = self._workspace_dir(name)
            if self.snapshot_store.download_snapshot(name, local_dir):
                idx.load_from_disk(local_dir)

            self._user_indices[name] = idx
            self._user_indices.move_to_end(name)
            self._evict_if_needed()
            self.snapshot_store.touch_last_accessed(name)
            return idx

    def ingest_documents(self, name: str, requests: List[UpsertRequest]) -> int:
        self.validate_name(name)
        if name in SEED_COLLECTIONS:
            raise ReadOnlyCollectionError(f"Collection '{name}' ở chế độ chỉ đọc.")

        with self._lock:
            idx = self.get_index(name)
            existing_ids = set(idx.documents.keys())
            incoming_ids = {r.doc_id for r in requests}
            projected_total = len(existing_ids | incoming_ids)
            if projected_total > self.max_user_documents:
                raise DocumentLimitExceededError(
                    f"Vượt giới hạn {self.max_user_documents} tài liệu mỗi workspace "
                    f"(hiện có {len(existing_ids)}, sau khi nạp sẽ là {projected_total})."
                )

            local_dir = self._workspace_dir(name)
            count = process_and_ingest(requests, index=idx, storage_dir=local_dir)
            storage_bytes = self.snapshot_store.upload_snapshot(name, local_dir)
            self.update_stats(
                name,
                CollectionStats(
                    total_documents=idx.get_total_documents(),
                    total_terms=len(idx.get_vocabulary()),
                    index_size_bytes=storage_bytes,
                ),
            )
            return count

    def clear_collection(self, name: str) -> None:
        self.validate_name(name)
        if name in SEED_COLLECTIONS:
            raise ReadOnlyCollectionError(f"Collection '{name}' ở chế độ chỉ đọc.")

        with self._lock:
            idx = self.get_index(name)
            idx.clear()
            self.vectorizer_cache.invalidate_collection(name)

            local_dir = self._workspace_dir(name)
            if os.path.exists(local_dir):
                shutil.rmtree(local_dir, ignore_errors=True)

            self.snapshot_store.delete_snapshot(name)
            self.update_stats(
                name,
                CollectionStats(total_documents=0, total_terms=0, index_size_bytes=0),
            )

    def delete_collection(self, name: str) -> bool:
        self.validate_name(name)
        if name in SEED_COLLECTIONS:
            raise ReadOnlyCollectionError(f"Collection '{name}' ở chế độ chỉ đọc.")

        with self._lock:
            if name not in self._user_indices and self.snapshot_store.get_collection_meta(name) is None:
                raise CollectionNotFoundError(f"Workspace '{name}' không tồn tại.")

            idx = self._user_indices.pop(name, None)
            if idx is not None:
                idx.close()
            self.vectorizer_cache.invalidate_collection(name)

            local_dir = self._workspace_dir(name)
            if os.path.exists(local_dir):
                shutil.rmtree(local_dir, ignore_errors=True)

            self.snapshot_store.delete_snapshot(name)
            self.snapshot_store.delete_collection_meta(name)
            return True

    def cleanup_expired_workspaces(self, ttl_days: int = 14) -> List[str]:
        expired = self.snapshot_store.list_expired_workspaces(ttl_days=ttl_days)
        deleted: List[str] = []
        for name in expired:
            try:
                self.delete_collection(name)
                deleted.append(name)
            except CollectionNotFoundError:
                continue
        return deleted

    def health_status(self) -> Dict[str, Any]:
        supabase_ok = self.snapshot_store.ping()
        with self._lock:
            return {
                "status": "ok" if supabase_ok else "degraded",
                "supabase_connected": supabase_ok,
                "seed_collections": sorted(self._seed_indices.keys()),
                "active_user_workspaces": len(self._user_indices),
            }

    def close_all(self) -> None:
        with self._lock:
            for idx in self._seed_indices.values():
                idx.close()
            for idx in self._user_indices.values():
                idx.close()
            self._user_indices.clear()
            self.vectorizer_cache.clear_all()
```

- [ ] **Step 4: Chạy test để xác nhận vượt qua**

Run: `pytest tests/test_collection_manager.py -v`
Expected: `3 passed`.

- [ ] **Step 5: Commit**

```bash
git add core/contracts.py core/storage/collection_manager.py tests/test_collection_manager.py
git commit -m "feat(storage): trien khai CollectionManager voi seed readonly, LRU va TTL 14 ngay"
```

---

### Task 5: Cập nhật toàn bộ FastAPI routers, `core/runtime.py` và `main.py` (`/health`, `/maintenance/cleanup`, giới hạn 5 MB)

**Files:**
- Create: `core/runtime.py`
- Create: `routers/collection_api.py`
- Modify: `routers/ingestion_api.py:1-52`
- Modify: `routers/search_api.py:1-109`
- Modify: `routers/smart_api.py:1-61`
- Modify: `main.py:1-43`
- Test: `tests/test_api_cloud.py`

**Interfaces:**
- Consumes: `CollectionManager`, `VectorizerCache`, `create_snapshot_store_from_env`, `core.storage.errors.*`, `core.contracts.*`
- Produces:
  - `core.runtime.{AppRuntime,get_runtime,init_runtime,reset_runtime}`
  - Các API đầy đủ đúng theo bảng hợp đồng trong spec mục 3.2 và 3.4:
    - `GET /collections`, `POST /collections`, `GET /collections/{name}`, `DELETE /collections/{name}`
    - `POST /ingestion/collections/{name}/bulk` (giới hạn 5 MB → `413`), `DELETE /ingestion/collections/{name}/clear`
    - `POST /ingestion/bulk`, `DELETE /ingestion/clear` (tương thích ngược trả `403`)
    - `GET /search/collections/{name}`, `/documents/{doc_id}`, `/debug/stats`, `/debug/postings/{term}` + giữ `GET /search/debug/*` trỏ về `vietnam_tourism`
    - `POST /smart/search` (nhận `collection_name`)
    - `GET /health`, `POST /maintenance/cleanup` (header `X-Maintenance-Token`)

- [ ] **Step 1: Viết bộ API test end-to-end thất bại**

Tạo `tests/test_api_cloud.py`:

```python
from pathlib import Path
from fastapi.testclient import TestClient

from core.contracts import UpsertRequest
from core.ingestion.indexer import InMemoryInvertedIndex
from core.ingestion.pipeline import process_and_ingest
from core.runtime import init_runtime, reset_runtime
from core.storage.snapshot_store import LocalSnapshotStore
from main import app


def _setup_test_runtime(tmp_path: Path, monkeypatch, ping_ok: bool = True) -> None:
    seed_root = tmp_path / "seed_storage"
    for name, text in (
        ("vietnam_tourism", "vinh ha long quang ninh dep"),
        ("shopee_reviews", "san pham chat luong giao nhanh"),
    ):
        d = seed_root / name
        d.mkdir(parents=True, exist_ok=True)
        idx = InMemoryInvertedIndex()
        try:
            process_and_ingest([UpsertRequest(doc_id="0", content=text)], index=idx, storage_dir=str(d))
        finally:
            idx.close()

    store = LocalSnapshotStore(str(tmp_path / "remote"))
    if not ping_ok:
        monkeypatch.setattr(store, "ping", lambda timeout_sec=5.0: False)

    monkeypatch.setenv("MAINTENANCE_TOKEN", "secret-token-123")
    init_runtime(
        snapshot_store=store,
        storage_root=str(tmp_path / "runtime_storage"),
        seed_root=str(seed_root),
    )


def test_collections_ingestion_search_smart_and_limits(tmp_path: Path, monkeypatch):
    _setup_test_runtime(tmp_path, monkeypatch)
    try:
        client = TestClient(app)

        # 1. Health & seed list
        res = client.get("/health")
        assert res.status_code == 200
        assert res.json()["status"] == "ok"

        res = client.get("/collections")
        assert res.status_code == 200
        names = [c["name"] for c in res.json()["collections"]]
        assert sorted(names) == ["shopee_reviews", "vietnam_tourism"]

        # 2. Chặn ghi vào seed READONLY và route cũ
        assert client.post(
            "/ingestion/collections/vietnam_tourism/bulk",
            json=[{"doc_id": "1", "content": "hack"}],
        ).status_code == 403
        assert client.post("/ingestion/bulk", json=[{"doc_id": "1", "content": "old"}]).status_code == 403

        # 3. Tạo workspace mới, search khi rỗng không lỗi
        res = client.post("/collections")
        assert res.status_code == 201
        ws_name = res.json()["name"]
        assert ws_name.startswith("ws-")

        empty_search = client.post("/smart/search", json={"query": "hello", "collection_name": ws_name})
        assert empty_search.status_code == 200
        assert empty_search.json()["total_found"] == 0

        # 4. Nạp dữ liệu vào workspace riêng và tìm kiếm
        res = client.post(
            f"/ingestion/collections/{ws_name}/bulk",
            json=[{"doc_id": "1", "content": "tim kiem thong tin bang vector thua"}],
        )
        assert res.status_code == 200
        assert res.json()["success_count"] == 1

        res = client.post(
            "/smart/search",
            json={"query": "vector thua", "collection_name": ws_name, "ranker": "bm25"},
        )
        assert res.status_code == 200
        assert res.json()["total_found"] == 1

        # 5. Chặn payload vượt 5 MB (413)
        oversized = [{"doc_id": "2", "content": "a" * (5 * 1024 * 1024 + 100)}]
        res = client.post(f"/ingestion/collections/{ws_name}/bulk", json=oversized)
        assert res.status_code == 413

        # 6. Maintenance cleanup kiểm tra token
        assert client.post("/maintenance/cleanup").status_code == 403
        res = client.post("/maintenance/cleanup", headers={"X-Maintenance-Token": "secret-token-123"})
        assert res.status_code == 200
        assert res.json()["deleted_count"] == 0
    finally:
        reset_runtime()


def test_health_degraded_still_serves_seed_collections(tmp_path: Path, monkeypatch):
    _setup_test_runtime(tmp_path, monkeypatch, ping_ok=False)
    try:
        client = TestClient(app)
        res = client.get("/health")
        assert res.status_code == 200
        assert res.json()["status"] == "degraded"
        assert res.json()["supabase_connected"] is False

        search_res = client.get("/search/collections/vietnam_tourism", params={"q": "ha long"})
        assert search_res.status_code == 200
        assert search_res.json()["total_found"] == 1
    finally:
        reset_runtime()
```

- [ ] **Step 2: Chạy test để xác nhận thất bại**

Run: `pytest tests/test_api_cloud.py -v`
Expected: FAIL với `ModuleNotFoundError: No module named 'core.runtime'`.

- [ ] **Step 3: Tạo `core/runtime.py`, `routers/collection_api.py` và cập nhật `routers/ingestion_api.py`, `routers/search_api.py`, `routers/smart_api.py`, `main.py`**

Tạo `core/runtime.py`:

```python
from dataclasses import dataclass
import os
from typing import Optional

from core.search.vectorizer_cache import VectorizerCache
from core.storage.collection_manager import CollectionManager
from core.storage.snapshot_store import BaseSnapshotStore, create_snapshot_store_from_env


@dataclass
class AppRuntime:
    snapshot_store: BaseSnapshotStore
    vectorizer_cache: VectorizerCache
    collection_manager: CollectionManager


_runtime: Optional[AppRuntime] = None


def init_runtime(
    snapshot_store: Optional[BaseSnapshotStore] = None,
    storage_root: Optional[str] = None,
    seed_root: Optional[str] = None,
) -> AppRuntime:
    global _runtime
    if _runtime is not None:
        _runtime.collection_manager.close_all()

    resolved_storage = storage_root or os.getenv("STORAGE_ROOT", "storage")
    resolved_seed = seed_root or os.getenv("SEED_STORAGE_ROOT", "seed_storage")
    store = snapshot_store or create_snapshot_store_from_env(
        local_dir=os.path.join(resolved_storage, "_local_store")
    )
    cache = VectorizerCache()
    manager = CollectionManager(
        snapshot_store=store,
        vectorizer_cache=cache,
        storage_root=resolved_storage,
        seed_root=resolved_seed,
    )
    manager.initialize_seeds()
    _runtime = AppRuntime(
        snapshot_store=store,
        vectorizer_cache=cache,
        collection_manager=manager,
    )
    return _runtime


def get_runtime() -> AppRuntime:
    if _runtime is None:
        return init_runtime()
    return _runtime


def reset_runtime() -> None:
    global _runtime
    if _runtime is not None:
        _runtime.collection_manager.close_all()
        _runtime = None
```

Tạo `routers/collection_api.py`:

```python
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
```

Cập nhật `routers/ingestion_api.py`:

```python
import json
import time
from typing import List
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, TypeAdapter, ValidationError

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
    success_count: int
    execution_time_ms: float
    message: str


@router.post("/collections/{name}/bulk", response_model=IngestionResponse)
async def bulk_ingest_collection(name: str, request: Request):
    start_time = time.time()

    content_length = request.headers.get("content-length")
    if content_length and int(content_length) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Dung lượng nạp vượt giới hạn 5 MB mỗi lần.")

    raw_body = await request.body()
    if len(raw_body) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Dung lượng nạp vượt giới hạn 5 MB mỗi lần.")

    try:
        parsed_json = json.loads(raw_body)
        documents = _UPSERT_LIST_ADAPTER.validate_python(parsed_json)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail=f"Dữ liệu JSON không hợp lệ: {exc}") from exc

    runtime = get_runtime()
    try:
        success_count = runtime.collection_manager.ingest_documents(name, documents)
    except InvalidCollectionNameError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ReadOnlyCollectionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except CollectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DocumentLimitExceededError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except StorageUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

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
    except InvalidCollectionNameError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ReadOnlyCollectionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except CollectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StorageUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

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
```

Cập nhật `routers/search_api.py`:

```python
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
    _, index = _resolve_index(name)
    doc = index.documents.get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found")
    return {"doc_id": doc.doc_id, "content": doc.content, "metadata": doc.metadata}


@router.get("/collections/{name}/debug/stats")
def get_collection_stats(name: str) -> Dict[str, Any]:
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
    return get_collection_stats(DEFAULT_COLLECTION)


@router.get("/debug/postings/{term}")
def get_legacy_term_postings(term: str) -> Dict[str, Any]:
    return get_collection_term_postings(DEFAULT_COLLECTION, term)
```

Cập nhật `routers/smart_api.py`:

```python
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
```

Cập nhật `main.py`:

```python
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
```

- [ ] **Step 4: Chạy toàn bộ test để xác nhận vượt qua**

Run: `pytest tests/test_api_cloud.py tests/test_indexer_persistence.py tests/test_vectorizer_cache.py tests/test_snapshot_store.py tests/test_collection_manager.py -v`
Expected: Tất cả đều PASS.

- [ ] **Step 5: Commit**

```bash
git add core/runtime.py routers/collection_api.py routers/ingestion_api.py routers/search_api.py routers/smart_api.py main.py tests/test_api_cloud.py
git commit -m "feat(api): ho tro da collection, cache vectorizer, healthcheck va cleanup"
```

---

### Task 6: Script chuẩn bị `seed_data/`, dựng `seed_storage/` kích hoạt VByte và benchmark số liệu thực

**Files:**
- Create: `scripts/prepare_seed_data.py`
- Create: `scripts/build_seed_snapshots.py`
- Create: `scripts/benchmark_cloud_upgrade.py`
- Modify: `.gitignore:29-34`
- Test: `tests/test_seed_builder.py`

**Interfaces:**
- Consumes: `tests/data/train_vietnam_tourism.json`, `tests/data/shopee_reviews_dataset.jsonl`, `core.ingestion.pipeline.process_and_ingest`, `core.ingestion.indexer.InMemoryInvertedIndex`, `core.search.vectorizer_cache.VectorizerCache`
- Produces:
  - `seed_data/train_vietnam_tourism.json.gz`, `seed_data/shopee_reviews_dataset.jsonl.gz`
  - `scripts.build_seed_snapshots.{load_tourism_requests,load_shopee_requests,build_all_seeds}`
  - Snapshot sẵn sàng tại `seed_storage/vietnam_tourism/` (1.386 đoạn văn) và `seed_storage/shopee_reviews/` (9.599 đánh giá) với `doc_id` số kích hoạt nén VByte + Gap Encoding

- [ ] **Step 1: Viết test thất bại xác minh bộ dựng seed sinh `doc_id` số và kích hoạt thực sự `doc_ids_bytes` (VByte)**

Tạo `tests/test_seed_builder.py`:

```python
import gzip
import json
import pickle
from pathlib import Path

from scripts.build_seed_snapshots import build_all_seeds


def test_build_all_seeds_generates_numeric_doc_ids_and_vbyte_compressed_postings(tmp_path: Path):
    seed_data = tmp_path / "seed_data"
    seed_data.mkdir()

    tourism = {
        "data": [
            {
                "title": "Vịnh Hạ Long",
                "paragraphs": [
                    {"context": "Vịnh Hạ Long là di sản thiên nhiên thế giới.", "qas": []},
                    {"context": "Du lịch vịnh Hạ Long thu hút khách quốc tế.", "qas": []},
                ],
            }
        ]
    }
    with gzip.open(seed_data / "train_vietnam_tourism.json.gz", "wt", encoding="utf-8") as f:
        json.dump(tourism, f, ensure_ascii=False)

    shopee_rows = [
        {"id": "101", "review": "Giao hàng nhanh đóng gói đẹp", "rating": 5, "label": "positive"},
        {"id": "102", "review": "Giao hàng hơi chậm nhưng hàng đẹp", "rating": 4, "label": "positive"},
    ]
    with gzip.open(seed_data / "shopee_reviews_dataset.jsonl.gz", "wt", encoding="utf-8") as f:
        for row in shopee_rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    out_dir = tmp_path / "seed_storage"
    summary = build_all_seeds(seed_data_dir=str(seed_data), output_dir=str(out_dir))

    assert summary["vietnam_tourism"]["total_documents"] == 2
    assert summary["shopee_reviews"]["total_documents"] == 2

    # Xác minh thực sự có nén VByte trong postings.bin
    with open(out_dir / "shopee_reviews" / "index.pkl", "rb") as f:
        meta = pickle.load(f)
    entry = meta["dictionary"]["giao"]
    with open(out_dir / "shopee_reviews" / "postings.bin", "rb") as pf:
        pf.seek(entry.offset)
        payload = pickle.loads(pf.read(entry.length))
    assert payload["doc_ids_bytes"] is not None
    assert payload["uncompressed_doc_ids"] == []
```

- [ ] **Step 2: Chạy test để xác nhận thất bại**

Run: `pytest tests/test_seed_builder.py -v`
Expected: FAIL với `ModuleNotFoundError: No module named 'scripts'`.

- [ ] **Step 3: Tạo `scripts/prepare_seed_data.py`, `scripts/build_seed_snapshots.py`, `scripts/benchmark_cloud_upgrade.py` và cập nhật `.gitignore`**

Tạo `scripts/prepare_seed_data.py`:

```python
import gzip
from pathlib import Path
import shutil


def compress_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as f_in, gzip.open(dst, "wb", compresslevel=9) as f_out:
        shutil.copyfileobj(f_in, f_out)
    print(f"Đã nén {src.name}: {src.stat().st_size:,} B -> {dst.stat().st_size:,} B")


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    compress_file(
        root / "tests" / "data" / "train_vietnam_tourism.json",
        root / "seed_data" / "train_vietnam_tourism.json.gz",
    )
    compress_file(
        root / "tests" / "data" / "shopee_reviews_dataset.jsonl",
        root / "seed_data" / "shopee_reviews_dataset.jsonl.gz",
    )
```

Tạo `scripts/build_seed_snapshots.py`:

```python
import gzip
import json
import os
from pathlib import Path
import sys
from typing import Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.contracts import UpsertRequest
from core.ingestion.indexer import InMemoryInvertedIndex
from core.ingestion.pipeline import process_and_ingest


def load_tourism_requests(gz_path: Path) -> List[UpsertRequest]:
    with gzip.open(gz_path, "rt", encoding="utf-8") as f:
        articles = json.load(f)["data"]
    requests: List[UpsertRequest] = []
    idx = 0
    for article in articles:
        title = article.get("title", "")
        for para in article.get("paragraphs", []):
            context = para.get("context", "").strip()
            if not context:
                continue
            requests.append(
                UpsertRequest(doc_id=str(idx), content=context, metadata={"title": title})
            )
            idx += 1
    return requests


def load_shopee_requests(gz_path: Path) -> List[UpsertRequest]:
    requests: List[UpsertRequest] = []
    with gzip.open(gz_path, "rt", encoding="utf-8") as f:
        for idx, line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            content = str(item.get("review", "")).strip()
            if not content:
                continue
            requests.append(
                UpsertRequest(
                    doc_id=str(idx),
                    content=content,
                    metadata={
                        "original_id": item.get("id"),
                        "rating": item.get("rating"),
                        "label": item.get("label"),
                    },
                )
            )
    return requests


def build_all_seeds(
    seed_data_dir: str = "seed_data",
    output_dir: str = "seed_storage",
) -> Dict[str, Dict[str, int]]:
    data_root = Path(seed_data_dir)
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    datasets = {
        "vietnam_tourism": load_tourism_requests(data_root / "train_vietnam_tourism.json.gz"),
        "shopee_reviews": load_shopee_requests(data_root / "shopee_reviews_dataset.jsonl.gz"),
    }

    summary: Dict[str, Dict[str, int]] = {}
    for name, requests in datasets.items():
        target = out_root / name
        idx = InMemoryInvertedIndex()
        try:
            process_and_ingest(requests, index=idx, storage_dir=str(target))
            summary[name] = {
                "total_documents": idx.get_total_documents(),
                "vocabulary_size": len(idx.get_vocabulary()),
                "index_pkl_bytes": os.path.getsize(target / "index.pkl"),
                "postings_bin_bytes": os.path.getsize(target / "postings.bin"),
            }
        finally:
            idx.close()
    return summary


if __name__ == "__main__":
    report = build_all_seeds()
    for name, stats in report.items():
        print(
            f"[Seed] {name}: {stats['total_documents']} docs | "
            f"{stats['vocabulary_size']} terms | "
            f"index.pkl={stats['index_pkl_bytes'] / 1024 / 1024:.2f} MB | "
            f"postings.bin={stats['postings_bin_bytes'] / 1024 / 1024:.2f} MB"
        )
```

Tạo `scripts/benchmark_cloud_upgrade.py`:

```python
from pathlib import Path
import pickle
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.ingestion.indexer import InMemoryInvertedIndex
from core.search.ranker import search as ranker_search
from core.search.utils import tokenize
from core.search.vectorizer import get_vectorizer
from core.search.vectorizer_cache import VectorizerCache


def measure_vbyte_doc_id_savings(seed_dir: Path) -> None:
    with open(seed_dir / "index.pkl", "rb") as f:
        meta = pickle.load(f)
    raw_int32_bytes = 0
    vbyte_bytes = 0
    with open(seed_dir / "postings.bin", "rb") as pf:
        for entry in meta["dictionary"].values():
            pf.seek(entry.offset)
            payload = pickle.loads(pf.read(entry.length))
            if payload.get("doc_ids_bytes") is not None:
                raw_int32_bytes += payload["df"] * 4
                vbyte_bytes += len(payload["doc_ids_bytes"])
    saving_pct = (1 - vbyte_bytes / raw_int32_bytes) * 100 if raw_int32_bytes else 0.0
    print(f"VByte doc_id size: {raw_int32_bytes:,} B -> {vbyte_bytes:,} B (giảm {saving_pct:.1f}%)")


def measure_cache_speedup(seed_dir: Path, algo: str = "bm25", runs: int = 20) -> None:
    idx = InMemoryInvertedIndex()
    idx.load_from_disk(str(seed_dir))
    queries = [tokenize(q) for q in ["giao hang nhanh", "dong goi dep", "san pham chat luong", "giao hang cham"]]

    try:
        # Không cache (hành vi cũ)
        t0 = time.perf_counter()
        for i in range(runs):
            vec = get_vectorizer(algo)
            vec.build_vectors(idx)
            ranker_search(vec, queries[i % len(queries)], top_k=10)
        uncached_ms = (time.perf_counter() - t0) * 1000 / runs

        # Có VectorizerCache (làm ấm 1 lần)
        cache = VectorizerCache()
        cache.get_or_build("shopee_reviews", algo, idx)
        t1 = time.perf_counter()
        for i in range(runs):
            vec = cache.get_or_build("shopee_reviews", algo, idx)
            ranker_search(vec, queries[i % len(queries)], top_k=10)
        cached_ms = (time.perf_counter() - t1) * 1000 / runs

        speedup = uncached_ms / cached_ms if cached_ms > 0 else 0.0
        print(f"Latency ({algo}, {idx.get_total_documents()} docs): {uncached_ms:.2f} ms -> {cached_ms:.2f} ms ({speedup:.1f}x nhanh hơn)")
    finally:
        idx.close()


if __name__ == "__main__":
    shopee_dir = Path("seed_storage/shopee_reviews")
    measure_vbyte_doc_id_savings(shopee_dir)
    for algorithm in ("manual", "bm25"):
        measure_cache_speedup(shopee_dir, algo=algorithm)
```

Cập nhật `.gitignore` (thêm cuối khối `# Data files`):

```gitignore
# Data files (Explicitly requested to ignore)
*.pkl
*.json
data/
storage/
seed_storage/
!seed_data/*.gz
```

- [ ] **Step 4: Chạy test, nén dữ liệu mẫu, dựng `seed_storage/` và chạy benchmark**

Run:
```bash
pytest tests/test_seed_builder.py -v
python scripts/prepare_seed_data.py
python scripts/build_seed_snapshots.py
python scripts/benchmark_cloud_upgrade.py
```
Expected: `1 passed`; `seed_data/*.gz` được tạo; `seed_storage/vietnam_tourism/` (1.386 docs) và `seed_storage/shopee_reviews/` (9.599 docs) được sinh đầy đủ; in ra phần trăm giảm dung lượng VByte và độ tăng tốc thực tế của `VectorizerCache`.

- [ ] **Step 5: Commit**

```bash
git add scripts/prepare_seed_data.py scripts/build_seed_snapshots.py scripts/benchmark_cloud_upgrade.py seed_data/ .gitignore tests/test_seed_builder.py
git commit -m "feat(seed): them script nen du lieu mau, dung seed snapshot kich hoat VByte va benchmark"
```

---

### Task 7: Tách tệp phụ thuộc, xây dựng `ui_client.py` và nâng cấp giao diện Streamlit (`demo_ui.py`)

**Files:**
- Create: `ui_client.py`
- Create: `.streamlit/config.toml`
- Create: `requirements-backend.txt`
- Create: `requirements-dev.txt`
- Modify: `requirements.txt:1-10`
- Modify: `demo_ui.py:1-335`
- Test: `tests/test_ui_client.py`

**Interfaces:**
- Consumes: toàn bộ API của Task 5 (`GET/POST /collections`, `GET/DELETE /collections/{name}`, `POST /ingestion/collections/{name}/bulk`, `DELETE /ingestion/collections/{name}/clear`, `POST /smart/search`, `GET /search/collections/{name}/debug/*`)
- Produces:
  - `ui_client.{resolve_api_url,validate_upload_bytes,TNKVClient,TNKVClientError,REQUEST_TIMEOUT}`
  - Giao diện `demo_ui.py` có sidebar chọn 2 collection mẫu / tạo hoặc mở workspace `ws-*`, khóa ghi trên `READONLY`, xử lý cold start 60 giây.

- [ ] **Step 1: Viết bài test thất bại cho `ui_client.py`**

Tạo `tests/test_ui_client.py`:

```python
import pytest
import requests

from ui_client import MAX_UPLOAD_BYTES, TNKVClient, TNKVClientError, resolve_api_url, validate_upload_bytes


def test_resolve_api_url_priority(monkeypatch):
    monkeypatch.setenv("API_URL", "https://env.hf.space/")
    assert resolve_api_url(secrets={"API_URL": "https://secret.hf.space/"}) == "https://secret.hf.space"
    assert resolve_api_url(secrets={}) == "https://env.hf.space"
    monkeypatch.delenv("API_URL", raising=False)
    assert resolve_api_url(secrets={}) == "http://localhost:8000"


def test_validate_upload_bytes_rejects_oversized_file():
    validate_upload_bytes(b"a" * 1024)
    with pytest.raises(TNKVClientError, match="5 MB"):
        validate_upload_bytes(b"a" * (MAX_UPLOAD_BYTES + 1))


def test_client_formats_cold_start_timeout_message(monkeypatch):
    def fake_request(*args, **kwargs):
        raise requests.exceptions.Timeout("read timed out")

    monkeypatch.setattr(requests, "request", fake_request)
    client = TNKVClient("https://demo.hf.space")
    with pytest.raises(TNKVClientError, match="khởi động lại"):
        client.list_collections()
```

- [ ] **Step 2: Chạy test để xác nhận thất bại**

Run: `pytest tests/test_ui_client.py -v`
Expected: FAIL với `ModuleNotFoundError: No module named 'ui_client'`.

- [ ] **Step 3: Tạo `ui_client.py`, `.streamlit/config.toml`, 3 tệp `requirements*.txt` và cập nhật `demo_ui.py`**

Tạo `ui_client.py`:

```python
import os
from typing import Any, Dict, List, Mapping, Optional
import requests

REQUEST_TIMEOUT = 60
MAX_UPLOAD_BYTES = 5 * 1024 * 1024


class TNKVClientError(Exception):
    """Lỗi thân thiện hiển thị trực tiếp lên Streamlit UI."""


def resolve_api_url(secrets: Optional[Mapping[str, Any]] = None) -> str:
    if secrets and secrets.get("API_URL"):
        return str(secrets["API_URL"]).rstrip("/")
    env_url = os.getenv("API_URL")
    if env_url:
        return env_url.rstrip("/")
    return "http://localhost:8000"


def validate_upload_bytes(raw_bytes: bytes) -> None:
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        mb = len(raw_bytes) / (1024 * 1024)
        raise TNKVClientError(f"Tệp tải lên nặng {mb:.2f} MB, vượt giới hạn 5 MB mỗi lần nạp.")


class TNKVClient:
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
```

Tạo `.streamlit/config.toml`:

```toml
[server]
maxUploadSize = 5
headless = true

[theme]
base = "dark"
primaryColor = "#8b5cf6"
```

Cập nhật 3 tệp phụ thuộc:

`requirements.txt` (cho Streamlit Community Cloud):
```text
streamlit>=1.32.0
requests>=2.31.0
```

`requirements-backend.txt` (cho HF Spaces Docker & backend):
```text
fastapi>=0.100.0
uvicorn>=0.23.0
pydantic>=2.0.0
scikit-learn>=1.3.0
scipy>=1.11.0
pyvi>=0.1.1
nltk>=3.8.1
numpy>=1.25.0
supabase>=2.0.0
```

`requirements-dev.txt` (cho local dev & kiểm thử):
```text
-r requirements.txt
-r requirements-backend.txt
pytest>=8.0.0
httpx>=0.27.0
```

Cập nhật `demo_ui.py` sử dụng `ui_client.py` và sidebar đa collection:

```python
import json
import streamlit as st

from ui_client import TNKVClient, TNKVClientError, resolve_api_url, validate_upload_bytes

st.set_page_config(page_title="TNKV-DB Smart Search", page_icon="🔍", layout="wide")


def _get_secrets_safe():
    try:
        return dict(st.secrets)
    except Exception:
        return {}


API_URL = resolve_api_url(_get_secrets_safe())
client = TNKVClient(API_URL)

SEED_LABELS = {
    "vietnam_tourism": "Du lịch Việt Nam (1.386 đoạn văn - Chỉ đọc)",
    "shopee_reviews": "Đánh giá Shopee (9.599 đánh giá - Chỉ đọc)",
}

if "relevant_docs" not in st.session_state:
    st.session_state.relevant_docs = set()
if "active_collection" not in st.session_state:
    st.session_state.active_collection = "vietnam_tourism"
if "active_is_readonly" not in st.session_state:
    st.session_state.active_is_readonly = True
if "workspace_code" not in st.session_state:
    st.session_state.workspace_code = ""


def _switch_collection(name: str, is_readonly: bool) -> None:
    if st.session_state.active_collection != name:
        st.session_state.active_collection = name
        st.session_state.active_is_readonly = is_readonly
        st.session_state.relevant_docs = set()
        st.session_state.pop("search_results", None)


with st.sidebar:
    st.header("Không gian dữ liệu")
    mode = st.radio(
        "Chọn nguồn dữ liệu:",
        options=["vietnam_tourism", "shopee_reviews", "workspace"],
        format_func=lambda k: SEED_LABELS.get(k, "Workspace riêng của bạn"),
    )

    if mode in SEED_LABELS:
        _switch_collection(mode, is_readonly=True)
        st.caption("Chế độ chỉ đọc — dữ liệu mẫu sẵn sàng tìm kiếm ngay.")
    else:
        st.caption("Tạo mã riêng để nạp tối đa 5.000 tài liệu (lưu bền 14 ngày).")
        if st.button("Tạo workspace mới", use_container_width=True):
            try:
                created = client.create_workspace()
                st.session_state.workspace_code = created["name"]
                _switch_collection(created["name"], is_readonly=False)
                st.success(f"Đã tạo workspace: {created['name']}")
            except TNKVClientError as exc:
                st.error(str(exc))

        if st.session_state.workspace_code:
            st.markdown("Mã workspace hiện tại (sao chép để quay lại sau):")
            st.code(st.session_state.workspace_code, language="text")
            _switch_collection(st.session_state.workspace_code, is_readonly=False)

        open_code = st.text_input("Hoặc nhập mã workspace cũ:", placeholder="ws-a1b2c3d4").strip().lower()
        if st.button("Mở lại workspace", use_container_width=True):
            if not open_code:
                st.warning("Vui lòng nhập mã workspace.")
            else:
                try:
                    info = client.get_collection(open_code)
                    st.session_state.workspace_code = info["name"]
                    _switch_collection(info["name"], is_readonly=(info["status"] == "readonly"))
                    st.success(f"Đã mở '{info['name']}' ({info['total_documents']} tài liệu).")
                except TNKVClientError as exc:
                    st.error(str(exc))

st.title("TNKV-DB Smart Search")
badge = "Chỉ đọc (Demo)" if st.session_state.active_is_readonly else "Workspace riêng (Đọc & Ghi)"
st.caption(f"Collection hiện hành: `{st.session_state.active_collection}` • {badge}")

tab_search, tab_ingest, tab_debug = st.tabs(["Tìm kiếm", "Nạp dữ liệu", "Khám phá DB"])

with tab_search:
    col_search, col_settings = st.columns([3, 1])
    with col_search:
        query = st.text_input("Nhập từ khóa tìm kiếm...", placeholder="Ví dụ: vịnh hạ long, giao hàng nhanh...")
    with col_settings:
        ranker_algo = st.selectbox("Thuật toán", options=["BM25", "BM25+", "TF-IDF", "L2-norm TF-IDF"], index=0)
        use_spellcheck = st.checkbox("Tự sửa chính tả", value=True)
        use_rocchio = st.checkbox("Bật Rocchio", value=True)

    def toggle_relevance(doc_id: str) -> None:
        if doc_id in st.session_state.relevant_docs:
            st.session_state.relevant_docs.discard(doc_id)
        else:
            st.session_state.relevant_docs.add(doc_id)

    if st.button("Tìm kiếm ngay", use_container_width=True):
        if not query:
            st.warning("Vui lòng nhập từ khóa.")
        else:
            ranker_map = {"TF-IDF": "manual", "L2-norm TF-IDF": "sklearn", "BM25": "bm25", "BM25+": "bm25+"}
            payload = {
                "collection_name": st.session_state.active_collection,
                "query": query,
                "top_k": 10,
                "ranker": ranker_map[ranker_algo],
                "use_spell_check": use_spellcheck,
                "use_rocchio": use_rocchio,
                "positive_feedback_ids": list(st.session_state.relevant_docs) if use_rocchio else [],
            }
            with st.spinner("Đang tìm kiếm..."):
                try:
                    st.session_state.search_results = client.smart_search(payload)
                    st.session_state.last_query = query
                except TNKVClientError as exc:
                    st.error(str(exc))

    if "search_results" in st.session_state:
        data = st.session_state.search_results
        last_query = st.session_state.get("last_query", "")
        if data.get("corrected_query") and data["corrected_query"] != last_query:
            st.info(f"Đã sửa lỗi chính tả: **{last_query}** → **{data['corrected_query']}**")
        st.success(f"Tìm thấy {data['total_found']} kết quả trong {data['execution_time_ms']} ms.")
        for item in data["results"]:
            snippet_html = item.get("snippet") or item.get("content", "")
            st.markdown(f"**Doc `{item['doc_id']}`** — điểm `{item['score']}`")
            st.markdown(snippet_html, unsafe_allow_html=True)
            if use_rocchio:
                st.checkbox(
                    "Đánh dấu phù hợp (Rocchio)",
                    value=(item["doc_id"] in st.session_state.relevant_docs),
                    key=f"rel_{st.session_state.active_collection}_{item['doc_id']}",
                    on_change=toggle_relevance,
                    args=(item["doc_id"],),
                )
            st.divider()

with tab_ingest:
    if st.session_state.active_is_readonly:
        st.info(
            f"Collection `{st.session_state.active_collection}` đang ở chế độ chỉ đọc để bảo vệ dữ liệu demo. "
            "Hãy tạo workspace riêng ở thanh bên trái (hoặc bấm nút bên dưới) để nạp dữ liệu của bạn."
        )
        if st.button("Tạo workspace riêng ngay", type="primary"):
            try:
                created = client.create_workspace()
                st.session_state.workspace_code = created["name"]
                _switch_collection(created["name"], is_readonly=False)
                st.rerun()
            except TNKVClientError as exc:
                st.error(str(exc))
    else:
        ws = st.session_state.active_collection
        st.subheader(f"Nạp dữ liệu vào workspace `{ws}`")

        st.markdown("##### 1. Nạp thủ công")
        c1, c2 = st.columns([1, 3])
        with c1:
            doc_id = st.text_input("Mã tài liệu (nên dùng số để nén VByte)", placeholder="0")
        with c2:
            doc_content = st.text_area("Nội dung tài liệu")
        if st.button("Nạp tài liệu"):
            if not doc_id or not doc_content:
                st.warning("Vui lòng điền đủ mã và nội dung.")
            else:
                try:
                    res = client.bulk_ingest(ws, [{"doc_id": doc_id, "content": doc_content, "metadata": {}}])
                    st.success(res["message"])
                except TNKVClientError as exc:
                    st.error(str(exc))

        st.divider()
        st.markdown("##### 2. Nạp hàng loạt từ JSON / JSONL (tối đa 5 MB, 5.000 tài liệu)")
        uploaded = st.file_uploader("Chọn tệp (.json, .jsonl)", type=["json", "jsonl"])
        if uploaded is not None:
            raw_bytes = uploaded.getvalue()
            try:
                validate_upload_bytes(raw_bytes)
                text_data = raw_bytes.decode("utf-8")
                if uploaded.name.endswith(".jsonl"):
                    records = [json.loads(line) for line in text_data.splitlines() if line.strip()]
                else:
                    parsed = json.loads(text_data)
                    records = parsed if isinstance(parsed, list) else [parsed]

                if not records or not isinstance(records[0], dict):
                    st.error("Tệp cần chứa danh sách các đối tượng JSON.")
                else:
                    keys = list(records[0].keys())
                    id_options = ["-- Tự động sinh ID số (0, 1, 2...) --"] + keys
                    col_id, col_content = st.columns(2)
                    with col_id:
                        selected_id = st.selectbox("Cột Doc ID:", options=id_options, index=0)
                    with col_content:
                        selected_content = st.selectbox("Cột Nội dung:", options=keys, index=0)

                    if st.button("Nạp toàn bộ tệp", type="primary"):
                        payload = []
                        for i, row in enumerate(records):
                            d_id = str(i) if selected_id.startswith("--") else str(row.get(selected_id, i))
                            payload.append(
                                {
                                    "doc_id": d_id,
                                    "content": str(row.get(selected_content, "")),
                                    "metadata": {k: v for k, v in row.items() if k != selected_content},
                                }
                            )
                        with st.spinner("Đang lập chỉ mục và đồng bộ Supabase..."):
                            res = client.bulk_ingest(ws, payload)
                            st.success(res["message"])
            except TNKVClientError as exc:
                st.error(str(exc))
            except Exception as exc:
                st.error(f"Lỗi đọc tệp: {exc}")

        st.divider()
        st.markdown("##### 3. Xóa dữ liệu workspace")
        if st.button("Xóa sạch dữ liệu workspace này", type="secondary"):
            try:
                res = client.clear_collection(ws)
                st.session_state.relevant_docs.clear()
                st.success(res["message"])
            except TNKVClientError as exc:
                st.error(str(exc))

with tab_debug:
    st.subheader(f"Khám phá Inverted Index — `{st.session_state.active_collection}`")
    try:
        stats = client.get_debug_stats(st.session_state.active_collection)
        c1, c2 = st.columns(2)
        c1.metric("Tổng số tài liệu", stats["total_documents"])
        c2.metric("Kích thước từ vựng", stats["vocabulary_size"])
        with st.expander("Xem 50 từ vựng đầu tiên"):
            st.write(stats["vocabulary_sample"])
    except TNKVClientError as exc:
        st.warning(str(exc))

    st.divider()
    debug_term = st.text_input("Tra cứu Postings List theo từ khóa:")
    if st.button("Tra cứu Postings"):
        if not debug_term:
            st.warning("Vui lòng nhập từ khóa.")
        else:
            try:
                data = client.get_term_postings(st.session_state.active_collection, debug_term)
                st.success(f"Tìm thấy {data['document_frequency']} tài liệu chứa '{data['term']}'.")
                if data.get("disk_storage"):
                    st.code(
                        f"Offset: {data['disk_storage']['offset']} bytes\n"
                        f"Length: {data['disk_storage']['length_bytes']} bytes",
                        language="yaml",
                    )
                st.json(data["postings"][:50])
            except TNKVClientError as exc:
                st.error(str(exc))
```

- [ ] **Step 4: Chạy test để xác nhận vượt qua**

Run: `pytest tests/test_ui_client.py -v`
Expected: `3 passed`.

- [ ] **Step 5: Commit**

```bash
git add ui_client.py demo_ui.py .streamlit/config.toml requirements.txt requirements-backend.txt requirements-dev.txt tests/test_ui_client.py
git commit -m "feat(ui): nang cap Streamlit da collection, xu ly cold start va tach requirements"
```

---

### Task 8: Đóng gói Hugging Face Spaces Docker, tài liệu deploy và GitHub Actions Keep-alive

**Files:**
- Create: `Dockerfile`
- Create: `.dockerignore`
- Create: `docs/deploy/HF_SPACE_README.md`
- Create: `.github/workflows/keepalive.yml`
- Test: Kiểm thử cấu hình workflow/Dockerfile tự động qua `tests/test_deploy_configs.py` + kiểm thử Docker build/run local

**Interfaces:**
- Consumes: `requirements-backend.txt`, `scripts/build_seed_snapshots.py`, `seed_data/*.gz`, `main:app`, `GET /health`, `POST /maintenance/cleanup`
- Produces:
  - Docker image chạy cổng `7860` dưới UID `1000` có sẵn `/app/seed_storage/{vietnam_tourism,shopee_reviews}`
  - Workflow `.github/workflows/keepalive.yml` chạy mỗi 24 giờ (`0 3 * * *`)
  - Hướng dẫn metadata HF Space `docs/deploy/HF_SPACE_README.md`

- [ ] **Step 1: Viết bài test cấu hình deploy thất bại (kiểm tra cổng 7860, UID 1000, lịch cron hợp lệ)**

Tạo `tests/test_deploy_configs.py`:

```python
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parent.parent


def test_dockerfile_uses_uid_1000_port_7860_and_builds_seeds():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "useradd -m -u 1000 user" in dockerfile
    assert "USER user" in dockerfile
    assert "--port" in dockerfile and "7860" in dockerfile
    assert "build_seed_snapshots.py" in dockerfile


def test_keepalive_workflow_has_valid_24h_cron_and_endpoints():
    workflow = (ROOT / ".github" / "workflows" / "keepalive.yml").read_text(encoding="utf-8")
    assert 'cron: "0 3 * * *"' in workflow
    assert "/health" in workflow
    assert "/maintenance/cleanup" in workflow
    assert "X-Maintenance-Token" in workflow


def test_hf_space_readme_has_required_yaml_frontmatter():
    content = (ROOT / "docs" / "deploy" / "HF_SPACE_README.md").read_text(encoding="utf-8")
    assert re.search(r"sdk:\s*docker", content)
    assert re.search(r"app_port:\s*7860", content)
```

- [ ] **Step 2: Chạy test để xác nhận thất bại**

Run: `pytest tests/test_deploy_configs.py -v`
Expected: FAIL với `FileNotFoundError` cho `Dockerfile`.

- [ ] **Step 3: Tạo `Dockerfile`, `.dockerignore`, `docs/deploy/HF_SPACE_README.md` và `.github/workflows/keepalive.yml`**

Tạo `Dockerfile`:

```dockerfile
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STORAGE_ROOT=/app/storage \
    SEED_STORAGE_ROOT=/app/seed_storage

RUN useradd -m -u 1000 user

WORKDIR /app

COPY requirements-backend.txt /app/requirements-backend.txt
RUN pip install --no-cache-dir -r /app/requirements-backend.txt

COPY main.py /app/main.py
COPY core /app/core
COPY routers /app/routers
COPY scripts /app/scripts
COPY seed_data /app/seed_data

RUN mkdir -p /app/storage /app/seed_storage && \
    chown -R user:user /app

USER user

RUN python /app/scripts/build_seed_snapshots.py

EXPOSE 7860

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "7860"]
```

Tạo `.dockerignore`:

```text
.git
.github
.venv
venv
__pycache__
*.pyc
tests
storage
seed_storage
docs
demo_ui.py
ui_client.py
.streamlit
```

Tạo `docs/deploy/HF_SPACE_README.md`:

```markdown
---
title: TNKV-DB Backend
emoji: 🔍
colorFrom: indigo
colorTo: purple
sdk: docker
app_port: 7860
---

# TNKV-DB Backend API

FastAPI backend cho cơ sở dữ liệu vector thưa TNKV-DB.

## Biến môi trường cần khai báo trong Space Settings → Variables & Secrets
- `STORAGE_BACKEND`: `supabase`
- `SUPABASE_URL`: URL dự án Supabase
- `SUPABASE_SERVICE_KEY`: Service role key (lưu dạng Secret)
- `SUPABASE_BUCKET`: `tnkv-snapshots`
- `MAINTENANCE_TOKEN`: chuỗi ngẫu nhiên bảo vệ endpoint dọn workspace quá hạn (lưu dạng Secret)
- `ALLOWED_ORIGINS`: URL Streamlit Community Cloud (ví dụ `https://<app>.streamlit.app`)
```

Tạo `.github/workflows/keepalive.yml`:

```yaml
name: Keep-alive HF Spaces & Supabase

on:
  schedule:
    - cron: "0 3 * * *"
  workflow_dispatch:

jobs:
  ping-and-cleanup:
    runs-on: ubuntu-latest
    steps:
      - name: Gọi GET /health để giữ sống HF Spaces và Supabase
        run: |
          curl --fail --show-error --silent \
            --retry 3 --retry-delay 15 --max-time 60 \
            "${{ secrets.HF_SPACE_URL }}/health"

      - name: Dọn các workspace không hoạt động quá 14 ngày
        run: |
          curl --fail --show-error --silent \
            --max-time 60 \
            -X POST \
            -H "X-Maintenance-Token: ${{ secrets.MAINTENANCE_TOKEN }}" \
            "${{ secrets.HF_SPACE_URL }}/maintenance/cleanup"
```

- [ ] **Step 4: Chạy toàn bộ bộ test tự động và xác minh Docker local**

Run:
```bash
pytest -v
```
Expected: Toàn bộ test trong `tests/test_*.py` đều PASS.

Kiểm thử Docker (nếu máy đã cài Docker Desktop):
```bash
docker build -t tnkv-db-backend .
docker run --rm -p 7860:7860 -e STORAGE_BACKEND=local -e MAINTENANCE_TOKEN=local-test tnkv-db-backend
```
Mở terminal thứ hai xác minh:
```bash
curl -s http://localhost:7860/health
curl -s http://localhost:7860/collections
```
Expected: `/health` trả `{"status":"ok","supabase_connected":true,"seed_collections":["shopee_reviews","vietnam_tourism"],"active_user_workspaces":0}` và mở được Swagger UI tại `http://localhost:7860/docs`.

- [ ] **Step 5: Commit**

```bash
git add Dockerfile .dockerignore docs/deploy/HF_SPACE_README.md .github/workflows/keepalive.yml tests/test_deploy_configs.py
git commit -m "chore(deploy): them Dockerfile HF Spaces, tai lieu deploy va workflow keepalive"
```
