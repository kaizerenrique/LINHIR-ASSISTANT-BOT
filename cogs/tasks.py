"""Cog de tareas y reportes de tareas integrado con la web.

La web es la fuente de verdad: todas las operaciones usan /api/bot/*.

Responsabilidades:
  - Publicar tareas activas en TASK_CHANNEL_ID con botón "Reportar".
  - Mantener los mensajes sincronizados (edición / desactivación).
  - Publicar reportes pendientes en TASK_REVIEW_CHANNEL_ID con botones
    Aprobar / Rechazar.
  - Deduplicar por estado en disco (state/tasks_panel.json).

Los DMs de aprobación/rechazo los envía la web; este cog NO los duplica.
"""

import asyncio
import logging
import re
import time
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands, tasks

from api_client import APIClient, AuthenticationError, AuthorizationError
from config import Config
from utils.helpers import format_number, is_officer
from utils.state import load_state, save_state

logger = logging.getLogger(__name__)

STATE_FILE = "tasks_panel.json"

REPORT_BTN_RE = re.compile(r"^linhir:task:report:(\d+)$")
APPROVE_BTN_RE = re.compile(r"^linhir:task:approve:(\d+)$")
REJECT_BTN_RE = re.compile(r"^linhir:task:reject:(\d+)$")

_FIELD_MAX = 1024
_TASK_CACHE_TTL = 60
_MAX_REPORTS_PER_CYCLE = 15

# Cache compartido entre autocompletado y comandos.
_tasks_cache: list[dict] = []
_tasks_cache_ts: float = 0.0


# ===================================================================== #
#                            Helpers                                    #
# ===================================================================== #

def _parse_ts(value) -> str:
    """Convierte fecha ISO/número a marca de tiempo relativa de Discord."""
    if value in (None, ""):
        return "—"
    try:
        if isinstance(value, (int, float)):
            return f"<t:{int(value)}:R>"
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return f"<t:{int(dt.timestamp())}:R>"
    except (ValueError, TypeError):
        return str(value)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _task_values(task: dict) -> dict:
    """Campos de la tarea que se sincronizan con el mensaje de Discord."""
    return {
        "name": task.get("name") or "",
        "points": int(task.get("points") or 0),
        "description": task.get("description") or "",
        "repeatable": bool(task.get("repeatable")),
        "active": bool(task.get("active", True)),
    }


def _entry_from_task(task: dict) -> dict:
    return {
        "id": int(task.get("id") or 0),
        **_task_values(task),
        "channel_id": None,
        "message_id": None,
        "seed": False,
    }


def _task_changed(entry: dict, task: dict) -> bool:
    values = _task_values(task)
    return any(entry.get(key) != value for key, value in values.items())


def _apply_task_values(entry: dict, task: dict) -> None:
    entry.update(_task_values(task))
    entry["seed"] = False


async def fetch_tasks_cached(force: bool = False) -> list[dict]:
    """Lista de tareas activas con caché corto para autocompletado."""
    global _tasks_cache, _tasks_cache_ts

    now = time.time()
    if not force and _tasks_cache and (now - _tasks_cache_ts) < _TASK_CACHE_TTL:
        return _tasks_cache

    try:
        result, status = await APIClient.get_tasks()
    except (AuthenticationError, AuthorizationError):
        return _tasks_cache

    if status == 200 and isinstance(result, list):
        _tasks_cache = [t for t in result if isinstance(t, dict)]
        _tasks_cache_ts = now

    return _tasks_cache


def invalidate_tasks_cache() -> None:
    global _tasks_cache_ts
    _tasks_cache_ts = 0.0


async def task_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """Autocompleta tareas activas para /tarea reportar."""
    tasks = await fetch_tasks_cached()
    current_lower = current.lower().strip()

    choices: list[app_commands.Choice[str]] = []
    for task in tasks:
        label = (
            f"#{task.get('id')} — {task.get('name', '—')} "
            f"({task.get('points', 0)} pts)"
        )
        if current_lower and current_lower not in label.lower():
            continue
        choices.append(
            app_commands.Choice(name=_truncate(label, 100), value=str(task.get("id")))
        )
        if len(choices) >= 25:
            break
    return choices


# ===================================================================== #
#                         Constructores                                 #
# ===================================================================== #

def build_task_embed(task: dict, active: bool | None = None) -> discord.Embed:
    """Embed público de una tarea."""
    task_id = task.get("id", "?")
    name = _truncate(task.get("name") or "—", 240)
    points = int(task.get("points") or 0)
    repeatable = bool(task.get("repeatable"))
    description = (task.get("description") or "").strip()
    is_active = bool(task.get("active", True)) if active is None else active

    if is_active:
        title = f"📌 Tarea #{task_id} — {name}"
        color = Config.EMBED_COLOR
    else:
        title = f"❌ [INACTIVA] {name}"
        color = 0x6D6D6D

    embed = discord.Embed(
        title=_truncate(title, 256),
        description=_truncate(description or "*Sin descripción.*", 4000),
        color=color,
    )
    embed.add_field(
        name="🏅 Puntos",
        value=f"**{format_number(points)}**",
        inline=True,
    )
    embed.add_field(
        name="🔁 Repetible",
        value="✅ Sí" if repeatable else "❌ No",
        inline=True,
    )
    embed.add_field(name="🆔 ID", value=f"`{task_id}`", inline=True)
    embed.set_footer(text=f"{Config.GUILD_NAME} · Tareas del gremio")
    return embed


