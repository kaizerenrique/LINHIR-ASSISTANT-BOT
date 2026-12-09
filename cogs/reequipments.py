"""Cog de reequipos: anuncia muertes y permite solicitar reequipo.

La web es la fuente de verdad. El bot:
  - Consulta las muertes elegibles y las publica en REEQUIP_ANNOUNCE_CHANNEL_ID.
  - Ofrece un botón "Solicitar reequipo" al integrante o a un oficial.
  - Permite a los oficiales consultar/aprobar/rechazar/entregar desde Discord.

No envía DMs: el seguimiento se hace en la web (/admin/reequipos).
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
from utils.helpers import is_officer
from utils.state import load_state, save_state

logger = logging.getLogger(__name__)

STATE_FILE = "reequipments_panel.json"
REQUEST_BTN_RE = re.compile(r"^linhir:reequip:request:(\d+)$")
_EVENT_FOOTER_RE = re.compile(r"Evento Albion:\s*(\d+)")
_VICTIM_FOOTER_RE = re.compile(r"Personaje Albion:\s*(\d+)")

_FIELD_MAX = 1024
_MAX_EVENTS_PER_CYCLE = 10
_MEMBERS_CACHE_TTL = 60

_members_cache: dict = {}
_members_cache_ts: float = 0.0


# ===================================================================== #
#                            Helpers                                    #
# ===================================================================== #

def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _parse_ts(value) -> str:
    if value in (None, ""):
        return "No disponible"
    try:
        if isinstance(value, (int, float)):
            return f"<t:{int(value)}:R>"
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return f"<t:{int(dt.timestamp())}:F>"
    except (ValueError, TypeError):
        return str(value)


def _build_items_text(items: list[dict]) -> str:
    if not items:
        return "Sin equipo registrado."

    lines: list[str] = []
    shown = 0
    for item in items:
        name = item.get("name") or item.get("item_type") or "Equipo"
        count = int(item.get("count") or 1)
        quality = int(item.get("quality") or 0)
        suffix = f" · Q{quality}" if quality else ""
        line = f"• {name} ×{count}{suffix}"
        if sum(len(x) + 1 for x in lines) + len(line) > 3000:
            break
        lines.append(line)
        shown += 1

    if shown < len(items):
        lines.append(f"… y **{len(items) - shown}** más")
    return "\n".join(lines)


def build_reequipment_embed(event: dict) -> discord.Embed:
    """Embed público de una muerte elegible para reequipo."""
    event_id = event.get("event_id", "?")
    victim_id = event.get("victim_id", "?")
    victim_name = event.get("victim_name") or "Desconocido"
    items = event.get("equipment") or []

    description = "\n".join(
        [
            f"**Personaje:** {victim_name}",
            f"**Fecha:** {_parse_ts(event.get('timestamp'))}",
            f"**Zona:** {event.get('kill_area') or 'No disponible'}",
            f"**Batalla:** {event.get('battle_id') or 'Enfrentamiento'}",
            "",
            "**Equipo perdido:**",
            _build_items_text(items),
        ]
    )

    embed = discord.Embed(
        title="⚔️ Muerte de miembro de Linhir",
        description=_truncate(description, 4000),
        color=0xC0392B,
        url=event.get("battle_url"),
        timestamp=discord.utils.utcnow(),
    )

    first_image = next(
        (item.get("image_url") for item in items if item.get("image_url")),
        None,
    )
    if first_image:
        embed.set_thumbnail(url=first_image)

    embed.set_footer(
        text=_truncate(
            f"Linhir · Evento Albion: {event_id} · Personaje Albion: {victim_id}",
            2048,
        ),
    )
    return embed


class ReequipmentRequestView(discord.ui.View):
    """Vista visual del botón Solicitar reequipo (lógica en on_interaction)."""

    def __init__(self, event_id: int):
        super().__init__(timeout=None)
        self.request_btn.custom_id = f"linhir:reequip:request:{event_id}"

    @discord.ui.button(
        label="Solicitar reequipo",
        style=discord.ButtonStyle.success,
        emoji="🔄",
        row=0,
    )
    async def request_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Callback no ejecutado: la lógica está en on_interaction
        pass


def build_reequipment_view(event_id: int) -> ReequipmentRequestView | None:
    try:
        return ReequipmentRequestView(int(event_id))
    except (TypeError, ValueError):
        return None


def _ids_from_message(message: discord.Message) -> tuple[int | None, str | None]:
    """Recupera event_id/victim_id del footer si el estado se perdió."""
    for embed in message.embeds:
        text = embed.footer.text or ""
        event_match = _EVENT_FOOTER_RE.search(text)
        victim_match = _VICTIM_FOOTER_RE.search(text)
        return (
            int(event_match.group(1)) if event_match else None,
            victim_match.group(1) if victim_match else None,
        )
    return None, None


async def fetch_registered_members_cached(force: bool = False) -> dict:
    """Cachea /members para resolver el Discord del personaje fallecido."""
    global _members_cache, _members_cache_ts

    now = time.time()
    if (
        not force
        and _members_cache
        and (now - _members_cache_ts) < _MEMBERS_CACHE_TTL
    ):
        return _members_cache

    try:
        result, status = await APIClient.get_registered_members()
    except (AuthenticationError, AuthorizationError):
        return _members_cache

    if status == 200 and isinstance(result, dict) and result.get("success"):
        _members_cache = result
        _members_cache_ts = now

    return _members_cache


async def resolve_victim_discord(victim_id: str | None) -> str | None:
    """Busca el discord_user_id vinculado al personaje de la muerte."""
    if not victim_id:
        return None

    data = await fetch_registered_members_cached()
    if not isinstance(data, dict):
        return None

    candidates = list(data.get("guild_registered") or []) + list(
        data.get("all_linked") or []
    )
    for personaje in candidates:
        if not isinstance(personaje, dict):
            continue
        if str(personaje.get("id_albion")) == str(victim_id):
            discord_id = personaje.get("discord_user_id")
            if discord_id:
                return str(discord_id)
    return None


# ===================================================================== #
#                              Cog                                      #
# ===================================================================== #

class ReequipmentsCog(commands.Cog):
    """Anuncios de muertes y solicitudes de reequipo."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._state_lock = asyncio.Lock()
        self._warned_channel = False

    async def cog_load(self):
        self.announcement_loop.start()

    async def cog_unload(self):
        self.announcement_loop.cancel()

    # ------------------------------------------------------------------ #
    #                          Estado                                      #
    # ------------------------------------------------------------------ #

    def _load_state(self) -> dict:
        state = load_state(STATE_FILE, {})
        if not isinstance(state, dict):
            state = {}
        state.setdefault("events", {})
        return state

    def _save_state(self, state: dict) -> None:
        save_state(STATE_FILE, state)

    # ------------------------------------------------------------------ #
    #                          Canal                                       #
    # ------------------------------------------------------------------ #

    def reequip_channel(self):
        if not Config.REEQUIP_ANNOUNCE_CHANNEL_ID:
            if not self._warned_channel:
                logger.warning(
                    "REEQUIP_ANNOUNCE_CHANNEL_ID no configurado; "
                    "no se publicarán muertes de reequipo."
                )
                self._warned_channel = True
            return None
        channel = self.bot.get_channel(Config.REEQUIP_ANNOUNCE_CHANNEL_ID)
        if channel is None and not self._warned_channel:
            logger.warning(
                "Canal de reequipos %s no encontrado.",
                Config.REEQUIP_ANNOUNCE_CHANNEL_ID,
            )
            self._warned_channel = True
        return channel

    # ------------------------------------------------------------------ #
    #                     Anuncios periódicos                              #
    # ------------------------------------------------------------------ #

    @tasks.loop(seconds=max(30, Config.REEQUIP_POLL_SECONDS))
    async def announcement_loop(self):
        await self._sync_announcements()

    @announcement_loop.before_loop
    async def before_announcement_loop(self):
        await self.bot.wait_until_ready()

    async def _sync_announcements(self):
        try:
            result, status = await APIClient.get_pending_reequipments()
        except (AuthenticationError, AuthorizationError) as exc:
            logger.error("Sin permisos para listar reequipos: %s", exc)
            return
        except Exception:
            logger.exception("Error consultando muertes para reequipo")
            return

        if status != 200 or not isinstance(result, dict) or not result.get("success"):
            logger.warning("GET /reequipments/announcements/pending status=%s", status)
            return

        events = result.get("events")
        if not isinstance(events, list):
            return

        channel = self.reequip_channel()
        if channel is None:
            return

        async with self._state_lock:
            state = self._load_state()
            posted = 0

            for event in events:
                if not isinstance(event, dict):
                    continue
                event_id = event.get("event_id")
                if event_id is None:
                    continue
                key = str(event_id)
                if key in state["events"]:
                    continue
                if posted >= _MAX_EVENTS_PER_CYCLE:
                    break

                try:
                    message = await channel.send(
                        embed=build_reequipment_embed(event),
                        view=build_reequipment_view(int(event_id)),
                    )
                except discord.HTTPException as exc:
                    logger.warning(
                        "No se pudo publicar el reequipo del evento %s: %s",
                        event_id, exc,
                    )
                    continue

                state["events"][key] = {
                    "channel_id": str(channel.id),
                    "message_id": str(message.id),
                    "victim_id": str(event.get("victim_id") or ""),
                    "victim_name": event.get("victim_name") or "",
                    "timestamp": event.get("timestamp") or "",
                }
                self._save_state(state)

                try:
                    await APIClient.mark_reequipment_announced(
                        event_id, channel.id, message.id
                    )
                except (AuthenticationError, AuthorizationError) as exc:
                    logger.error(
                        "No se pudo marcar anunciado el evento %s: %s", event_id, exc
                    )
                except Exception:
                    logger.exception(
                        "Error marcando anunciado el evento %s", event_id
                    )

                posted += 1
                await asyncio.sleep(1)

    # ------------------------------------------------------------------ #
    #                     Listener del botón                               #
    # ------------------------------------------------------------------ #

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type != discord.InteractionType.component:
            return

        custom_id = interaction.data.get("custom_id", "") if interaction.data else ""
        match = REQUEST_BTN_RE.match(custom_id)
        if match:
            await self._handle_request(interaction, int(match.group(1)))

    async def _handle_request(self, interaction: discord.Interaction, event_id: int):
        await interaction.response.defer(ephemeral=True, thinking=True)

        state = self._load_state()
        entry = state["events"].get(str(event_id), {})
        victim_id = entry.get("victim_id") or None

        if not victim_id and interaction.message:
            _, victim_id = _ids_from_message(interaction.message)

        officer = await is_officer(interaction)
        actor_id = str(interaction.user.id)
        victim_discord = await resolve_victim_discord(victim_id) if victim_id else None

        if victim_discord:
            if actor_id != victim_discord and not officer:
                await interaction.followup.send(
                    "❌ Este anuncio corresponde a otro miembro. Solo esa persona "
                    "o un oficial puede solicitar el reequipo.",
                    ephemeral=True,
                )
                return
            requested_for = victim_discord
        elif officer:
            await interaction.followup.send(
                "❌ No se pudo identificar una cuenta de Discord vinculada al "
                "personaje. Si está vinculado por web, crea la solicitud desde "
                "`/admin/reequipos`.",
                ephemeral=True,
            )
            return
        else:
            # La web validará si la muerte pertenece al personaje del actor.
            requested_for = None

        try:
            result, status = await APIClient.create_reequipment_request(
                event_id=event_id,
                actor_discord_user_id=actor_id,
                requested_for_discord_user_id=requested_for,
                actor_is_officer=officer,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status in (200, 201) and result.get("success"):
            request = result.get("request") or {}
            await self._mark_message_requested(interaction, request)
            await interaction.followup.send(
                "✅ Solicitud de reequipo registrada. Un oficial la revisará.",
                ephemeral=True,
            )
            return

        message = (
            result.get("message")
            or result.get("reason")
            or result.get("error")
            or "No se pudo registrar la solicitud de reequipo."
        )
        if status == 409:
            await self._mark_message_requested(interaction, None, note=message)
        await interaction.followup.send(f"❌ {message}", ephemeral=True)

    async def _mark_message_requested(
        self,
        interaction: discord.Interaction,
        request: dict | None,
        note: str | None = None,
    ) -> None:
        if not interaction.message:
            return
        try:
            if interaction.message.embeds:
                embed = interaction.message.embeds[0]
                if request:
                    value = (
                        f"`#{request.get('id', '?')}` · "
                        f"{request.get('status', 'pending')}"
                    )
                else:
                    value = note or "Ya existe una solicitud para esta muerte."
                embed.add_field(
                    name="📨 Solicitud",
                    value=_truncate(value, _FIELD_MAX),
                    inline=False,
                )
                embed.color = discord.Color(0xE0A030)
                await interaction.message.edit(embed=embed, view=None)
            else:
                await interaction.message.edit(view=None)
        except discord.HTTPException as exc:
            logger.warning("No se pudo editar el aviso de reequipo: %s", exc)

    # ------------------------------------------------------------------ #
    #                        Grupo /reequipo                              #
    # ------------------------------------------------------------------ #

    reequipo_group = app_commands.Group(
        name="reequipo",
        description="Solicitudes de reequipo del gremio",
    )

    @reequipo_group.command(
        name="pendientes",
        description="[Oficiales] Muestra las solicitudes de reequipo pendientes",
    )
    async def pendientes(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        try:
            result, status = await APIClient.get_pending_reequipment_requests(
                str(interaction.user.id),
                reviewer_is_officer=True,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or "No se pudieron consultar las solicitudes."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        requests = result.get("requests") or []
        if not requests:
            await interaction.followup.send(
                "📭 No hay solicitudes de reequipo pendientes.", ephemeral=True
            )
            return

        embed = discord.Embed(
            title="🛠️ Solicitudes de reequipo pendientes",
            description=f"{len(requests)} solicitud(es) esperando revisión.",
            color=Config.EMBED_ACCENT,
            url=f"{Config.API_BASE_URL}/admin/reequipos",
        )

        for request in requests[:10]:
            event = request.get("kill_event") or {}
            character = request.get("personaje") or {}
            items = event.get("victim_equipment") or []
            item_names = ", ".join(
                (item.get("item_type") or item.get("name") or "Equipo")
                for item in items[:6]
            )
            value = (
                f"👤 {character.get('Name') or event.get('victim_name') or '—'}\n"
                f"⚔️ {('Batalla ' + str(event['battle_id'])) if event.get('battle_id') else 'Enfrentamiento'} · "
                f"Muerte {event.get('id', '—')}\n"
                f"🎒 {item_names or 'Sin equipo'}"
            )
            embed.add_field(
                name=_truncate(
                    f"#{request.get('id')} · {request.get('status', 'pending')}", 256
                ),
                value=_truncate(value, _FIELD_MAX),
                inline=False,
            )

        embed.set_footer(
            text=_truncate(
                f"Revisión completa en {Config.API_BASE_URL}/admin/reequipos", 2048
            )
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @reequipo_group.command(
        name="aprobar",
        description="[Oficiales] Aprueba una solicitud de reequipo",
    )
    @app_commands.describe(
        solicitud_id="ID de la solicitud",
        notas="Nota opcional",
    )
    async def aprobar(
        self,
        interaction: discord.Interaction,
        solicitud_id: int,
        notas: str | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        try:
            result, status = await APIClient.approve_reequipment_request(
                request_id=solicitud_id,
                actor_discord_user_id=str(interaction.user.id),
                notes=(notas or "").strip() or None,
                actor_is_officer=True,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status == 200 and result.get("success"):
            await interaction.followup.send(
                f"✅ Solicitud #{solicitud_id} aprobada.", ephemeral=True
            )
            return

        message = (
            result.get("message")
            or result.get("reason")
            or result.get("error")
            or "No se pudo aprobar la solicitud."
        )
        await interaction.followup.send(f"❌ {message}", ephemeral=True)

    @reequipo_group.command(
        name="rechazar",
        description="[Oficiales] Rechaza una solicitud de reequipo",
    )
    @app_commands.describe(
        solicitud_id="ID de la solicitud",
        motivo="Motivo del rechazo",
    )
    async def rechazar(
        self,
        interaction: discord.Interaction,
        solicitud_id: int,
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
            result, status = await APIClient.reject_reequipment_request(
                request_id=solicitud_id,
                actor_discord_user_id=str(interaction.user.id),
                reason=reason,
                actor_is_officer=True,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status == 200 and result.get("success"):
            await interaction.followup.send(
                f"❌ Solicitud #{solicitud_id} rechazada.", ephemeral=True
            )
            return

        message = (
            result.get("message")
            or result.get("reason")
            or result.get("error")
            or "No se pudo rechazar la solicitud."
        )
        await interaction.followup.send(f"❌ {message}", ephemeral=True)

    @reequipo_group.command(
        name="entregar",
        description="[Oficiales] Marca como entregada una solicitud aprobada",
    )
    @app_commands.describe(
        solicitud_id="ID de la solicitud",
        notas="Nota opcional de entrega",
    )
    async def entregar(
        self,
        interaction: discord.Interaction,
        solicitud_id: int,
        notas: str | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        try:
            result, status = await APIClient.deliver_reequipment_request(
                request_id=solicitud_id,
                actor_discord_user_id=str(interaction.user.id),
                notes=(notas or "").strip() or None,
                actor_is_officer=True,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status == 200 and result.get("success"):
            await interaction.followup.send(
                f"✅ Solicitud #{solicitud_id} marcada como entregada.", ephemeral=True
            )
            return

        message = (
            result.get("message")
            or result.get("reason")
            or result.get("error")
            or "No se pudo marcar como entregada."
        )
        await interaction.followup.send(f"❌ {message}", ephemeral=True)

    # ------------------------------------------------------------------ #
    #                        Error handler                                 #
    # ------------------------------------------------------------------ #

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ):
        logger.error("Error en ReequipmentsCog: %s", error, exc_info=error)
        message = "❌ Ocurrió un error inesperado. Intenta de nuevo."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(ReequipmentsCog(bot))
