"""Tests de los métodos API de reequipos."""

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


def test_reequipment_endpoints(monkeypatch):
    calls = _patch(monkeypatch)

    _run(APIClient.get_pending_reequipments())
    _run(APIClient.mark_reequipment_announced(5, 10, 20))
    _run(APIClient.create_reequipment_request(5, "111", "222"))
    _run(APIClient.create_reequipment_request(5, "111"))
    _run(APIClient.get_pending_reequipment_requests("111"))
    _run(APIClient.approve_reequipment_request(7, "111", "ok"))
    _run(APIClient.reject_reequipment_request(7, "111", "no"))
    _run(APIClient.deliver_reequipment_request(7, "111"))

    assert calls[0][:2] == ("GET", "/reequipments/announcements/pending")

    assert calls[1][:2] == ("POST", "/reequipments/events/5/announced")
    assert calls[1][2] == {"channel_id": "10", "message_id": "20"}

    assert calls[2][:2] == ("POST", "/reequipments/requests")
    assert calls[2][2] == {
        "event_id": 5,
        "actor_discord_user_id": "111",
        "requested_for_discord_user_id": "222",
    }

    # Sin requested_for no se envía la clave.
    assert calls[3][2] == {
        "event_id": 5,
        "actor_discord_user_id": "111",
    }

    assert calls[4][:2] == (
        "GET",
        "/reequipments/requests/pending?reviewer_discord_user_id=111",
    )

    assert calls[5][:2] == ("POST", "/reequipments/requests/7/approve")
    assert calls[5][2] == {"actor_discord_user_id": "111", "notes": "ok"}

    assert calls[6][:2] == ("POST", "/reequipments/requests/7/reject")
    assert calls[6][2] == {"actor_discord_user_id": "111", "reason": "no"}

    assert calls[7][:2] == ("POST", "/reequipments/requests/7/deliver")
    assert calls[7][2] == {"actor_discord_user_id": "111"}


def test_reequipment_officer_flags(monkeypatch):
    calls = _patch(monkeypatch)

    _run(APIClient.create_reequipment_request(5, "111", "222", actor_is_officer=True))
    _run(APIClient.get_pending_reequipment_requests("111", reviewer_is_officer=True))
    _run(APIClient.approve_reequipment_request(7, "111", actor_is_officer=True))
    _run(APIClient.reject_reequipment_request(7, "111", "no", actor_is_officer=True))
    _run(APIClient.deliver_reequipment_request(7, "111", actor_is_officer=True))

    assert calls[0][2]["actor_is_officer"] is True
    assert calls[1][1].endswith("reviewer_is_officer=1")
    assert calls[2][2]["actor_is_officer"] is True
    assert calls[3][2]["actor_is_officer"] is True
    assert calls[4][2]["actor_is_officer"] is True
