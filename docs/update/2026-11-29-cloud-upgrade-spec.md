# Đặc tả kỹ thuật: nâng cấp TNKV-DB triển khai lên cloud

- **Ngày tạo:** 2026-11-29
- **Phạm vi:** 4 hạng mục nâng cấp phục vụ triển khai TNKV-DB theo kiến trúc **Hugging Face Spaces (Backend FastAPI Docker) + Supabase (Postgres & Storage) + Streamlit Community Cloud (Frontend)**
- **Trạng thái:** Đã thống nhất thiết kế, chờ duyệt trước khi lập kế hoạch triển khai

---

## 1. Mục tiêu và bối cảnh

TNKV-DB hiện chạy cục bộ với một biến toàn cục duy nhất (`global_index`), dựng lại toàn bộ ma trận TF-IDF/BM25 cho mọi truy vấn tìm kiếm, và lưu trực tiếp `index.pkl` cùng `postings.bin` vào một thư mục `storage/` duy nhất. Khi đưa lên môi trường công khai gồm **Hugging Face Spaces (gói free `cpu-basic`) + Supabase (gói free) + Streamlit Community Cloud**, thiết kế này gặp 4 vấn đề thực tế:

1. **Độ trễ và tải CPU cao:** `vectorizer.build_vectors(global_index)` chạy lại từ đầu trên mọi request tìm kiếm.
2. **Xung đột dữ liệu giữa người dùng và mất dữ liệu trên ổ đĩa tạm:** Một người bấm xóa hoặc nạp dữ liệu sẽ ghi đè dữ liệu của người khác; khi HF Spaces khởi động lại, toàn bộ file cục bộ bị xóa trắng.
3. **Chưa có cấu hình đóng gói Docker chuẩn HF Spaces:** Thiếu `Dockerfile` chạy cổng `7860` với user không phải root (UID `1000`), thiếu bộ dữ liệu mẫu dựng sẵn và cấu hình bí mật môi trường.
4. **Cơ chế ngủ của dịch vụ miễn phí:** HF Spaces ngủ sau 48 giờ không có truy cập (tự bật lại khi có request); Supabase Free tạm dừng (pause) sau 7 ngày không có truy vấn và cần khôi phục thủ công nếu không có ping định kỳ.

### Mục tiêu cụ thể
- Tối ưu độ trễ tìm kiếm bằng tầng cache vectorizer gắn với phiên bản chỉ mục.
- Phân tách hoàn toàn dữ liệu giữa 2 collection mẫu chỉ đọc (`vietnam_tourism`, `shopee_reviews`) và workspace riêng không cần đăng nhập (`ws-<8 ký tự hex>`) đồng bộ bền vững với Supabase.
- Khắc phục triệt để lỗi ghi đè mất postings cũ khi nạp dữ liệu nhiều đợt liên tiếp trong `core/ingestion/indexer.py`.
- Đóng gói hoàn chỉnh cho HF Spaces Docker (cổng `7860`, UID `1000`, chế độ Public Space) và Streamlit Community Cloud.
- Đảm bảo vận hành bền bỉ bằng endpoint `GET /health`, cơ chế dọn workspace quá hạn 14 ngày, lịch GitHub Actions định kỳ mỗi 24 giờ và cơ chế dự phòng (fail-safe) khi Supabase gián đoạn.

### Ngoài phạm vi (YAGNI)
- Không triển khai hệ thống tài khoản đăng nhập (Supabase Auth / OAuth / RBAC).
- Không chuyển lõi tìm kiếm sang PostgreSQL full-text search hoặc pgvector; giữ trọn engine Sparse Vector Database (`index.pkl` + `postings.bin` + VByte/Gap Encoding) của dự án.
- Không viết lại giao diện sang Next.js/React trong đợt này; tiếp tục nâng cấp `demo_ui.py` trên Streamlit Community Cloud.

---

## 2. Kiến trúc tổng thể và luồng dữ liệu

