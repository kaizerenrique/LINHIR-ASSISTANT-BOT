"""Tests de persistencia de sesiones de voz."""

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import utils.state as state_module
from cogs import ctas


def test_persist_and_restore(monkeypatch, tmp_path):
    monkeypatch.setattr(state_module, "STATE_DIR", tmp_path)
    ctas.VOICE_SESSIONS.clear()

    old = datetime.now(timezone.utc) - timedelta(minutes=5)
    ctas.VOICE_SESSIONS[7] = {123: old}
    ctas._persist_voice_sessions()

    ctas.VOICE_SESSIONS.clear()
    ctas._restore_voice_sessions()

    assert 7 in ctas.VOICE_SESSIONS
    assert 123 in ctas.VOICE_SESSIONS[7]
    # Al restaurar se reinicia el conteo para no sumar el downtime.
    assert ctas.VOICE_SESSIONS[7][123] > old

    ctas.VOICE_SESSIONS.clear()
    ctas._persist_voice_sessions()


def test_flush_all_voice_sessions(monkeypatch, tmp_path):
    monkeypatch.setattr(state_module, "STATE_DIR", tmp_path)

    calls = []

    async def fake_add_voice_time(cta_id, discord_user_id, seconds):
        calls.append((cta_id, discord_user_id, seconds))
        return {"success": True}, 200

    monkeypatch.setattr(ctas.APIClient, "add_voice_time", fake_add_voice_time)

    ctas.VOICE_SESSIONS.clear()
    ctas.VOICE_SESSIONS[9] = {
        55: datetime.now(timezone.utc) - timedelta(seconds=30),
    }

    async def run():
        cog = ctas.CtasCog(None)
        await cog.flush_all_voice_sessions()

    asyncio.run(run())

    assert calls
    assert calls[0][0] == 9
    assert calls[0][1] == "55"
    assert calls[0][2] >= 25
    assert ctas.VOICE_SESSIONS == {}
