"""Tests de normalización de respuestas en APIClient._request."""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from api_client import APIClient, AuthenticationError, AuthorizationError


class _FakeResponse:
    def __init__(self, status: int, payload):
        self.status = status
        self._payload = payload

    async def json(self):
        return self._payload

    async def text(self):
        return str(self._payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def __init__(self, response: _FakeResponse):
        self._response = response

    def request(self, method, url, json=None):
        return self._response


def _run(monkeypatch, status, payload):
    response = _FakeResponse(status, payload)

    async def fake_get_session(cls):
        return _FakeSession(response)

    monkeypatch.setattr(APIClient, "get_session", classmethod(fake_get_session))
    return asyncio.run(APIClient._request("POST", "/test", {"x": 1}))


def test_201_is_success(monkeypatch):
    body, status = _run(monkeypatch, 201, {"success": True, "report_id": 7})

    assert status == 201
    assert body == {"success": True, "report_id": 7}


def test_500_keeps_laravel_reason(monkeypatch):
    payload = {"success": False, "decision": "rejected", "reason": "Fallo real"}
    body, status = _run(monkeypatch, 500, payload)

    assert status == 500
    assert body["reason"] == "Fallo real"


def test_500_without_detail_returns_generic(monkeypatch):
    body, status = _run(monkeypatch, 500, {})

    assert status == 500
    assert "error" in body


def test_409_preserves_message(monkeypatch):
    payload = {"success": False, "message": "Ya existe una solicitud."}
    body, status = _run(monkeypatch, 409, payload)

    assert status == 409
    assert body["message"] == "Ya existe una solicitud."


def test_422_returns_first_validation_error(monkeypatch):
    payload = {"message": "Invalid", "errors": {"name": ["El nombre es obligatorio."]}}
    body, status = _run(monkeypatch, 422, payload)

    assert status == 422
    assert body == {"error": "El nombre es obligatorio."}


def test_403_raises_with_detail(monkeypatch):
    payload = {"message": "Forbidden: sin permisos."}

    with pytest.raises(AuthorizationError) as exc:
        _run(monkeypatch, 403, payload)

    assert "Detalle: Forbidden: sin permisos." in str(exc.value)


def test_401_raises(monkeypatch):
    with pytest.raises(AuthenticationError):
        _run(monkeypatch, 401, {"message": "Unauthenticated."})
