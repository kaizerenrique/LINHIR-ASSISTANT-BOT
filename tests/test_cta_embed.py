"""Tests del embed público de CTA (formato compartido con la web)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from cogs.ctas import _build_weapons_fields, build_cta_embed, build_cta_view
from config import Config


def _cta(**overrides):
    data = {
        "id": 42,
        "title": "ZvZ Rojo",
        "location": "Fort Sterling",
        "status": "scheduled",
        "visibility": "linhir",
        "loot_type": "taxed_split",
        "reminder_minutes": 15,
        "start_time": "2026-12-08T20:00:00+00:00",
        "end_time": "2026-12-08T22:00:00+00:00",
        "image_url": None,
        "paid": False,
        "composition": {
            "name": "ZvZ 20",
            "weapons": [
                {"id": 1, "weapon_name": "Hallowfall", "weapon_icon": "🛡️"},
                {"id": 2, "weapon_name": "Great Holy", "weapon_icon": "✨"},
            ],
        },
        "participants": [
            {
                "discord_user_id": "1",
                "user_name": "Kaizer",
                "composition_weapon_id": 1,
                "status": "confirmed",
            }
        ],
    }
    data.update(overrides)
    return data


def _field(embed, name):
    return next(f for f in embed.fields if f.name == name)


def test_scheduled_embed_uses_web_format():
    embed = build_cta_embed(_cta())

    assert embed.title == "⚔️ ZvZ Rojo"
    assert "**Ocupación:** `1/2` armas reservadas por staff" in embed.description
    assert "🔒 Reservado · ⚪ Disponible para unirse con el botón" in embed.description
    assert embed.color.value == Config.EMBED_COLOR
    assert embed.timestamp is not None

    assert _field(embed, "⏰ Inicio").value.startswith("<t:")
    assert _field(embed, "🏁 Fin").value.startswith("<t:")
    assert _field(embed, "🔔 Recordatorio").value == "15 min antes"

    armas = _field(embed, "⚔️ Armas y asignación (1/2)")
    assert "🔒 **Kaizer**" in armas.value
    assert "⚪ *disponible*" in armas.value
    assert "` 1.`" in armas.value
    assert "` 2.`" in armas.value

    assert embed.footer.text == "Linhir · CTA gestionada por staff"
    assert embed.footer.icon_url.endswith("/imagenes/escudo_512x512.png")


def test_cancelled_embed_has_no_view():
    cta = _cta(status="cancelled")
    embed = build_cta_embed(cta)

    assert embed.title.startswith("❌ [CANCELADA]")
    assert embed.color.value == 0x6D6D6D
    assert "ha sido CANCELADA" in embed.description
    assert build_cta_view(cta) is None


def test_completed_embed_has_no_view():
    cta = _cta(status="completed")
    embed = build_cta_embed(cta)

    assert embed.title.startswith("✅ [COMPLETADA]")
    assert embed.color.value == 0x5CCB45
    assert "**Ocupación final:** `1/2`" in embed.description
    assert build_cta_view(cta) is None


def test_composition_without_weapons():
    embed = build_cta_embed(_cta(composition={"name": "Vacía", "weapons": []}))

    field = _field(embed, "⚔️ Armas y asignación (0/0)")
    assert field.value == "*Sin armas definidas*"


def test_absent_participant_does_not_occupy_weapon():
    cta = _cta(
        participants=[
            {
                "discord_user_id": "1",
                "user_name": "Kaizer",
                "composition_weapon_id": None,
                "status": "absent",
            }
        ]
    )
    embed = build_cta_embed(cta)

    assert _field(embed, "⚔️ Armas y asignación (0/2)").value.count("⚪ *disponible*") == 2


def test_weapon_fields_respect_discord_limit():
    weapons = [
        {"id": i, "weapon_name": "Arma muy larga " * 3, "weapon_icon": "⚔️"}
        for i in range(1, 121)
    ]
    fields, assigned, total = _build_weapons_fields(weapons, {})

    assert assigned == 0
    assert total == 120
    assert len(fields) > 1
    assert all(len(value) <= 1024 for _, value in fields)
    assert all("Armas y asignación (0/120)" in name for name, _ in fields)
    assert " (1/" in fields[0][0]


def test_long_title_is_truncated():
    embed = build_cta_embed(_cta(title="A" * 400))

    assert len(embed.title) <= 253
    assert embed.title.endswith("…")