```mermaid
flowchart LR
    User["Người dùng trình duyệt"] --> UI["Streamlit Community Cloud (demo_ui.py)"]
    UI -- "HTTPS JSON (timeout 60s)" --> API["HF Spaces Docker (FastAPI :7860)"]
    GHA["GitHub Actions (cron mỗi 24h)"] -- "GET /health & POST /maintenance/cleanup" --> API

    subgraph Backend["HF Spaces Container (UID 1000)"]
        API --> CM["CollectionManager (2 Seed + LRU 10 Workspaces)"]
        CM --> VC["VectorizerCache (collection, algo, version)"]
        CM --> LocalDisk["/app/storage & /app/seed_storage"]
    end

    CM -- "Metadata & TTL 14 ngày" --> PG["Supabase Postgres (bảng collections)"]
    CM -- "index.pkl & postings.bin" --> ST["Supabase Storage (bucket tnkv-snapshots)"]
```

### Luồng hoạt động chính
1. **Khởi động backend (`lifespan` trong `main.py`):**
   - Nạp sẵn 2 collection mẫu chỉ đọc (`vietnam_tourism`, `shopee_reviews`) từ `/app/seed_storage/` (đã đóng gói sẵn trong Docker image).
   - Không tải trước các workspace người dùng từ Supabase để giữ thời gian cold start ngắn (~2–4 giây).
   - Đảm bảo 2 bản ghi seed tồn tại trong bảng `collections` của Supabase Postgres (bỏ qua an toàn nếu Supabase đang lỗi tạm thời).
2. **Truy vấn tìm kiếm trên collection mẫu hoặc workspace riêng:**
   - `CollectionManager.get_index(collection_name)` kiểm tra RAM; nếu là workspace `ws-*` chưa có trên RAM thì tải `index.pkl` và `postings.bin` từ Supabase Storage về `/app/storage/<name>/`, nạp vào RAM và đưa vào LRU cache (tối đa 10 workspace).
   - `VectorizerCache.get_or_build(collection_name, algorithm, index)` trả ngay ma trận đã dựng nếu `index.version` không đổi; nếu đổi thì dựng lại đúng 1 lần rồi lưu cache.
   - Cập nhật `last_accessed_at` của workspace trên Supabase Postgres (không chặn kết quả trả về nếu cập nhật metadata lỗi nhẹ).
3. **Người dùng tạo workspace riêng và tự nạp dữ liệu:**
   - Trên sidebar Streamlit, người dùng bấm **Tạo workspace riêng** → gọi `POST /collections` → backend sinh mã `ws-<8 ký tự hex>`, tạo bản ghi trên Supabase Postgres và trả về UI để người dùng sao chép mã.
   - Người dùng nhập tay hoặc upload file JSON/JSONL vào workspace đó → gọi `POST /ingestion/collections/{name}/bulk` → backend kiểm tra quyền ghi, giới hạn dung lượng (5 MB) và giới hạn tổng số tài liệu (5.000 docs), cập nhật chỉ mục, ghi đĩa nguyên tử (`.tmp` → `os.replace`), tăng `index.version`, upload `index.pkl` + `postings.bin` lên Supabase Storage và cập nhật thống kê trên Supabase Postgres.
   - Lần sau quay lại, người dùng dán mã `ws-xxxxxxxx` vào sidebar → gọi `GET /collections/{name}` → mở lại toàn bộ dữ liệu đã lưu.

---

## 3. Thiết kế chi tiết 4 hạng mục nâng cấp

### 3.1. Cập nhật 1 — Vectorizer cache gắn với phiên bản chỉ mục

#### Thay đổi ở `core/ingestion/indexer.py`
- Bổ sung thuộc tính `self.version: int = 0` vào lớp `InMemoryInvertedIndex`.
- Tăng `self.version += 1` trong các phương thức làm thay đổi dữ liệu: `add_document()`, `load_from_disk()`, `clear()`.
- **Sửa lỗi mất dữ liệu khi nạp nhiều đợt (`save_to_disk`):**
  - Hiện tại `save_to_disk()` mở ghi đè `postings.bin` chỉ từ `self.index` trên RAM rồi gọi `self.index.clear()`. Nếu người dùng nạp đợt 2 vào cùng collection, các postings của đợt 1 nằm trên đĩa sẽ bị mất.
  - Sửa `save_to_disk(directory_path)`: trước khi ghi mới, nếu `self.dictionary` và `self.postings_file` đang tồn tại, nạp lại postings của các term cũ (đang nằm trên đĩa) và gộp với `self.index` mới (ưu tiên cộng gộp/cập nhật theo `doc_id`). Ghi toàn bộ ra `postings.bin.tmp` và `index.pkl.tmp`, đóng file handle cũ, dùng `os.replace()` đổi tên nguyên tử sang `postings.bin` và `index.pkl`, rồi mở lại file handle đọc mới.
  - Giải quyết trường hợp cập nhật lại cùng `doc_id`: nếu `doc.doc_id` đã tồn tại trong `self.documents`, xóa thống kê/postings cũ hoặc từ chối trùng rõ ràng; để nhất quán với hành vi upsert, ghi đè document trong `self.documents` không làm tăng sai `self.total_documents` (đặt `self.total_documents = len(self.documents)`).

