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
