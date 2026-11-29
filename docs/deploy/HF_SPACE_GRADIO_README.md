---
title: TNKV-DB Backend
emoji: 🔍
colorFrom: indigo
colorTo: purple
sdk: gradio
sdk_version: 5.23.0
python_version: "3.11"
app_file: app.py
---

# TNKV-DB Backend API (Hugging Face Spaces - Gradio SDK)

FastAPI backend cho cơ sở dữ liệu vector thưa TNKV-DB chạy miễn phí trên Hugging Face Spaces (`sdk: gradio`, khởi chạy qua `app.py` ở cổng `7860`).

> Lưu ý: Khi bạn đẩy code lên một Space Blank vừa tạo trên Hugging Face, hãy giữ nguyên dòng `sdk_version` mà Hugging Face vừa sinh sẵn trong `README.md` của Space.

## Biến môi trường cần khai báo trong Space Settings → Variables & Secrets
- `STORAGE_BACKEND`: `supabase`
- `SUPABASE_URL`: URL dự án Supabase
- `SUPABASE_SERVICE_KEY`: khóa `service_role` (lưu dạng Secret)
- `SUPABASE_BUCKET`: `tnkv-snapshots`
- `MAINTENANCE_TOKEN`: chuỗi ngẫu nhiên bảo vệ endpoint dọn workspace quá hạn (lưu dạng Secret)
- `ALLOWED_ORIGINS`: URL Streamlit Community Cloud (ví dụ `https://<app>.streamlit.app`)
