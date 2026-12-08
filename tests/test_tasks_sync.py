"""Tests de la sincronización de tareas/reportes con estado persistente."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import utils.state as state_module
from api_client import APIClient
from cogs import tasks as tasks_module
from cogs.tasks import TasksCog
from config import Config


class _DummyBot:
    def get_channel(self, *_args, **_kwargs):
        return None


def _task(task_id, name="Tarea", points=10, active=True):
    return {
        "id": task_id,
        "name": name,
        "description": "",
        "points": points,
        "repeatable": False,
        "active": active,
    }


def _report(report_id, task_id=1):
    return {
        "id": report_id,
        "discord_user_id": "123",
        "personaje_name": "Kaizer",
        "evidence": None,
        "submitted_at": "2026-12-08T10:00:00+00:00",
        "task": _task(task_id, "Farmear"),
    }


def test_task_and_report_sync(monkeypatch, tmp_path):
    monkeypatch.setattr(state_module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(Config, "TASK_ANNOUNCE_EXISTING", False)

    published_tasks: list[int] = []
    updated_tasks: list[tuple[int, bool]] = []
    published_reports: list[int] = []
    processed_reports: list[int] = []

    async def run():
        cog = TasksCog(_DummyBot())

        async def fake_publish_task(task, entry):
            published_tasks.append(task["id"])
            entry["channel_id"] = "1"
            entry["message_id"] = f"m{task['id']}"

        async def fake_update_task_message(task, entry, force_inactive=False):
            updated_tasks.append((task["id"], force_inactive))
            entry.setdefault("channel_id", "1")
            entry.setdefault("message_id", f"m{task['id']}")

        async def fake_publish_report(report, entry):
            published_reports.append(report["id"])
            entry["channel_id"] = "1"
            entry["message_id"] = f"r{report['id']}"

        async def fake_mark_report_processed(entry):
            processed_reports.append(int(entry["message_id"][1:]))

        monkeypatch.setattr(cog, "publish_task", fake_publish_task)
        monkeypatch.setattr(cog, "update_task_message", fake_update_task_message)
        monkeypatch.setattr(cog, "publish_report", fake_publish_report)
        monkeypatch.setattr(cog, "mark_report_processed", fake_mark_report_processed)

        tasks_state = [[_task(1)], [_task(1), _task(2)], [_task(1), _task(2)]]

        async def fake_get_tasks():
            return tasks_state.pop(0), 200

        async def fake_get_reports():
            return [_report(50, 2)], 200

        monkeypatch.setattr(APIClient, "get_tasks", fake_get_tasks)
        monkeypatch.setattr(APIClient, "get_pending_reports", fake_get_reports)

        # Primer ciclo: registra la tarea existente sin publicarla.
        await cog._sync_tasks()
        assert published_tasks == []

        # Segundo ciclo: publica solo la tarea nueva.
        await cog._sync_tasks()
        assert published_tasks == [2]

        # Tercer ciclo: no duplica.
        await cog._sync_tasks()
        assert published_tasks == [2]

        # Reporte pendiente: se publica una sola vez.
        await cog._sync_reports()
        await cog._sync_reports()
        assert published_reports == [50]

        # El reporte deja de estar pendiente: se marca como procesado.
        async def fake_get_no_reports():
            return [], 200

        monkeypatch.setattr(APIClient, "get_pending_reports", fake_get_no_reports)
        await cog._sync_reports()
        assert processed_reports == [50]

    asyncio.run(run())


def test_task_changes_are_synced(monkeypatch, tmp_path):
    monkeypatch.setattr(state_module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(Config, "TASK_ANNOUNCE_EXISTING", True)

    published: list[int] = []
    updated: list[tuple[int, bool]] = []

    async def run():
        cog = TasksCog(_DummyBot())

        async def fake_publish(task, entry):
            published.append(task["id"])
            entry["channel_id"] = "1"
            entry["message_id"] = f"m{task['id']}"

        async def fake_update(task, entry, force_inactive=False):
            updated.append((task["id"], force_inactive))

        monkeypatch.setattr(cog, "publish_task", fake_publish)
        monkeypatch.setattr(cog, "update_task_message", fake_update)

        responses = [
            [_task(1, points=10)],
            [_task(1, points=25)],
            [],
        ]

        async def fake_get_tasks():
            return responses.pop(0), 200

        monkeypatch.setattr(APIClient, "get_tasks", fake_get_tasks)

        await cog._sync_tasks()      # anuncia existente
        await cog._sync_tasks()      # detecta cambio de puntos
        await cog._sync_tasks()      # detecta desactivación

    asyncio.run(run())

    assert published == [1]
    assert (1, False) in updated  # cambio
    assert (1, True) in updated   # desactivación