#### Module mới `core/search/vectorizer_cache.py`
- Khai báo lớp `VectorizerCache`:
  - Lưu trữ nội bộ: `_entries: Dict[Tuple[str, str], Tuple[int, BaseVectorizer]]` với khóa `(collection_name, algorithm)` và giá trị `(index_version, vectorizer)`.
  - Khóa đồng bộ: `_global_lock = threading.Lock()` bảo vệ bảng khóa theo từng collection `_collection_locks: Dict[str, threading.Lock]` để tránh 2 request cùng build song song trên 1 collection trong khi vẫn cho phép các collection khác chạy độc lập.
  - Các phương thức công khai:
    - `get_or_build(collection_name: str, algorithm: str, index: InMemoryInvertedIndex) -> BaseVectorizer`: kiểm tra `cached_version == index.version`; nếu khớp trả ngay `vectorizer`, nếu không thì gọi `get_vectorizer(algorithm)` + `vectorizer.build_vectors(index)` và lưu lại.
    - `invalidate_collection(collection_name: str) -> None`: xóa toàn bộ entry của mọi thuật toán thuộc `collection_name` (gọi khi `clear`, `delete` hoặc LRU evict).
    - `clear_all() -> None`: xóa toàn bộ cache.
- Thay 2 dòng khởi tạo và build trực tiếp trong `routers/search_api.py` và `routers/smart_api.py` bằng `vectorizer_cache.get_or_build(collection_name, algorithm, index)`.

---

### 3.2. Cập nhật 2 — Phân tách dữ liệu người dùng (Multi-collection) và đồng bộ Supabase

#### Thiết kế tầng lưu trữ (`core/storage/snapshot_store.py`)
Định nghĩa giao diện `BaseSnapshotStore(ABC)` và 2 bản triển khai:
- `LocalSnapshotStore(base_dir: str)`: quản lý metadata trong file `collections_meta.json` và snapshot trong thư mục cục bộ; dùng mặc định khi `STORAGE_BACKEND=local` (dev offline và toàn bộ bộ test tự động).
- `SupabaseSnapshotStore(url: str, service_key: str, bucket: str)`:
  - Kết nối Supabase qua thư viện chính thức `supabase` (dùng `SUPABASE_SERVICE_KEY` phía server).
  - Các phương thức bắt buộc:
    - `get_collection_meta(name: str) -> Optional[Dict]`
    - `upsert_collection_meta(meta: Dict) -> None`
    - `delete_collection_meta(name: str) -> None`
    - `list_seed_collections() -> List[Dict]`
    - `touch_last_accessed(name: str) -> None`
    - `list_expired_workspaces(ttl_days: int = 14) -> List[str]`
    - `upload_snapshot(name: str, local_dir: str) -> int` (upload `index.pkl` và `postings.bin` với `upsert=True`, trả về tổng byte)
    - `download_snapshot(name: str, local_dir: str) -> bool` (tải `index.pkl` và `postings.bin`; trả `False` nếu workspace chưa có snapshot)
    - `delete_snapshot(name: str) -> None`
    - `ping(timeout_sec: float = 5.0) -> bool`

#### Lược đồ cơ sở dữ liệu Supabase
Chạy 1 lần qua SQL migration (`docs/deploy/supabase_schema.sql`):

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

- **Supabase Storage:** Tạo 1 private bucket tên `tnkv-snapshots` (chỉ backend gọi bằng service role key). Đường dẫn tệp cố định:
  - `<collection_name>/index.pkl`
  - `<collection_name>/postings.bin`

