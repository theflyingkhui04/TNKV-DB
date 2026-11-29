# TNKV-DB v2.0
> **The lightweight sparse vector database for IR purists**

Hệ thống mô phỏng cơ sở dữ liệu vector thưa (Sparse Vector Database) được xây dựng bằng Python, sử dụng Inverted Index và mô hình không gian vector (TF-IDF, Okapi BM25, BM25+) thay vì vector dày (dense vectors). Phiên bản v2.0 hỗ trợ đa collection, bộ đệm vectorizer gắn phiên bản chỉ mục, lưu trữ bền vững và đóng gói sẵn sàng để triển khai lên **Hugging Face Spaces (Docker) + Supabase + Streamlit Community Cloud**.

---

## Kiến trúc hệ thống

1. **Nạp và lập chỉ mục (`core/ingestion/`):**
   - Tiền xử lý văn bản tiếng Việt (chuẩn hóa, tách từ, lọc stopwords).
   - Disk-based Inverted Index lưu tách biệt `index.pkl` (từ điển và metadata) và `postings.bin` (danh sách postings).
   - Nén danh sách postings bằng thuật toán Gap Encoding + Variable Byte (VByte) cho `doc_id` dạng số.
   - Ghi đĩa nguyên tử (`*.tmp` → `os.replace()`) và tự động gộp postings trên đĩa khi nạp nhiều đợt liên tiếp, gắn `index.version` theo từng lần thay đổi dữ liệu.

2. **Tìm kiếm và xếp hạng (`core/search/`):**
   - Hỗ trợ vector hóa TF-IDF (`manual`, `sklearn`), Okapi BM25 và BM25+.
   - Tính độ tương đồng Cosine Similarity và truy xuất Top-K bằng Min-Heap.
   - Trích xuất đoạn trích (snippet) kèm thẻ đánh dấu `<mark>` quanh từ khóa khớp.
   - `VectorizerCache` khóa theo `(collection_name, algorithm)` và `index.version`, chỉ dựng lại ma trận khi chỉ mục thay đổi.

3. **Trải nghiệm thông minh (`core/smart/`):**
   - Sửa lỗi chính tả truy vấn bằng Trigram Index + Jaccard Similarity + Edit Distance.
   - Mở rộng truy vấn (Query Expansion) bằng thuật toán Rocchio (Relevance Feedback).

4. **Quản lý đa collection và lưu trữ bền vững (`core/storage/`, `core/runtime.py`):**
   - `CollectionManager` quản lý 2 bộ dữ liệu mẫu chỉ đọc (`vietnam_tourism` — 1.386 đoạn văn; `shopee_reviews` — 9.599 đánh giá) nạp sẵn từ `seed_storage/`.
   - Phân tách workspace riêng cho người dùng theo mã `ws-<8 ký tự hex>`, dùng bộ nhớ đệm LRU tối đa 10 workspace trên RAM, giới hạn 5.000 tài liệu/workspace, tối đa 5 MB/lần nạp và tự động dọn sau 14 ngày không truy cập (`last_accessed_at`).
   - `BaseSnapshotStore` gồm 2 triển khai: `LocalSnapshotStore` (chạy cục bộ và kiểm thử offline) và `SupabaseSnapshotStore` (đồng bộ metadata vào Postgres và snapshot nhị phân vào Storage).

---

## Hiệu năng đo thực tế (bộ `shopee_reviews`, 9.599 tài liệu)

- **Nén Gap Encoding + Variable Byte cho `doc_id`:** `1.012.276 B` → `290.332 B` (**giảm 71,3%**).
- **Độ trễ tìm kiếm trước và sau `VectorizerCache`:**
  - TF-IDF (`manual`): `251,00 ms` → `4,77 ms` (**nhanh hơn 52,7 lần**).
  - Okapi BM25: `368,89 ms` → `2,94 ms` (**nhanh hơn 125,5 lần**).

---

## Hướng dẫn cài đặt và chạy cục bộ

### 1. Yêu cầu môi trường và cài đặt phụ thuộc
- Python 3.11+ (khuyến nghị dùng môi trường ảo `venv`).
- Dự án tách 3 tệp phụ thuộc theo môi trường:
  - `requirements.txt`: gọn nhẹ (`streamlit`, `requests`) cho Streamlit Community Cloud.
  - `requirements-backend.txt`: thư viện backend FastAPI + khoa học dữ liệu + Supabase cho Docker/HF Spaces.
  - `requirements-dev.txt`: kế thừa cả 2 tệp trên và bổ sung `pytest`, `httpx` cho phát triển và kiểm thử cục bộ.

```bash
git clone <repo-url>
cd TNKV-DB

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

pip install -r requirements-dev.txt
```

### 2. Dựng sẵn 2 bộ dữ liệu mẫu
```bash
python scripts/build_seed_snapshots.py
```
Lệnh này đọc 2 tệp nén trong `seed_data/` và tạo sẵn chỉ mục trong `seed_storage/vietnam_tourism/` và `seed_storage/shopee_reviews/`.

### 3. Khởi chạy backend (FastAPI)
Mở terminal thứ nhất và khởi chạy API server tại cổng `8000`:
```bash
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```
- Tài liệu Swagger UI: `http://localhost:8000/docs`
- Kiểm tra trạng thái: `http://localhost:8000/health`

