from fastapi.testclient import TestClient

from app import app

client = TestClient(app)


def test_health():
    assert client.get("/v1/health").json() == {"status": "ok"}


def test_locales():
    assert client.get("/v1/locales").json() == ["hi", "en", "mr", "gu", "nl", "bn", "ta", "te"]


def test_public_empty_catalogue(monkeypatch):
    monkeypatch.delenv("KIDS_DATABASE_URL", raising=False)
    response = client.get("/v1/episodes?locale=hi&category=stories")
    assert response.status_code == 200
    assert response.json() == []


def test_invalid_queries():
    for query in ("locale=xx", "limit=0", "limit=51", "offset=-1", "category=invalid"):
        assert client.get("/v1/episodes?" + query).status_code == 422