#### Thiết kế `CollectionManager` (`core/storage/collection_manager.py`)
Thực thi `BaseCollectionManager` trong `core/contracts.py` với các quy tắc cứng:
- **2 collection mẫu chỉ đọc (`READONLY`):**
  - `vietnam_tourism`: 1.386 đoạn văn tách sạch từ `train_vietnam_tourism.json`, `doc_id` dạng số `"0"` đến `"1385"`.
  - `shopee_reviews`: 9.599 đánh giá từ `shopee_reviews_dataset.jsonl`, `doc_id` dạng số `"0"` đến `"9598"`.
  - Việc chuẩn hóa `doc_id` sang chuỗi số đảm bảo điều kiện `all(p.doc_id.isdigit())` trong `compress_postings_vbyte()` luôn đúng, kích hoạt thực sự nén Gap Encoding + Variable Byte trên cả 2 bộ dữ liệu mẫu.
  - Luôn được giữ trong RAM (`_seed_indices`), không bao giờ bị đẩy bởi LRU, và luôn sẵn sàng từ `/app/seed_storage/` ngay cả khi Supabase gặp sự cố.
- **Workspace riêng của người dùng:**
  - Định dạng tên: `ws-<8 ký tự hex ngẫu nhiên>` sinh bằng `secrets.token_hex(4)` (kiểm tra trùng trước khi tạo, regex hợp lệ: `^(vietnam_tourism|shopee_reviews|ws-[0-9a-f]{8})$`).
  - **Giới hạn tài nguyên bắt buộc:**
    - Tối đa `MAX_USER_DOCUMENTS = 5000` tài liệu trên mỗi workspace (tính tổng tích lũy sau khi gộp đợt nạp mới).
    - Tối đa `MAX_UPLOAD_BYTES = 5 * 1024 * 1024` (5 MB) cho mỗi request `POST /ingestion/collections/{name}/bulk` (kiểm tra kích thước body thực tế ở tầng dependency/middleware trước khi xử lý, kể cả khi request không gửi header `Content-Length`, trả `413` nếu vượt).
    - Thời hạn lưu trữ: tự dọn sau `WORKSPACE_TTL_DAYS = 14` ngày không có truy cập (`last_accessed_at`).
  - **Bộ nhớ đệm LRU:**
    - `_user_indices: OrderedDict[str, InMemoryInvertedIndex]` với sức chứa tối đa `MAX_ACTIVE_WORKSPACES = 10`.
    - Mỗi lần truy cập workspace, gọi `move_to_end(name)`. Khi vượt quá 10 workspace trên RAM, lấy workspace cũ nhất (`popitem(last=False)`), đóng `postings_file`, gọi `vectorizer_cache.invalidate_collection(evicted_name)` và giữ nguyên dữ liệu trên Supabase Storage.
    - Bảo vệ bằng `threading.RLock` để an toàn khi nhiều request truy cập đồng thời.

#### Hợp đồng API đầy đủ
Giữ nguyên phong cách FastAPI/Pydantic hiện có trong `core/contracts.py`:

