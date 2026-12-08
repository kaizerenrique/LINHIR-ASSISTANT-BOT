"""Tests de los embeds de tareas/reportes y de la paginación."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from cogs.tasks import (
    TaskListView,
    _apply_task_values,
    _entry_from_task,
    _task_changed,
    build_report_embed,
    build_task_embed,
    build_task_view,
)
from config import Config


def _task(**overrides):
    data = {
        "id": 12,
        "name": "Farmear piedra",
        "description": "Recolecta 500 de piedra",
        "points": 15,
        "repeatable": False,
        "active": True,
    }
    data.update(overrides)
    return data


def _report(**overrides):
    data = {
        "id": 34,
        "discord_user_id": "123",
        "personaje_name": "Kaizer",
        "evidence": "https://img.example/captura.png",
        "submitted_at": "2026-12-08T10:00:00+00:00",
        "task": {"id": 12, "name": "Farmear piedra", "points": 15},
    }
    data.update(overrides)
    return data


def _field(embed, name):
    return next(f for f in embed.fields if f.name == name)


def test_task_embed_active():
    embed = build_task_embed(_task())

    assert embed.title == "📌 Tarea #12 — Farmear piedra"
    assert embed.description == "Recolecta 500 de piedra"
    assert embed.color.value == Config.EMBED_COLOR
    assert _field(embed, "🏅 Puntos").value == "**15**"
    assert _field(embed, "🔁 Repetible").value == "❌ No"
    assert _field(embed, "🆔 ID").value == "`12`"


def test_task_embed_no_description():
    embed = build_task_embed(_task(description=None))

    assert embed.description == "*Sin descripción.*"


def test_task_embed_inactive():
    embed = build_task_embed(_task(active=False))

    assert embed.title.startswith("❌ [INACTIVA]")
    assert embed.color.value == 0x6D6D6D
    assert build_task_view(_task(active=False)) is None


def test_task_view_has_report_button():
    async def build():
        return build_task_view(_task())

    view = asyncio.run(build())

    assert view is not None
    assert view.children[0].custom_id == "linhir:task:report:12"
    assert view.children[0].label == "Reportar"


def test_report_embed_pending():
    embed = build_report_embed(_report())

    assert embed.title == "📨 Reporte #34"
    assert "https://img.example/captura.png" in embed.description
    assert "<@123>" in _field(embed, "👤 Reportante").value
    assert "Farmear piedra" in _field(embed, "📌 Tarea").value
    assert _field(embed, "🏅 Puntos").value == "**15**"


def test_report_embed_without_evidence():
    embed = build_report_embed(_report(evidence=None))

    assert embed.description == "*Sin evidencia adjunta.*"


def test_report_embed_approved_with_notes():
    embed = build_report_embed(
        _report(),
        status="approved",
        reviewer_id="999",
        notes="Buen trabajo",
    )

    assert "Aprobado" in embed.title
    assert embed.color.value == 0x5CCB45
    assert "<@999>" in _field(embed, "🛡️ Revisado por").value
    assert _field(embed, "📝 Nota").value == "Buen trabajo"


def test_task_entry_helpers_detect_changes():
    task = _task()
    entry = _entry_from_task(task)

    assert entry["id"] == 12
    assert entry["active"] is True
    assert entry["channel_id"] is None
    assert not _task_changed(entry, task)

    entry["points"] = 30
    assert _task_changed(entry, task)

    _apply_task_values(entry, task)
    assert entry["points"] == 15
    assert not _task_changed(entry, task)


def test_task_list_view_pagination():
    tasks = [_task(id=i, name=f"Tarea {i}") for i in range(1, 13)]

    async def build():
        view = TaskListView(tasks, author_id=1)
        return view, view.build_embed()

    view, first_page = asyncio.run(build())

    assert view.total_pages == 3
    assert len(first_page.fields) == 5
    assert view.prev_page.disabled
    assert not view.next_page.disabled

    view.page = view.total_pages - 1
    view._refresh_buttons()
    assert not view.prev_page.disabled
    assert view.next_page.disabled
    assert len(view.build_embed().fields) == 2
