"""Tests de los métodos API de cofres."""

import asyncio
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).parent.parent))

from api_client import APIClient
from config import Config


def _patch(monkeypatch):
    calls = []

    async def fake_request(cls, method, path, data=None, retries=2):
        calls.append((method, path, data))
        return {"data": []}, 200

    monkeypatch.setattr(APIClient, "_request", classmethod(fake_request))
    return calls


def _run(coro):
    return asyncio.run(coro)


def test_chest_endpoints(monkeypatch):
    calls = _patch(monkeypatch)

    _run(APIClient.get_chests_member("111"))
    _run(APIClient.search_chest_characters("Kaizer Ñ"))
    _run(APIClient.get_chest_character("abc123"))

    assert calls[0][:2] == ("GET", "/chests/members/111")
    assert calls[1][:2] == (
        "GET",
        f"/chests/characters?q={quote('Kaizer Ñ')}",
    )
    assert calls[2][:2] == ("GET", "/chests/characters/abc123")


def test_search_query_is_trimmed_and_limited(monkeypatch):
    calls = _patch(monkeypatch)

    _run(APIClient.search_chest_characters("  " + "a" * 200 + "  "))

    assert calls[0][1] == f"/chests/characters?q={'a' * 80}"


class _FakeResponse:
    def __init__(self, status: int, body: bytes = b"", content_type: str | None = None):
        self.status = status
        self._body = body
        self.headers = {"Content-Type": content_type} if content_type else {}

    async def read(self) -> bytes:
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeSession:
    closed = False

    def __init__(self, response: _FakeResponse):
        self.response = response
        self.calls: list[tuple[str, dict | None]] = []

    def get(self, url: str, headers: dict | None = None):
        self.calls.append((url, headers))
        return self.response


def _patch_session(monkeypatch, session: _FakeSession):
    async def fake_get_session(cls):
        return session

    monkeypatch.setattr(APIClient, "get_session", classmethod(fake_get_session))


def test_download_chest_image_returns_binary(monkeypatch):
    session = _FakeSession(_FakeResponse(200, b"\x89PNG", "image/png"))
    _patch_session(monkeypatch, session)

    data, content_type, status = _run(
        APIClient.download_chest_image("https://linhir.test/api/bot/chests/properties/1/map")
    )

    assert data == b"\x89PNG"
    assert content_type == "image/png"
    assert status == 200
    assert session.calls[0][0].endswith("/chests/properties/1/map")


def test_download_chest_image_handles_404(monkeypatch):
    session = _FakeSession(_FakeResponse(404))
    _patch_session(monkeypatch, session)

    data, content_type, status = _run(
        APIClient.download_chest_image("/api/bot/chests/buildings/2/map")
    )

    assert data is None
    assert content_type is None
    assert status == 404
    assert session.calls[0][0] == (
        f"{Config.API_BASE_URL}/api/bot/chests/buildings/2/map"
    )