def build_report_embed(
    report: dict,
    status: str = "pending",
    reviewer_id: str | None = None,
    notes: str | None = None,
) -> discord.Embed:
    """Embed de un reporte de tarea (pendiente/procesado)."""
    task = report.get("task") or {}
    report_id = report.get("id", "?")
    user_id = str(report.get("discord_user_id") or "")
    personaje = report.get("personaje_name") or user_id
    evidence = (report.get("evidence") or "").strip()

    colors = {
        "pending": Config.EMBED_ACCENT,
        "approved": 0x5CCB45,
        "rejected": 0xFF5252,
        "processed": 0x6D6D6D,
    }
    icons = {
        "pending": "📨",
        "approved": "✅",
        "rejected": "❌",
        "processed": "🗂️",
    }
    labels = {
        "pending": f"Reporte #{report_id}",
        "approved": f"Reporte #{report_id} — Aprobado",
        "rejected": f"Reporte #{report_id} — Rechazado",
        "processed": f"Reporte #{report_id} — Procesado",
    }

    embed = discord.Embed(
        title=_truncate(
            f"{icons.get(status, '📨')} {labels.get(status, f'Reporte #{report_id}')}",
            256,
        ),
        description=_truncate(evidence or "*Sin evidencia adjunta.*", 3500),
        color=colors.get(status, Config.EMBED_ACCENT),
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(
        name="👤 Reportante",
        value=_truncate(f"<@{user_id}>\n{personaje}" if user_id else str(personaje), _FIELD_MAX),
        inline=True,
    )
    embed.add_field(
        name="📌 Tarea",
        value=_truncate(f"`#{task.get('id', '?')}` {task.get('name', '—')}", _FIELD_MAX),
        inline=True,
    )
    embed.add_field(
        name="🏅 Puntos",
        value=f"**{format_number(int(task.get('points') or 0))}**",
        inline=True,
    )
    embed.add_field(
        name="🕒 Enviado",
        value=_parse_ts(report.get("submitted_at")),
        inline=True,
    )
    if reviewer_id:
        embed.add_field(
            name="🛡️ Revisado por",
            value=f"<@{reviewer_id}>",
            inline=True,
        )
    if notes:
        embed.add_field(
            name="📝 Nota",
            value=_truncate(str(notes), _FIELD_MAX),
            inline=False,
        )
    embed.set_footer(text=f"{Config.GUILD_NAME} · Revisión de tareas")
    return embed


class TaskReportView(discord.ui.View):
    """Vista visual del botón Reportar (la lógica vive en on_interaction)."""

    def __init__(self, task_id: int):
        super().__init__(timeout=None)
        self.report_btn.custom_id = f"linhir:task:report:{task_id}"

    @discord.ui.button(label="Reportar", style=discord.ButtonStyle.success, emoji="📝", row=0)
    async def report_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Callback no ejecutado: la lógica está en on_interaction
        pass


class ReportReviewView(discord.ui.View):
    """Vista visual de los botones Aprobar / Rechazar."""

    def __init__(self, report_id: int):
        super().__init__(timeout=None)
        self.approve_btn.custom_id = f"linhir:task:approve:{report_id}"
        self.reject_btn.custom_id = f"linhir:task:reject:{report_id}"

    @discord.ui.button(label="Aprobar", style=discord.ButtonStyle.success, emoji="✅", row=0)
    async def approve_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Callback no ejecutado: la lógica está en on_interaction
        pass

    @discord.ui.button(label="Rechazar", style=discord.ButtonStyle.danger, emoji="❌", row=0)
    async def reject_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Callback no ejecutado: la lógica está en on_interaction
        pass


def build_task_view(task: dict) -> TaskReportView | None:
    if not bool(task.get("active", True)):
        return None
    try:
        return TaskReportView(int(task["id"]))
    except (KeyError, TypeError, ValueError):
        return None


def build_report_view(report_id) -> ReportReviewView | None:
    try:
        return ReportReviewView(int(report_id))
    except (TypeError, ValueError):
        return None


# ===================================================================== #
#                     Paginación del listado                            #
# ===================================================================== #

class TaskListView(discord.ui.View):
    """Listado efímero paginado de tareas activas."""

    PER_PAGE = 5

    def __init__(self, tasks: list[dict], author_id: int, page: int = 0):
        super().__init__(timeout=180)
        self.tasks = tasks
        self.author_id = author_id
        self.page = max(0, min(page, self.total_pages - 1))
        self._refresh_buttons()

    @property
    def total_pages(self) -> int:
        return max(1, (len(self.tasks) + self.PER_PAGE - 1) // self.PER_PAGE)

    def _refresh_buttons(self) -> None:
        self.prev_page.disabled = self.page <= 0
        self.next_page.disabled = self.page >= self.total_pages - 1

    def build_embed(self) -> discord.Embed:
        start = self.page * self.PER_PAGE
        chunk = self.tasks[start:start + self.PER_PAGE]

        embed = discord.Embed(
            title="📋 Tareas activas",
            description=(
                f"Página **{self.page + 1}/{self.total_pages}** · "
                f"{len(self.tasks)} tarea(s) disponible(s)"
            ),
            color=Config.EMBED_COLOR,
        )
        for task in chunk:
            description = (task.get("description") or "").strip()
            value = (
                f"🏅 **{format_number(int(task.get('points') or 0))} pts** · "
                f"🔁 {'Sí' if task.get('repeatable') else 'No'}"
            )
            if description:
                value += f"\n📝 {_truncate(description, 180)}"
            embed.add_field(
                name=_truncate(f"#{task.get('id')} — {task.get('name', '—')}", 256),
                value=_truncate(value, _FIELD_MAX),
                inline=False,
            )

        embed.set_footer(text="Usa /tarea reportar para enviar tu evidencia.")
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "❌ Solo quien ejecutó el comando puede navegar.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="◀ Anterior", style=discord.ButtonStyle.secondary, row=0)
    async def prev_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = max(0, self.page - 1)
        self._refresh_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Siguiente ▶", style=discord.ButtonStyle.secondary, row=0)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = min(self.total_pages - 1, self.page + 1)
        self._refresh_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


# ===================================================================== #
#                            Modales                                    #
# ===================================================================== #

class ReportTaskModal(discord.ui.Modal, title="Reportar tarea"):
    evidencia: discord.ui.TextInput = discord.ui.TextInput(
        label="Evidencia (opcional)",
        style=discord.TextStyle.paragraph,
        placeholder="Enlace a captura, descripción de lo realizado...",
        required=False,
        max_length=1000,
    )

    def __init__(self, task_id: int):
        super().__init__()
        self.task_id = task_id

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)

        tasks = await fetch_tasks_cached()
        task = next(
            (t for t in tasks if int(t.get("id", -1)) == self.task_id),
            {},
        )
        task_name = task.get("name") or f"Tarea #{self.task_id}"

        evidence = str(self.evidencia).strip() or None
        try:
            result, status = await APIClient.create_report(
                task_id=self.task_id,
                discord_user_id=str(interaction.user.id),
                evidence=evidence,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status not in (200, 201) or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo enviar el reporte."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        embed = discord.Embed(
            title="✅ Reporte enviado",
            description=(
                f"Tu reporte para **#{self.task_id} — "
                f"{task_name}** quedó pendiente de revisión."
            ),
            color=0x5CCB45,
        )
        if evidence:
            embed.add_field(
                name="📎 Evidencia",
                value=_truncate(evidence, _FIELD_MAX),
                inline=False,
            )
        embed.set_footer(text="Recibirás un DM cuando la web procese tu reporte.")
        await interaction.followup.send(embed=embed, ephemeral=True)


class RejectReportModal(discord.ui.Modal, title="Rechazar reporte"):
    motivo: discord.ui.TextInput = discord.ui.TextInput(
        label="Motivo del rechazo",
        style=discord.TextStyle.paragraph,
        placeholder="Explica al miembro por qué se rechaza el reporte...",
        required=True,
        max_length=500,
    )

    def __init__(
        self,
        cog: "TasksCog",
        report_id: int,
        channel_id: int | None,
        message_id: int | None,
    ):
        super().__init__()
        self.cog = cog
        self.report_id = report_id
        self.channel_id = channel_id
        self.message_id = message_id

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)

        try:
            report = await self.cog.find_pending_report(self.report_id)
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if report is None:
            await interaction.followup.send(
                "⚠️ Este reporte ya fue procesado.", ephemeral=True
            )
            return

        reason = str(self.motivo).strip()
        try:
            result, status = await APIClient.reject_report(
                report_id=self.report_id,
                reviewer_discord_id=str(interaction.user.id),
                reason=reason,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo rechazar el reporte."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        await self.cog.edit_report_message(
            report=report,
            status="rejected",
            reviewer_id=str(interaction.user.id),
            notes=reason,
            channel_id=self.channel_id,
            message_id=self.message_id,
        )
        await self.cog.remove_report_state(self.report_id)

        await interaction.followup.send(
            f"❌ Reporte #{self.report_id} rechazado. "
            "La web gestiona el aviso por DM al miembro.",
            ephemeral=True,
        )