| Endpoint | Mục đích | Hành vi & mã lỗi chính |
| :--- | :--- | :--- |
| `GET /collections` | Liệt kê collection mẫu sẵn dùng | Trả về `vietnam_tourism` và `shopee_reviews` kèm thống kê (`total_documents`, `vocabulary_size`, `status`). Không liệt kê công khai danh sách `ws-*`. |
| `POST /collections` | Tạo workspace riêng mới | Sinh mã `ws-<8 hex>`, lưu metadata vào `SnapshotStore`, trả `201 Created` gồm `name`, `status="active"`, `max_documents=5000`. Trả `503` nếu Supabase lỗi. |
| `GET /collections/{name}` | Kiểm tra & lấy thông tin 1 collection/workspace | Trả `200` kèm thống kê (tự lazy-load nếu cần) hoặc `404` nếu không tồn tại. |
| `DELETE /collections/{name}` | Xóa hẳn 1 workspace | Trả `403` nếu `READONLY`; `404` nếu không tồn tại; ngược lại xóa RAM, cache vectorizer, đĩa cục bộ, Supabase Storage và dòng Postgres. |
| `POST /ingestion/collections/{name}/bulk` | Nạp hàng loạt văn bản vào workspace | Trả `403` nếu `READONLY`; `404` nếu workspace chưa tạo; `413` nếu payload > 5 MB; `400` nếu tổng doc vượt 5.000. Ghi đĩa nguyên tử + đồng bộ Supabase + tăng `version`. |
| `DELETE /ingestion/collections/{name}/clear` | Xóa sạch dữ liệu bên trong workspace (giữ lại mã workspace) | Trả `403` nếu `READONLY`; xóa toàn bộ doc/index của workspace, hủy cache vectorizer và xóa snapshot trên Supabase Storage. |
| `GET /search/collections/{name}` | Tìm kiếm cơ bản (`q`, `top_k`, `algorithm`) | Sử dụng `CollectionManager` và `VectorizerCache` theo đúng `{name}`. |
| `GET /search/collections/{name}/documents/{doc_id}` | Lấy nội dung gốc 1 tài liệu | Trả `404` nếu không có collection hoặc `doc_id`. |
| `GET /search/collections/{name}/debug/stats` | Thống kê số tài liệu, từ vựng, trạng thái nén | Phục vụ tab Khám phá DB theo đúng collection đang chọn. |
| `GET /search/collections/{name}/debug/postings/{term}` | Tra cứu postings list + `offset`/`length_bytes` | Đọc trực tiếp từ `postings.bin` của đúng collection `{name}`. |
| `POST /smart/search` | Tìm kiếm thông minh (Spell Check + Rocchio + Snippet) | Bổ sung trường tùy chọn `collection_name: str = "vietnam_tourism"` vào `SmartSearchRequest`. |
| `GET /health` | Kiểm tra sức khỏe server & Supabase | Trả `200` với `status` (`ok` / `degraded`), `supabase_connected`, `seed_collections`, `active_user_workspaces`. |
| `POST /maintenance/cleanup` | Dọn các workspace hết hạn > 14 ngày | Yêu cầu header `X-Maintenance-Token` khớp biến môi trường (`403` nếu sai). Trả số lượng và danh sách mã đã dọn. |

- **Tương thích ngược tường minh cho các endpoint cũ không có `{name}`:**
  - `GET /search/debug/stats` và `GET /search/debug/postings/{term}`: chuyển tiếp sang collection mặc định `vietnam_tourism`.
  - `POST /ingestion/bulk` và `DELETE /ingestion/clear`: trả HTTP `403 Forbidden` kèm thông báo hướng dẫn tạo workspace qua `POST /collections` rồi gọi `/ingestion/collections/{name}/bulk` hoặc `/clear`.

#### Cập nhật giao diện Streamlit (`demo_ui.py`)
- Thêm **Sidebar quản lý Collection / Workspace**:
  - Radio chọn nhanh 1 trong 2 bộ mẫu (`vietnam_tourism`, `shopee_reviews`) hoặc chế độ **Workspace riêng**.
  - Ở chế độ **Workspace riêng**: nút **"Tạo workspace mới"** (`POST /collections`), hiển thị mã `ws-xxxxxxxx` dạng `st.code()` để copy 1 chạm, kèm ô nhập mã cũ + nút **"Mở lại workspace"** (`GET /collections/{name}`).
  - Hiển thị huy hiệu trạng thái hiện hành (`Chỉ đọc - Dữ liệu mẫu` hoặc `Workspace riêng: ws-xxxxxxxx | x / 5.000 tài liệu`).
- Tab **Tìm kiếm** và **Khám phá DB**: tự động truyền `collection_name` đang chọn vào mọi API; reset `st.session_state.relevant_docs` và `search_results` khi chuyển collection để tránh gửi nhầm ID phản hồi Rocchio sang collection khác.
- Tab **Nạp dữ liệu**:
  - Khi đang chọn collection `READONLY`: khóa các nút nạp/xóa, hiện thông báo rõ ràng kèm 1 nút **"Tạo workspace riêng ngay"** để chuyển sang chế độ tự nạp.
  - Khi đang ở workspace riêng: kiểm tra kích thước file upload (<= 5 MB) và giới hạn số bản ghi ngay trên UI trước khi gửi lên backend, hỗ trợ đầy đủ nạp tay, upload JSON/JSONL ánh xạ cột và xóa dữ liệu workspace.

