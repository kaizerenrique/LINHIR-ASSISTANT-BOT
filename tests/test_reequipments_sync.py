"""Tests de sincronización y resolución de Discord en reequipos."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import utils.state as state_module
from api_client import APIClient
from cogs import reequipments as ree
from cogs.reequipments import ReequipmentsCog


class _FakeResponse:
    def __init__(self):
        self.deferred = False

    async def defer(self, **kwargs):
        self.deferred = True


class _FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append(content)


class _FakeUser:
    id = 222


class _FakeInteraction:
    def __init__(self):
        self.response = _FakeResponse()
        self.followup = _FakeFollowup()
        self.user = _FakeUser()
        self.message = None
        self.guild = None


class _FakeMessage:
    def __init__(self, message_id=100):
        self.id = message_id


class _FakeChannel:
    def __init__(self, channel_id=55):
        self.id = channel_id
        self.sent = []

    async def send(self, embed=None, view=None):
        message = _FakeMessage(100 + len(self.sent))
        self.sent.append((embed, view, message))
        return message


def test_sync_announcements_deduplicates(monkeypatch, tmp_path):
    monkeypatch.setattr(state_module, "STATE_DIR", tmp_path)

    channel = _FakeChannel()
    marked = []

    async def fake_pending():
        return {
            "success": True,
            "events": [
                {
                    "event_id": 987,
                    "victim_id": "456",
                    "victim_name": "Kaizer",
                    "equipment": [],
                }
            ],
        }, 200

    async def fake_mark(event_id, channel_id, message_id):
        marked.append((event_id, channel_id, message_id))
        return {"success": True}, 200

    monkeypatch.setattr(APIClient, "get_pending_reequipments", fake_pending)
    monkeypatch.setattr(APIClient, "mark_reequipment_announced", fake_mark)

    async def run():
        cog = ReequipmentsCog(None)
        cog.reequip_channel = lambda: channel
        await cog._sync_announcements()
        await cog._sync_announcements()

    asyncio.run(run())

    assert len(channel.sent) == 1
    assert marked == [(987, 55, 100)]


def test_resolve_victim_discord(monkeypatch):
    async def fake_members():
        return {
            "success": True,
            "guild_registered": [
                {"id_albion": "456", "discord_user_id": "111"},
            ],
            "all_linked": [],
        }, 200

    monkeypatch.setattr(APIClient, "get_registered_members", fake_members)

    ree._members_cache = {}
    ree._members_cache_ts = 0.0

    assert asyncio.run(ree.resolve_victim_discord("456")) == "111"
    assert asyncio.run(ree.resolve_victim_discord("999")) is None

    ree._members_cache = {}
    ree._members_cache_ts = 0.0


def _panel_state(tmp_path, victim_id="456"):
    state_module.STATE_DIR = tmp_path
    state_module.save_state(
        "reequipments_panel.json",
        {"events": {"987": {"victim_id": victim_id, "victim_name": "Kaizer"}}},
    )


def test_non_officer_cannot_request_another_members_death(monkeypatch, tmp_path):
    _panel_state(tmp_path)
    calls = []

    async def fake_is_officer(interaction):
        return False

    async def fake_resolve(victim_id):
        return "999"

    async def fake_create(**kwargs):
        calls.append(kwargs)
        return {"success": True}, 201

    monkeypatch.setattr(ree, "is_officer", fake_is_officer)
    monkeypatch.setattr(ree, "resolve_victim_discord", fake_resolve)
    monkeypatch.setattr(APIClient, "create_reequipment_request", fake_create)

    interaction = _FakeInteraction()
    cog = ReequipmentsCog(None)
    asyncio.run(cog._handle_request(interaction, 987))

    assert calls == []
    assert interaction.followup.messages
    assert "otro miembro" in interaction.followup.messages[0]


def test_member_can_request_their_own_death(monkeypatch, tmp_path):
    _panel_state(tmp_path)
    calls = []

    async def fake_is_officer(interaction):
        return False

    async def fake_resolve(victim_id):
        return "222"

    async def fake_create(**kwargs):
        calls.append(kwargs)
        return {"success": True, "request": {"id": 1, "status": "pending"}}, 201

    monkeypatch.setattr(ree, "is_officer", fake_is_officer)
    monkeypatch.setattr(ree, "resolve_victim_discord", fake_resolve)
    monkeypatch.setattr(APIClient, "create_reequipment_request", fake_create)

    interaction = _FakeInteraction()
    cog = ReequipmentsCog(None)
    asyncio.run(cog._handle_request(interaction, 987))

    assert calls[0]["requested_for_discord_user_id"] == "222"
    assert calls[0]["actor_is_officer"] is False