# ===================================================================== #
#                              Cog                                      #
# ===================================================================== #

class TasksCog(commands.Cog):
    """Tareas, reportes y su publicación en Discord."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._state_lock = asyncio.Lock()
        self._warned_task_channel = False
        self._warned_review_channel = False

    # ------------------------------------------------------------------ #
    #                       Ciclo de vida                                  #
    # ------------------------------------------------------------------ #

    async def cog_load(self):
        self.task_sync_loop.start()
        self.report_sync_loop.start()

    async def cog_unload(self):
        self.task_sync_loop.cancel()
        self.report_sync_loop.cancel()

    # ------------------------------------------------------------------ #
    #                       Estado persistente                             #
    # ------------------------------------------------------------------ #

    def _load_panel_state(self) -> dict:
        state = load_state(STATE_FILE, {})
        if not isinstance(state, dict):
            state = {}
        state.setdefault("initialized", False)
        state.setdefault("tasks", {})
        state.setdefault("reports", {})
        return state

    def _save_panel_state(self, state: dict) -> None:
        save_state(STATE_FILE, state)

    async def remove_report_state(self, report_id: int) -> None:
        async with self._state_lock:
            state = self._load_panel_state()
            if state["reports"].pop(str(report_id), None) is not None:
                self._save_panel_state(state)

    # ------------------------------------------------------------------ #
    #                       Canales                                        #
    # ------------------------------------------------------------------ #

    def tasks_channel(self):
        if not Config.TASK_CHANNEL_ID:
            if not self._warned_task_channel:
                logger.warning("TASK_CHANNEL_ID no configurado; las tareas no se publicarán.")
                self._warned_task_channel = True
            return None
        channel = self.bot.get_channel(Config.TASK_CHANNEL_ID)
        if channel is None and not self._warned_task_channel:
            logger.warning("Canal de tareas %s no encontrado.", Config.TASK_CHANNEL_ID)
            self._warned_task_channel = True
        return channel

    def reports_channel(self):
        if not Config.TASK_REVIEW_CHANNEL_ID:
            if not self._warned_review_channel:
                logger.warning(
                    "TASK_REVIEW_CHANNEL_ID no configurado; los reportes no se publicarán."
                )
                self._warned_review_channel = True
            return None
        channel = self.bot.get_channel(Config.TASK_REVIEW_CHANNEL_ID)
        if channel is None and not self._warned_review_channel:
            logger.warning(
                "Canal de revisión %s no encontrado.", Config.TASK_REVIEW_CHANNEL_ID
            )
            self._warned_review_channel = True
        return channel

    # ------------------------------------------------------------------ #
    #                  Publicación / edición de tareas                     #
    # ------------------------------------------------------------------ #

    async def publish_task(self, task: dict, entry: dict) -> None:
        channel = self.tasks_channel()
        if channel is None:
            return
        try:
            message = await channel.send(
                embed=build_task_embed(task),
                view=build_task_view(task),
            )
            entry["channel_id"] = str(channel.id)
            entry["message_id"] = str(message.id)
            entry["seed"] = False
        except discord.HTTPException as exc:
            logger.warning("No se pudo publicar la tarea #%s: %s", task.get("id"), exc)

    async def update_task_message(
        self,
        task: dict,
        entry: dict,
        force_inactive: bool = False,
    ) -> None:
        active = (not force_inactive) and bool(task.get("active", True))

        if not entry.get("message_id"):
            if active:
                await self.publish_task(task, entry)
            return

        channel = None
        if entry.get("channel_id"):
            channel = self.bot.get_channel(int(entry["channel_id"]))
        channel = channel or self.tasks_channel()
        if channel is None:
            return

        try:
            message = await channel.fetch_message(int(entry["message_id"]))
            await message.edit(
                embed=build_task_embed(task, active=active),
                view=build_task_view(task) if active else None,
            )
        except discord.NotFound:
            entry["message_id"] = None
            entry["channel_id"] = None
            if active:
                await self.publish_task(task, entry)
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning(
                "No se pudo editar el mensaje de la tarea #%s: %s", task.get("id"), exc
            )

    # ------------------------------------------------------------------ #
    #                  Publicación / edición de reportes                   #
    # ------------------------------------------------------------------ #

    async def publish_report(self, report: dict, entry: dict) -> None:
        channel = self.reports_channel()
        if channel is None:
            return
        try:
            message = await channel.send(
                embed=build_report_embed(report),
                view=build_report_view(report.get("id")),
            )
            entry["channel_id"] = str(channel.id)
            entry["message_id"] = str(message.id)
        except discord.HTTPException as exc:
            logger.warning("No se pudo publicar el reporte #%s: %s", report.get("id"), exc)

    async def mark_report_processed(self, entry: dict) -> None:
        channel = None
        if entry.get("channel_id"):
            channel = self.bot.get_channel(int(entry["channel_id"]))
        channel = channel or self.reports_channel()
        if channel is None or not entry.get("message_id"):
            return

        try:
            message = await channel.fetch_message(int(entry["message_id"]))
            if message.embeds:
                embed = message.embeds[0]
                embed.title = _truncate(f"🗂️ {embed.title} — Procesado", 256)
                embed.color = discord.Color(0x6D6D6D)
                await message.edit(embed=embed, view=None)
            else:
                await message.edit(view=None)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("No se pudo actualizar el reporte publicado: %s", exc)

    async def edit_report_message(
        self,
        report: dict,
        status: str,
        reviewer_id: str | None,
        notes: str | None,
        channel_id: int | None,
        message_id: int | None,
    ) -> None:
        channel = self.bot.get_channel(channel_id) if channel_id else self.reports_channel()
        if channel is None or not message_id:
            return
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(
                embed=build_report_embed(
                    report,
                    status=status,
                    reviewer_id=reviewer_id,
                    notes=notes,
                ),
                view=None,
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("No se pudo editar el reporte #%s: %s", report.get("id"), exc)

    async def _edit_report_from_state(
        self,
        report: dict,
        status: str,
        reviewer_id: str | None,
        notes: str | None,
    ) -> None:
        """Edita el mensaje de revisión si el reporte está en el estado."""
        async with self._state_lock:
            entry = dict(
                self._load_panel_state()["reports"].get(str(report.get("id")), {})
            )
        if not entry:
            return
        try:
            channel_id = int(entry["channel_id"]) if entry.get("channel_id") else None
            message_id = int(entry["message_id"]) if entry.get("message_id") else None
        except (TypeError, ValueError):
            return
        await self.edit_report_message(
            report=report,
            status=status,
            reviewer_id=reviewer_id,
            notes=notes,
            channel_id=channel_id,
            message_id=message_id,
        )

    # ------------------------------------------------------------------ #
    #                    Sincronización periódica                          #
    # ------------------------------------------------------------------ #

    @tasks.loop(seconds=max(15, Config.TASK_POLL_SECONDS))
    async def task_sync_loop(self):
        await self._sync_tasks()

    @task_sync_loop.before_loop
    async def before_task_sync(self):
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=max(15, Config.TASK_POLL_SECONDS))
    async def report_sync_loop(self):
        await self._sync_reports()

    @report_sync_loop.before_loop
    async def before_report_sync(self):
        await self.bot.wait_until_ready()

    async def _sync_tasks(self):
        try:
            result, status = await APIClient.get_tasks()
        except (AuthenticationError, AuthorizationError) as exc:
            logger.error("Sin permisos para listar tareas: %s", exc)
            return
        except Exception:
            logger.exception("Error consultando tareas")
            return

        if status != 200 or not isinstance(result, list):
            logger.warning("GET /tasks devolvió status=%s", status)
            return

        active_tasks = [
            task for task in result
            if isinstance(task, dict) and task.get("id") is not None
        ]

        async with self._state_lock:
            state = self._load_panel_state()

            if not state.get("initialized"):
                state["initialized"] = True
                if not Config.TASK_ANNOUNCE_EXISTING:
                    for task in active_tasks:
                        entry = _entry_from_task(task)
                        entry["seed"] = True
                        state["tasks"][str(task["id"])] = entry
                    self._save_panel_state(state)
                    logger.info(
                        "Registradas %d tareas existentes sin anunciar.", len(active_tasks)
                    )
                    return

            active_by_id = {int(task["id"]): task for task in active_tasks}
            changed = False

            for task_id, task in active_by_id.items():
                key = str(task_id)
                entry = state["tasks"].get(key)

                if entry is None:
                    entry = _entry_from_task(task)
                    entry["id"] = task_id
                    state["tasks"][key] = entry
                    await self.publish_task(task, entry)
                    self._save_panel_state(state)
                    changed = True
                    await asyncio.sleep(0.8)
                    continue

                needs_publish = (
                    not entry.get("message_id") and not entry.get("seed", False)
                )
                if (
                    entry.get("active") is False
                    or _task_changed(entry, task)
                    or needs_publish
                ):
                    _apply_task_values(entry, task)
                    entry["active"] = True
                    await self.update_task_message(task, entry)
                    self._save_panel_state(state)
                    changed = True
                    await asyncio.sleep(0.8)

            for key, entry in list(state["tasks"].items()):
                try:
                    task_id = int(key)
                except (TypeError, ValueError):
                    continue
                if task_id in active_by_id:
                    continue
                if entry.get("active", True):
                    entry["active"] = False
                    await self.update_task_message(
                        {"id": task_id, **entry}, entry, force_inactive=True
                    )
                    self._save_panel_state(state)
                    changed = True
                    await asyncio.sleep(0.8)

            if changed:
                self._save_panel_state(state)

    async def _sync_reports(self):
        try:
            result, status = await APIClient.get_pending_reports()
        except (AuthenticationError, AuthorizationError) as exc:
            logger.error("Sin permisos para listar reportes: %s", exc)
            return
        except Exception:
            logger.exception("Error consultando reportes")
            return

        if status != 200 or not isinstance(result, list):
            logger.warning("GET /reports/pending devolvió status=%s", status)
            return

        pending = [
            report for report in result
            if isinstance(report, dict) and report.get("id") is not None
        ]
        pending_by_id = {int(report["id"]): report for report in pending}

        async with self._state_lock:
            state = self._load_panel_state()
            changed = False
            announced = 0

            for report_id, report in pending_by_id.items():
                key = str(report_id)
                if key in state["reports"]:
                    continue
                if announced >= _MAX_REPORTS_PER_CYCLE:
                    break
                entry: dict = {}
                await self.publish_report(report, entry)
                if entry:
                    state["reports"][key] = entry
                    self._save_panel_state(state)
                    changed = True
                announced += 1
                await asyncio.sleep(0.8)

            for key, entry in list(state["reports"].items()):
                try:
                    report_id = int(key)
                except (TypeError, ValueError):
                    continue
                if report_id not in pending_by_id:
                    await self.mark_report_processed(entry)
                    del state["reports"][key]
                    self._save_panel_state(state)
                    changed = True

            if changed:
                self._save_panel_state(state)

    # ------------------------------------------------------------------ #
    #                     Listener de botones                              #
    # ------------------------------------------------------------------ #

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type != discord.InteractionType.component:
            return

        custom_id = interaction.data.get("custom_id", "") if interaction.data else ""

        match = REPORT_BTN_RE.match(custom_id)
        if match:
            await self._open_report_modal(interaction, int(match.group(1)))
            return

        match = APPROVE_BTN_RE.match(custom_id)
        if match:
            await self._approve_report(interaction, int(match.group(1)))
            return

        match = REJECT_BTN_RE.match(custom_id)
        if match:
            await self._open_reject_modal(interaction, int(match.group(1)))
            return

    async def find_pending_report(self, report_id: int) -> dict | None:
        result, status = await APIClient.get_pending_reports()
        if status != 200 or not isinstance(result, list):
            return None
        for report in result:
            if not isinstance(report, dict):
                continue
            current_id = report.get("id")
            if current_id is not None and int(current_id) == report_id:
                return report
        return None

    async def _open_report_modal(self, interaction: discord.Interaction, task_id: int):
        # Sin llamadas HTTP antes del modal: Discord exige responder en 3 s.
        await interaction.response.send_modal(ReportTaskModal(task_id))

    async def _approve_report(self, interaction: discord.Interaction, report_id: int):
        await interaction.response.defer(ephemeral=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        try:
            report = await self.find_pending_report(report_id)
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if report is None:
            if interaction.message:
                try:
                    await interaction.message.edit(view=None)
                except discord.HTTPException:
                    pass
            await interaction.followup.send(
                "⚠️ Este reporte ya fue procesado.", ephemeral=True
            )
            return

        try:
            result, status = await APIClient.approve_report(
                report_id=report_id,
                reviewer_discord_id=str(interaction.user.id),
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status == 200 and result.get("success"):
            if interaction.message:
                try:
                    await interaction.message.edit(
                        embed=build_report_embed(
                            report,
                            status="approved",
                            reviewer_id=str(interaction.user.id),
                        ),
                        view=None,
                    )
                except discord.HTTPException:
                    pass
            await self.remove_report_state(report_id)
            await interaction.followup.send(
                f"✅ Reporte #{report_id} aprobado. "
                "La web otorgó los puntos y gestiona el DM.",
                ephemeral=True,
            )
            return

        message = (
            result.get("message")
            or result.get("reason")
            or result.get("error")
            or "No se pudo aprobar el reporte."
        )
        if status == 409 and interaction.message:
            try:
                await interaction.message.edit(view=None)
            except discord.HTTPException:
                pass
        await interaction.followup.send(f"❌ {message}", ephemeral=True)

    async def _open_reject_modal(self, interaction: discord.Interaction, report_id: int):
        if not await is_officer(interaction):
            await interaction.response.send_message(
                "❌ Solo oficiales.", ephemeral=True
            )
            return

        # Sin llamadas HTTP antes del modal: Discord exige responder en 3 s.
        channel_id = interaction.channel_id
        message_id = interaction.message.id if interaction.message else None
        await interaction.response.send_modal(
            RejectReportModal(self, report_id, channel_id, message_id)
        )

    # ------------------------------------------------------------------ #
    #                        Grupo /tarea                                  #
    # ------------------------------------------------------------------ #

    tarea_group = app_commands.Group(
        name="tarea",
        description="Tareas del gremio: listar, reportar y gestionar",
    )

    @tarea_group.command(name="listar", description="Muestra las tareas activas del gremio")
    async def listar(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)

        try:
            result, status = await APIClient.get_tasks()
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not isinstance(result, list):
            await interaction.followup.send(
                "❌ No se pudieron consultar las tareas.", ephemeral=True
            )
            return

        tasks = [t for t in result if isinstance(t, dict) and t.get("id") is not None]
        if not tasks:
            await interaction.followup.send(
                "📭 No hay tareas activas en este momento.", ephemeral=True
            )
            return

        view = TaskListView(tasks, interaction.user.id)
        await interaction.followup.send(
            embed=view.build_embed(), view=view, ephemeral=True
        )

    @tarea_group.command(name="reportar", description="Reporta que completaste una tarea")
    @app_commands.describe(
        tarea="Tarea completada",
        evidencia="Enlace o descripción de la evidencia (opcional)",
    )
    @app_commands.autocomplete(tarea=task_autocomplete)
    async def reportar(
        self,
        interaction: discord.Interaction,
        tarea: str,
        evidencia: str | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        try:
            task_id = int(tarea)
        except (TypeError, ValueError):
            await interaction.followup.send(
                "❌ Selecciona una tarea válida del autocompletado.", ephemeral=True
            )
            return

        tasks = await fetch_tasks_cached()
        task = next((t for t in tasks if int(t.get("id", -1)) == task_id), None)
        task_name = (task or {}).get("name") or f"Tarea #{task_id}"

        try:
            result, status = await APIClient.create_report(
                task_id=task_id,
                discord_user_id=str(interaction.user.id),
                evidence=(evidencia or "").strip() or None,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status not in (200, 201) or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo enviar el reporte."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        embed = discord.Embed(
            title="✅ Reporte enviado",
            description=(
                f"Tu reporte para **#{task_id} — {task_name}** "
                "quedó pendiente de revisión."
            ),
            color=0x5CCB45,
        )
        if evidencia:
            embed.add_field(
                name="📎 Evidencia",
                value=_truncate(evidencia, _FIELD_MAX),
                inline=False,
            )
        embed.set_footer(text="Recibirás un DM cuando la web procese tu reporte.")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @tarea_group.command(
        name="pendientes",
        description="[Oficiales] Muestra los reportes pendientes de revisión",
    )
    async def pendientes(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        try:
            result, status = await APIClient.get_pending_reports()
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not isinstance(result, list):
            await interaction.followup.send(
                "❌ No se pudieron consultar los reportes.", ephemeral=True
            )
            return

        if not result:
            await interaction.followup.send(
                "📭 No hay reportes pendientes.", ephemeral=True
            )
            return

        embed = discord.Embed(
            title="📨 Reportes pendientes",
            description=f"{len(result)} reporte(s) esperando revisión.",
            color=Config.EMBED_ACCENT,
        )
        for report in result[:10]:
            task = report.get("task") or {}
            user_id = str(report.get("discord_user_id") or "")
            evidence = (report.get("evidence") or "").strip()
            value = (
                f"👤 <@{user_id}> ({report.get('personaje_name') or user_id})\n"
                f"🏅 {format_number(int(task.get('points') or 0))} pts · "
                f"🕒 {_parse_ts(report.get('submitted_at'))}"
            )
            if evidence:
                value += f"\n📎 {_truncate(evidence, 200)}"
            embed.add_field(
                name=_truncate(f"#{report.get('id')} · {task.get('name', '—')}", 256),
                value=_truncate(value, _FIELD_MAX),
                inline=False,
            )
        if len(result) > 10:
            embed.set_footer(
                text=f"Mostrando 10 de {len(result)} · revisa el canal de revisión."
            )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @tarea_group.command(
        name="aprobar",
        description="[Oficiales] Aprueba un reporte por ID",
    )
    @app_commands.describe(
        reporte_id="ID del reporte",
        notas="Nota opcional para el miembro",
    )
    async def aprobar(
        self,
        interaction: discord.Interaction,
        reporte_id: int,
        notas: str | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        try:
            report = await self.find_pending_report(reporte_id)
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if report is None:
            await interaction.followup.send(
                "⚠️ Este reporte ya fue procesado o no existe.", ephemeral=True
            )
            return

        try:
            result, status = await APIClient.approve_report(
                report_id=reporte_id,
                reviewer_discord_id=str(interaction.user.id),
                notes=(notas or "").strip() or None,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo aprobar el reporte."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        await self._edit_report_from_state(
            report,
            status="approved",
            reviewer_id=str(interaction.user.id),
            notes=(notas or "").strip() or None,
        )
        await self.remove_report_state(reporte_id)
        await interaction.followup.send(
            f"✅ Reporte #{reporte_id} aprobado. "
            "La web otorgó los puntos y gestiona el DM.",
            ephemeral=True,
        )

    @tarea_group.command(
        name="rechazar",
        description="[Oficiales] Rechaza un reporte por ID",
    )
    @app_commands.describe(
        reporte_id="ID del reporte",
        motivo="Motivo del rechazo",
    )
    async def rechazar(
        self,
        interaction: discord.Interaction,
        reporte_id: int,
        motivo: str,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        reason = motivo.strip()
        if not reason:
            await interaction.followup.send("❌ El motivo es obligatorio.", ephemeral=True)
            return

        try:
            report = await self.find_pending_report(reporte_id)
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if report is None:
            await interaction.followup.send(
                "⚠️ Este reporte ya fue procesado o no existe.", ephemeral=True
            )
            return

        try:
            result, status = await APIClient.reject_report(
                report_id=reporte_id,
                reviewer_discord_id=str(interaction.user.id),
                reason=reason,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo rechazar el reporte."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        await self._edit_report_from_state(
            report,
            status="rejected",
            reviewer_id=str(interaction.user.id),
            notes=reason,
        )
        await self.remove_report_state(reporte_id)
        await interaction.followup.send(
            f"❌ Reporte #{reporte_id} rechazado. "
            "La web gestiona el aviso por DM al miembro.",
            ephemeral=True,
        )

    @tarea_group.command(
        name="crear",
        description="[Oficiales] Crea una nueva tarea",
    )
    @app_commands.describe(
        nombre="Nombre de la tarea",
        puntos="Puntos que otorga",
        descripcion="Descripción detallada (opcional)",
        repetible="¿Se puede completar varias veces?",
    )
    async def crear(
        self,
        interaction: discord.Interaction,
        nombre: str,
        puntos: int,
        descripcion: str | None = None,
        repetible: bool = False,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return
        if puntos < 1:
            await interaction.followup.send(
                "❌ Los puntos deben ser al menos 1.", ephemeral=True
            )
            return
        if not nombre.strip():
            await interaction.followup.send(
                "❌ El nombre no puede estar vacío.", ephemeral=True
            )
            return

        try:
            result, status = await APIClient.create_task(
                name=nombre.strip(),
                points=puntos,
                description=(descripcion or "").strip() or None,
                repeatable=repetible,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status not in (200, 201) or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo crear la tarea."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        task = result.get("task") or {}
        invalidate_tasks_cache()

        async with self._state_lock:
            state = self._load_panel_state()
            state["initialized"] = True
            entry = _entry_from_task(task)
            state["tasks"][str(task.get("id"))] = entry
            await self.publish_task(task, entry)
            self._save_panel_state(state)

        published = "publicada en el canal de tareas" if entry.get("message_id") else (
            "creada (configura TASK_CHANNEL_ID para publicarla)"
        )
        await interaction.followup.send(
            f"✅ Tarea **#{task.get('id')} — {task.get('name', '—')}** {published}.",
            ephemeral=True,
        )

    @tarea_group.command(
        name="editar",
        description="[Oficiales] Edita una tarea existente",
    )
    @app_commands.describe(
        tarea_id="ID de la tarea",
        nombre="Nuevo nombre (opcional)",
        puntos="Nuevos puntos (opcional)",
        descripcion="Nueva descripción (opcional)",
        repetible="Nuevo valor de repetible (opcional)",
        activa="Activar o desactivar (opcional)",
    )
    async def editar(
        self,
        interaction: discord.Interaction,
        tarea_id: int,
        nombre: str | None = None,
        puntos: int | None = None,
        descripcion: str | None = None,
        repetible: bool | None = None,
        activa: bool | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return
        if puntos is not None and puntos < 1:
            await interaction.followup.send(
                "❌ Los puntos deben ser al menos 1.", ephemeral=True
            )
            return

        fields: dict = {}
        if nombre is not None:
            fields["name"] = nombre.strip()
        if puntos is not None:
            fields["points"] = int(puntos)
        if descripcion is not None:
            fields["description"] = descripcion.strip()
        if repetible is not None:
            fields["repeatable"] = bool(repetible)
        if activa is not None:
            fields["active"] = bool(activa)

        if not fields:
            await interaction.followup.send(
                "⚠️ No indicaste ningún campo para actualizar.", ephemeral=True
            )
            return

        try:
            result, status = await APIClient.update_task(tarea_id, **fields)
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo actualizar la tarea."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        task = result.get("task") or {"id": tarea_id, **fields}
        invalidate_tasks_cache()

        async with self._state_lock:
            state = self._load_panel_state()
            entry = state["tasks"].get(str(tarea_id))
            if entry is None:
                entry = _entry_from_task(task)
                entry["id"] = tarea_id
                state["tasks"][str(tarea_id)] = entry
            _apply_task_values(entry, task)
            active = bool(task.get("active", True))
            entry["active"] = active
            await self.update_task_message(task, entry, force_inactive=not active)
            self._save_panel_state(state)

        await interaction.followup.send(
            f"✅ Tarea **#{tarea_id}** actualizada.", ephemeral=True
        )

    @tarea_group.command(
        name="desactivar",
        description="[Oficiales] Desactiva una tarea (deja de estar disponible)",
    )
    @app_commands.describe(tarea_id="ID de la tarea")
    async def desactivar(self, interaction: discord.Interaction, tarea_id: int):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        try:
            result, status = await APIClient.delete_task(tarea_id)
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo desactivar la tarea."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        invalidate_tasks_cache()

        async with self._state_lock:
            state = self._load_panel_state()
            entry = state["tasks"].get(str(tarea_id))
            if entry is None:
                entry = {
                    "id": tarea_id,
                    "name": f"Tarea #{tarea_id}",
                    "points": 0,
                    "description": "",
                    "repeatable": False,
                    "active": False,
                    "channel_id": None,
                    "message_id": None,
                    "seed": False,
                }
                state["tasks"][str(tarea_id)] = entry
            entry["active"] = False
            await self.update_task_message(
                {"id": tarea_id, **entry}, entry, force_inactive=True
            )
            self._save_panel_state(state)

        await interaction.followup.send(
            f"✅ Tarea **#{tarea_id}** desactivada.", ephemeral=True
        )

    @tarea_group.command(
        name="activar",
        description="[Oficiales] Reactiva una tarea desactivada",
    )
    @app_commands.describe(tarea_id="ID de la tarea")
    async def activar(self, interaction: discord.Interaction, tarea_id: int):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        try:
            result, status = await APIClient.update_task(tarea_id, active=True)
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo activar la tarea."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        task = result.get("task") or {"id": tarea_id, "active": True}
        invalidate_tasks_cache()

        async with self._state_lock:
            state = self._load_panel_state()
            entry = state["tasks"].get(str(tarea_id))
            if entry is None:
                entry = _entry_from_task(task)
                entry["id"] = tarea_id
                state["tasks"][str(tarea_id)] = entry
            _apply_task_values(entry, task)
            entry["active"] = True
            await self.update_task_message(task, entry)
            self._save_panel_state(state)

        await interaction.followup.send(
            f"✅ Tarea **#{tarea_id}** activada.", ephemeral=True
        )

    # ------------------------------------------------------------------ #
    #                        Error handler                                 #
    # ------------------------------------------------------------------ #

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ):
        logger.error("Error en TasksCog: %s", error, exc_info=error)
        message = "❌ Ocurrió un error inesperado. Intenta de nuevo."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(TasksCog(bot))