---

### 3.3. Cập nhật 3 — Cấu hình Hugging Face Spaces (Backend) và Streamlit Cloud (Frontend)

#### Script dựng dữ liệu mẫu tái lập được (`scripts/build_seed_snapshots.py`)
- Đọc 2 tệp nguồn nén đặt trong `seed_data/`:
  - `seed_data/train_vietnam_tourism.json.gz` → trích xuất toàn bộ `paragraphs` (1.386 đoạn văn, `doc_id = "0".."1385"`, `metadata = {"title": article["title"]}`).
  - `seed_data/shopee_reviews_dataset.jsonl.gz` → trích xuất toàn bộ 9.599 đánh giá (`doc_id = "0".."9598"`, giữ nguyên trường nội dung và metadata).
- Chạy pipeline chuẩn hóa + lập chỉ mục và lưu xuống `seed_storage/vietnam_tourism/` và `seed_storage/shopee_reviews/`.
- In ra báo cáo kích thước `index.pkl`, `postings.bin` và tổng số từ vựng ngay trong log build.

#### Đóng gói Docker cho HF Spaces (`Dockerfile` và `.dockerignore`)
- Tách rạch ròi 3 tệp phụ thuộc theo môi trường:
  - `requirements.txt` (Streamlit Community Cloud tự động đọc ở thư mục gốc): chỉ gồm `streamlit>=1.32.0` và `requests>=2.31.0` để cài đặt nhanh và tránh lỗi build thư viện khoa học trên môi trường UI.
  - `requirements-backend.txt` (dùng cho `Dockerfile` trên HF Spaces và chạy FastAPI backend): gồm `fastapi>=0.100.0`, `uvicorn>=0.23.0`, `pydantic>=2.0.0`, `scikit-learn>=1.3.0`, `scipy>=1.11.0`, `pyvi>=0.1.1`, `nltk>=3.8.1`, `numpy>=1.25.0`, `supabase>=2.0.0`.
  - `requirements-dev.txt` (môi trường phát triển và chạy kiểm thử local): kế thừa cả `requirements.txt`, `requirements-backend.txt`, bổ sung `pytest>=8.0.0` và `httpx>=0.27.0`.
- Cấu trúc `Dockerfile`:
  - `FROM python:3.11-slim`
  - Tạo non-root user UID `1000` (`useradd -m -u 1000 user`) và chuyển quyền sở hữu `/app`, `/app/storage`, `/app/seed_storage` cho `user`.
  - Cài `requirements-backend.txt`, copy mã nguồn (`main.py`, `core/`, `routers/`, `scripts/`, `seed_data/`).
  - Chạy `python scripts/build_seed_snapshots.py` ngay trong bước `RUN` (dưới quyền `user`) để dựng sẵn `/app/seed_storage/` trong image.
  - `USER user`, `EXPOSE 7860`, `CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "7860"]`.
- Cấu hình HF Spaces:
  - Lưu mẫu tệp metadata cho repo Space tại `docs/deploy/HF_SPACE_README.md` chứa frontmatter YAML bắt buộc:
    ```yaml
    ---
    title: TNKV-DB Backend
    sdk: docker
    app_port: 7860
    ---
    ```
  - Để Space ở chế độ **Public** để người dùng và nhà tuyển dụng truy cập trực tiếp Swagger UI tại `https://<user>-<space>.hf.space/docs`.
  - Khai báo biến môi trường qua **HF Space Settings → Variables & Secrets**:
    - `STORAGE_BACKEND`: `supabase` (mặc định `local` nếu không thiết lập, giúp chạy cục bộ không cần khóa).
    - `SUPABASE_URL`: URL project Supabase.
    - `SUPABASE_SERVICE_KEY`: Service role key (lưu dạng Secret).
    - `SUPABASE_BUCKET`: `tnkv-snapshots`.
    - `MAINTENANCE_TOKEN`: chuỗi ngẫu nhiên bảo vệ endpoint dọn rác (lưu dạng Secret).
    - `ALLOWED_ORIGINS`: danh sách origin cách nhau bằng dấu phẩy (URL Streamlit Cloud + `http://localhost:8501`).