### 4. Khởi chạy frontend (Streamlit)
Mở terminal thứ hai (kích hoạt lại `.venv`) và chạy:
```bash
streamlit run demo_ui.py
```
- Giao diện mở tại `http://localhost:8501`, hỗ trợ chọn collection mẫu, tạo/mở lại workspace riêng `ws-*`, nạp văn bản hoặc tệp JSON/JSONL, tìm kiếm thông minh và khám phá chỉ mục ngược.

---

## Chạy backend bằng Docker (giống môi trường Hugging Face Spaces)

`Dockerfile` dựng image chạy bằng non-root user UID `1000`, lắng nghe cổng `7860` và biên dịch sẵn `/app/seed_storage` trong lúc build:

```bash
docker build -t tnkv-db-backend .
docker run --rm -p 7860:7860 \
  -e STORAGE_BACKEND=local \
  -e MAINTENANCE_TOKEN=local-test \
  tnkv-db-backend
```

Kiểm tra nhanh trên cổng `7860`:
- `http://localhost:7860/health`
- `http://localhost:7860/collections`
- `http://localhost:7860/docs`

---

## Triển khai lên cloud (Supabase + Hugging Face Spaces + Streamlit Community Cloud)

1. **Supabase:**
   - Chạy `docs/deploy/supabase_schema.sql` trong SQL Editor để tạo bảng `public.collections` và index dọn dẹp.
   - Tạo private bucket tên `tnkv-snapshots` trong Storage.
2. **Hugging Face Spaces (Docker, chế độ Public):**
   - Dùng frontmatter trong `docs/deploy/HF_SPACE_README.md` (`sdk: docker`, `app_port: 7860`).
   - Khai báo các biến/secret theo mẫu `.env.example`: `STORAGE_BACKEND=supabase`, `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, `SUPABASE_BUCKET=tnkv-snapshots`, `MAINTENANCE_TOKEN`, `ALLOWED_ORIGINS`.
3. **Streamlit Community Cloud:**
   - Trỏ tệp khởi chạy tới `demo_ui.py` (tự động đọc `requirements.txt`), khai báo `API_URL = "https://<user>-<space>.hf.space"` trong mục Secrets.
4. **Giữ sống dịch vụ và dọn rác tự động:**
   - Workflow `.github/workflows/keepalive.yml` chạy định kỳ mỗi 24 giờ (`0 3 * * *`) để gọi `GET /health` (giữ sống HF Spaces và Supabase Free) và `POST /maintenance/cleanup` (dọn workspace quá hạn 14 ngày). Cần khai báo `HF_SPACE_URL` và `MAINTENANCE_TOKEN` trong GitHub Repository Secrets.

---

## Danh sách API endpoint chính

### 1. Collection và workspace
- `GET /collections`: Liệt kê 2 collection mẫu sẵn dùng (`vietnam_tourism`, `shopee_reviews`).
- `POST /collections`: Tạo workspace riêng mới (`ws-<8 hex>`), trả mã `201 Created`.
- `GET /collections/{name}`: Kiểm tra và lấy thống kê của collection hoặc workspace.
- `DELETE /collections/{name}`: Xóa hẳn workspace riêng (trả `403` với collection mẫu chỉ đọc).

### 2. Nạp dữ liệu
- `POST /ingestion/collections/{name}/bulk`: Nạp hàng loạt văn bản vào workspace `ws-*` (giới hạn payload 5 MB → `413`, tối đa 5.000 tài liệu → `400`, chặn collection chỉ đọc → `403`).
- `DELETE /ingestion/collections/{name}/clear`: Xóa sạch dữ liệu bên trong workspace (giữ lại mã workspace).
- `POST /ingestion/bulk` và `DELETE /ingestion/clear`: Endpoint cũ được giữ lại để trả `403 Forbidden` kèm hướng dẫn tạo workspace mới.

### 3. Tìm kiếm và khám phá chỉ mục
- `GET /search/collections/{name}`: Tìm kiếm cơ bản với query parameters `q`, `top_k` (mặc định `10`), `algorithm` (`manual`, `sklearn`, `bm25`, `bm25+`).
- `GET /search/collections/{name}/documents/{doc_id}`: Lấy nội dung gốc của tài liệu theo `doc_id`.
- `GET /search/collections/{name}/debug/stats`: Xem tổng số tài liệu, kích thước từ vựng và mẫu từ vựng.
- `GET /search/collections/{name}/debug/postings/{term}`: Tra cứu postings list cùng `offset` và `length_bytes` trong `postings.bin`.

### 4. Tìm kiếm thông minh
- `POST /smart/search`: Hỗ trợ chọn `collection_name` (mặc định `"vietnam_tourism"`), sửa lỗi chính tả (`use_spell_check`), mở rộng truy vấn Rocchio (`use_rocchio`, `positive_feedback_ids`) và trả về `snippet` highlight `<mark>`.
  ```json
  {
    "query": "điện thoại xioami",
    "collection_name": "vietnam_tourism",
    "top_k": 10,
    "ranker": "tfidf",
    "use_spell_check": true,
    "use_rocchio": true,
    "positive_feedback_ids": ["0"]
  }
  ```

### 5. Vận hành
- `GET /health`: Kiểm tra trạng thái backend và kết nối Supabase (`ok` hoặc `degraded`; khi `degraded` vẫn phục vụ bình thường 2 collection mẫu).
- `POST /maintenance/cleanup`: Dọn các workspace không hoạt động quá 14 ngày (yêu cầu header `X-Maintenance-Token`).

---

## Kiểm thử tự động

Toàn bộ bộ kiểm thử tự động trong `tests/test_*.py` chạy 100% offline không cần khóa Supabase thật:

```bash
pytest -v
```
