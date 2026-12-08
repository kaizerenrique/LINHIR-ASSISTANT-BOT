"""Tests del embed y utilidades de cofres."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from cogs.chests import (
    _assignment_text,
    _character_entries,
    _collect_map_options,
    _send_chest_embed,
    build_chests_embed,
)


def _payload():
    return {
        "data": [
            {
                "character": {
                    "id": 1,
                    "name": "Kaizer",
                    "albion_id": "abc123",
                },
                "assignments": [
                    {
                        "chest": {
                            "id": 10,
                            "label": "Cofre 1",
                            "location_description": "Junto a la puerta",
                            "coassigned_characters": [
                                {
                                    "id": 2,
                                    "name": "Ana",
                                    "albion_id": "def456",
                                }
                            ],
                        },
                        "building": {
                            "number": 3,
                            "name": "Casa",
                            "description": "Calle 1",
                            "map_image_url": "https://linhir.test/building.png",
                        },
                        "property": {
                            "name": "Linhir",
                            "type": "ciudad",
                            "description": "Propiedad principal",
                            "map_image_url": "https://linhir.test/property.png",
                        },
                    }
                ],
            }
        ]
    }


def test_character_entries_accepts_member_and_character_shapes():
    assert _character_entries(_payload())[0]["character"]["name"] == "Kaizer"
    assert _character_entries({"data": _payload()["data"][0]})[0]["character"]["name"] == "Kaizer"
    assert _character_entries({"data": []}) == []
    assert _character_entries({"data": None}) == []


def test_assignment_text_includes_coassigned_from_chest():
    text = _assignment_text(_payload()["data"][0]["assignments"])

    assert "Cofre 1" in text
    assert "Casa" in text
    assert "Junto a la puerta" in text
    assert "Ana" in text


def test_assignment_text_empty():
    assert "Sin cofres asignados" in _assignment_text([])


def test_build_chests_embed_single_character():
    embed = build_chests_embed(_payload()["data"], "Kaizer")

    assert embed.title == "🏠 Cofres de Kaizer"
    assert len(embed.fields) == 1
    assert "abc123" in embed.fields[0].name
    assert "Linhir" in embed.fields[0].value
    assert "Ana" in embed.fields[0].value


def test_build_chests_embed_multiple_characters():
    entries = _payload()["data"] * 3
    entries[1] = {
        "character": {"id": 2, "name": "Ana", "albion_id": "def456"},
        "assignments": [],
    }

    embed = build_chests_embed(entries, "Kaizer")

    assert embed.title == "🏠 Cofres de Kaizer"
    assert len(embed.fields) == 3
    assert "Sin cofres asignados" in embed.fields[1].value


def test_build_chests_embed_without_characters():
    embed = build_chests_embed([], "Kaizer")

    assert "No se encontraron personajes" in embed.description


def test_collect_map_options_dedupes_urls():
    entries = _payload()["data"] * 2

    options, extra = _collect_map_options(entries)

    assert extra == 0
    assert len(options) == 2
    assert options[0][1] == "https://linhir.test/property.png"
    assert options[1][1] == "https://linhir.test/building.png"


def test_collect_map_options_caps_at_25():
    assignments = [
        {
            "chest": {"label": f"Cofre {index}"},
            "building": {},
            "property": {
                "name": f"Propiedad {index}",
                "map_image_url": f"https://linhir.test/property-{index}.png",
            },
        }
        for index in range(30)
    ]
    entries = [
        {
            "character": {"name": "Kaizer", "albion_id": "abc123"},
            "assignments": assignments,
        }
    ]

    options, extra = _collect_map_options(entries)

    assert len(options) == 25
    assert extra == 5


class _FakeFollowup:
    def __init__(self):
        self.kwargs = None

    async def send(self, **kwargs):
        self.kwargs = kwargs


class _FakeInteraction:
    def __init__(self):
        self.followup = _FakeFollowup()


def test_send_chest_embed_omits_view_when_none():
    interaction = _FakeInteraction()

    asyncio.run(_send_chest_embed(interaction, object(), None))

    assert "view" not in interaction.followup.kwargs
    assert interaction.followup.kwargs["ephemeral"] is True


def test_send_chest_embed_includes_view_when_present():
    interaction = _FakeInteraction()
    view = object()

    asyncio.run(_send_chest_embed(interaction, object(), view))

    assert interaction.followup.kwargs["view"] is view