#### Cấu hình Streamlit Community Cloud
- Tạo `.streamlit/config.toml` cấu hình theme và giới hạn upload phía client (`maxUploadSize = 5`).
- Trong `demo_ui.py`:
  - Đọc `API_URL` ưu tiên từ `st.secrets["API_URL"]`, kế đến biến môi trường `API_URL`, cuối cùng mặc định `http://localhost:8000`.
  - Đặt `REQUEST_TIMEOUT = 60` giây cho mọi gọi API.
  - Khi nhận lỗi `Timeout` hoặc `ConnectionError`, hiển thị thông báo rõ: *"Server backend trên Hugging Face Spaces đang khởi động lại (thường mất 15–40 giây sau khi ngủ). Vui lòng bấm thử lại."*

---

### 3.4. Cập nhật 4 — Keep-alive cho Supabase Free & HF Spaces, dọn dẹp 14 ngày và cơ chế dự phòng

#### Endpoint `GET /health` và cơ chế dự phòng (fail-safe)
- `GET /health` kiểm tra kết nối Supabase bằng truy vấn nhẹ (`ping()`, timeout 5 giây):
  - Kết nối bình thường → HTTP `200`, `{"status": "ok", "supabase_connected": true, ...}`.
  - Supabase tạm thời lỗi hoặc bị pause → HTTP `200`, `{"status": "degraded", "supabase_connected": false, ...}`.
- **Hành vi fail-safe khi `supabase_connected = false`:**
  - Mọi truy vấn đọc/tìm kiếm/khám phá trên 2 collection mẫu `vietnam_tourism` và `shopee_reviews` vẫn hoạt động 100% bình thường từ `/app/seed_storage/` trong Docker image.
  - Các thao tác tạo mới, mở lại hoặc nạp vào workspace riêng (`ws-*`) trả về HTTP `503 Service Unavailable` với thông điệp rõ ràng, không làm treo hay sập server.

#### Endpoint bảo trì `POST /maintenance/cleanup`
- Kiểm tra header `X-Maintenance-Token` bằng so sánh hằng thời gian (`hmac.compare_digest`); trả `403` nếu thiếu hoặc không khớp (hoặc nếu `MAINTENANCE_TOKEN` chưa được cấu hình).
- Gọi `collection_manager.cleanup_expired_workspaces(ttl_days=14)`: lấy danh sách workspace `is_seed = false` có `last_accessed_at` quá 14 ngày, lần lượt xóa trên RAM/LRU, xóa cache vectorizer, xóa thư mục đĩa cục bộ, xóa snapshot trên Supabase Storage và xóa dòng trên Postgres.
- Trả HTTP `200` với `{"deleted_count": N, "deleted_workspaces": [...]}`.

#### Workflow tự động `.github/workflows/keepalive.yml`
- Lịch chạy chuẩn 5 trường cron: **`0 3 * * *`** (chạy mỗi **24 giờ** lúc 03:00 UTC — khoảng 10:00 sáng giờ Việt Nam), kèm `workflow_dispatch` để kích hoạt thủ công khi cần.
  - Chạy chu kỳ 24 giờ đảm bảo luôn nằm an toàn dưới ngưỡng **48 giờ** của HF Spaces lẫn ngưỡng **7 ngày** của Supabase Free.
- 2 bước trong workflow (sử dụng GitHub Repository Secrets `HF_SPACE_URL` và `MAINTENANCE_TOKEN`):
  1. Gọi `curl --fail --retry 3 --retry-delay 15 --max-time 60 "${HF_SPACE_URL}/health"` để đánh thức/giữ sống HF Spaces và phát sinh truy vấn giữ sống Supabase Postgres.
  2. Gọi `curl --fail --max-time 60 -X POST -H "X-Maintenance-Token: ${MAINTENANCE_TOKEN}" "${HF_SPACE_URL}/maintenance/cleanup"` để dọn workspace hết hạn 14 ngày.

---

## 4. Xử lý lỗi và tính toàn vẹn dữ liệu

