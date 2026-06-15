from __future__ import annotations

from starlette.applications import Starlette
from starlette.testclient import TestClient

from ouroboros.gateway.router import collect_routes


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("OUROBOROS_DATA_DIR", str(tmp_path))
    app = Starlette(routes=collect_routes(data_dir=tmp_path))
    return TestClient(app)


def test_chat_upload_list_returns_metadata(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True)
    stored = "0" * 32 + "_report.pdf"
    (uploads / stored).write_bytes(b"hello world")
    # Hidden temp upload files must be skipped.
    (uploads / ".abc.uploading").write_bytes(b"partial")

    with _client(tmp_path, monkeypatch) as client:
        response = client.get("/api/chat/upload")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    item = payload[0]
    assert item["filename"] == stored
    assert item["display_name"] == "report.pdf"
    assert item["path"] == str(uploads / stored)
    assert item["size"] == len(b"hello world")
    assert item["mime"] == "application/pdf"
    assert isinstance(item["modified"], int)


def test_chat_upload_list_empty_when_no_uploads(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        response = client.get("/api/chat/upload")

    assert response.status_code == 200
    assert response.json() == []
