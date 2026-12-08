"""Tests de los métodos API de tareas, reportes y puntos."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from api_client import APIClient


def _patch(monkeypatch):
    calls = []

    async def fake_request(cls, method, path, data=None, retries=2):
        calls.append((method, path, data))
        return {"success": True}, 200

    monkeypatch.setattr(APIClient, "_request", classmethod(fake_request))
    return calls


def _run(coro):
    return asyncio.run(coro)


def test_tasks_endpoints(monkeypatch):
    calls = _patch(monkeypatch)

    _run(APIClient.get_tasks())
    _run(APIClient.create_task("Farmear", 15, "Descripción", True))
    _run(APIClient.update_task(7, points=20, active=False))
    _run(APIClient.delete_task(7))

    assert calls[0][:2] == ("GET", "/tasks")

    method, path, payload = calls[1]
    assert (method, path) == ("POST", "/tasks")
    assert payload == {
        "name": "Farmear",
        "points": 15,
        "repeatable": True,
        "description": "Descripción",
    }

    method, path, payload = calls[2]
    assert (method, path) == ("PUT", "/tasks/7")
    assert payload == {"points": 20, "active": False}

    assert calls[3][:2] == ("DELETE", "/tasks/7")


def test_reports_endpoints(monkeypatch):
    calls = _patch(monkeypatch)

    _run(APIClient.get_pending_reports())
    _run(APIClient.create_report(4, "123", "https://evidencia"))
    _run(APIClient.approve_report(9, "999", "ok"))
    _run(APIClient.reject_report(10, "999", "no cumple"))

    assert calls[0][:2] == ("GET", "/reports/pending")

    assert calls[1][:2] == ("POST", "/reports")
    assert calls[1][2] == {
        "task_id": 4,
        "discord_user_id": "123",
        "evidence": "https://evidencia",
    }

    assert calls[2][:2] == ("PUT", "/reports/9/approve")
    assert calls[2][2] == {"reviewer_discord_id": "999", "notes": "ok"}

    assert calls[3][:2] == ("PUT", "/reports/10/reject")
    assert calls[3][2] == {"reviewer_discord_id": "999", "reason": "no cumple"}


def test_points_endpoints(monkeypatch):
    calls = _patch(monkeypatch)

    _run(APIClient.get_ranking(15))
    _run(APIClient.get_user_points("123"))
    _run(APIClient.get_points_history("123", 5))
    _run(APIClient.add_points("123", 10, "bonus", "999"))
    _run(APIClient.spend_points("123", 3, "canje", "999"))

    assert calls[0][:2] == ("GET", "/ranking?limit=15")
    assert calls[1][:2] == ("GET", "/points/123")
    assert calls[2][:2] == ("GET", "/points/history/123?limit=5")

    assert calls[3][:2] == ("POST", "/points/add")
    assert calls[3][2] == {
        "discord_user_id": "123",
        "amount": 10,
        "reason": "bonus",
        "performed_by_discord_id": "999",
    }

    assert calls[4][:2] == ("POST", "/points/spend")
    assert calls[4][2]["amount"] == 3


def test_limits_are_clamped(monkeypatch):
    calls = _patch(monkeypatch)

    _run(APIClient.get_ranking(0))
    _run(APIClient.get_points_history("123", 500))

    assert calls[0][1] == "/ranking?limit=1"
    assert calls[1][1] == "/points/history/123?limit=100"
