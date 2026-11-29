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
