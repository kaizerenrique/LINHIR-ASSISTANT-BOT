"""Tests del embed y utilidades de reequipos."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent.parent))

import discord

from cogs.reequipments import (
    _ids_from_message,
    build_reequipment_embed,
    build_reequipment_view,
)


def _event(**overrides):
    data = {
        "event_id": 987,
        "victim_id": "456",
        "victim_name": "Kaizer",
        "timestamp": "2026-12-08T10:00:00+00:00",
        "kill_area": "Fort Sterling",
        "battle_id": 1234,
        "battle_url": "https://linhir.online/battles/1234",
        "equipment": [
            {
                "slot": "MainHand",
                "item_type": "T8_MAIN_SWORD",
                "name": "Espada ancha",
                "count": 1,
                "quality": 3,
                "image_url": "https://cdn.example/sword.png",
            },
            {
                "slot": "Armor",
                "item_type": "T8_ARMOR_PLATE",
                "name": "Armadura de placas",
                "count": 1,
                "quality": 0,
                "image_url": None,
            },
        ],
    }
    data.update(overrides)
    return data


def test_reequipment_embed():
    embed = build_reequipment_embed(_event())

    assert embed.title == "⚔️ Muerte de miembro de Linhir"
    assert "**Personaje:** Kaizer" in embed.description
    assert "**Batalla:** 1234" in embed.description
    assert "Espada ancha ×1 · Q3" in embed.description
    assert "Armadura de placas ×1" in embed.description
    assert embed.url == "https://linhir.online/battles/1234"
    assert embed.thumbnail.url == "https://cdn.example/sword.png"
    assert "Evento Albion: 987" in embed.footer.text
    assert "Personaje Albion: 456" in embed.footer.text


def test_reequipment_embed_without_equipment():
    embed = build_reequipment_embed(_event(equipment=[]))

    assert "Sin equipo registrado." in embed.description
    assert embed.thumbnail.url is None


def test_reequipment_embed_without_battle():
    embed = build_reequipment_embed(_event(battle_id=None, battle_url=None))

    assert "**Batalla:** Enfrentamiento" in embed.description
    assert embed.url is None


def test_reequipment_view_custom_id():
    async def build():
        return build_reequipment_view(987)

    view = asyncio.run(build())
    assert view is not None
    assert view.children[0].custom_id == "linhir:reequip:request:987"


def test_ids_from_message_footer():
    embed = discord.Embed(title="test")
    embed.set_footer(text="Linhir · Evento Albion: 987 · Personaje Albion: 456")
    message = SimpleNamespace(embeds=[embed])

    event_id, victim_id = _ids_from_message(message)

    assert event_id == 987
    assert victim_id == "456"