| Tình huống lỗi | Mã HTTP | Phản hồi & cách xử lý |
| :--- | :--- | :--- |
| Gọi nạp/xóa vào `vietnam_tourism` hoặc `shopee_reviews` | `403` | Từ chối ghi vào collection chỉ đọc (`Collection '<name>' is read-only`). |
| Tên collection không khớp mẫu cho phép | `400` | Từ chối sớm trước khi chạm vào đường dẫn đĩa (chống path traversal). |
| Mã workspace `ws-*` không tồn tại hoặc đã bị dọn | `404` | Thông báo workspace không tồn tại hoặc đã hết hạn sau 14 ngày. |
| Payload nạp vượt 5 MB | `413` | Từ chối trước khi xử lý tokenize/index. |
| Tổng số tài liệu workspace vượt 5.000 | `400` | Từ chối cả batch để không lưu trạng thái dở dang, báo rõ số lượng hiện có và hạn mức. |
| Sai hoặc thiếu `X-Maintenance-Token` | `403` | Chặn truy cập endpoint bảo trì. |
| Lỗi kết nối Supabase khi thao tác workspace riêng | `503` | Báo dịch vụ lưu trữ tạm thời gián đoạn; vẫn giữ hoạt động bình thường cho 2 bộ mẫu. |
| Ghi đĩa bị gián đoạn giữa chừng | N/A | Luôn ghi ra `*.tmp` rồi `os.replace()` và upload sau khi ghi đĩa thành công; giữ nguyên bản cũ nếu lỗi. |

---

## 5. Chiến lược kiểm thử và tiêu chí hoàn thành

### 5.1. Bộ kiểm thử tự động (`pytest`, chạy 100% offline)
1. **`tests/test_vectorizer_cache.py`:**
   - Gọi 2 lần liên tiếp cùng `(collection, algorithm)` chỉ gọi `build_vectors()` đúng **1 lần**.
   - Thay đổi chỉ mục (`add_document`, `clear`) làm tăng `index.version` và buộc build lại ở lần gọi kế tiếp.
   - Đổi thuật toán (`manual` → `bm25`) tạo cache độc lập, không ghi đè lẫn nhau.
2. **`tests/test_collection_manager.py`:**
   - 2 collection mẫu chỉ đọc khởi tạo thành công, kích hoạt VByte compression trên `doc_id` số, chặn mọi thao tác ghi/xóa (`403`).
   - Tạo workspace `ws-*`, nạp đợt 1 rồi nạp tiếp đợt 2, kiểm tra cả tài liệu đợt 1 và đợt 2 đều tìm thấy và đọc được từ `postings.bin` (xác minh sửa lỗi ghi đè `save_to_disk`).
   - Chặn batch làm vượt 5.000 docs và payload > 5 MB.
   - Nạp lần lượt 11 workspace và xác minh workspace cũ nhất bị đẩy khỏi RAM (LRU) nhưng vẫn mở lại đầy đủ từ `SnapshotStore`.
   - Xác minh `cleanup_expired_workspaces(ttl_days=14)` chỉ xóa workspace quá hạn, không xóa workspace mới hay collection seed.
3. **`tests/test_api_cloud.py`:**
   - Kiểm thử end-to-end bằng FastAPI `TestClient`: toàn bộ vòng đời `/collections`, `/ingestion/collections/{name}/*`, `/search/collections/{name}/*`, `/smart/search`, `/health` (cả trạng thái `ok` và `degraded`), `/maintenance/cleanup` (đúng và sai token).

### 5.2. Xác minh Docker và đo hiệu năng thực tế
- **Docker local:** Chạy `docker build` và `docker run -p 7860:7860 -e STORAGE_BACKEND=local` dưới UID `1000`; xác nhận `GET /health` trả `200`, `GET /docs` mở được Swagger UI, tạo workspace + upload JSON thành công không dính `PermissionError`.
- **Benchmark hiệu năng thực tế:** Chạy script đo trên bộ `shopee_reviews` (9.599 tài liệu) để ghi nhận 2 nhóm số liệu thực:
  1. Latency trung bình trước khi cache (build lại mỗi query) so với sau khi bật `VectorizerCache`.
  2. Dung lượng gốc vs dung lượng sau nén Gap Encoding + Variable Byte của `postings.bin`.
