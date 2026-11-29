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
    if "data_source_mode" not in st.session_state:
        st.session_state.data_source_mode = "vietnam_tourism"
    if "_pending_mode" in st.session_state:
        st.session_state.data_source_mode = st.session_state.pop("_pending_mode")
    mode = st.radio(
        "Chọn nguồn dữ liệu:",
        options=["vietnam_tourism", "shopee_reviews", "workspace"],
        format_func=lambda k: SEED_LABELS.get(k, "Workspace riêng của bạn"),
        key="data_source_mode",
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
                st.session_state._pending_mode = "workspace"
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
