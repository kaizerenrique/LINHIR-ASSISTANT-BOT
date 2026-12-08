"""Cog de puntos y ranking integrado con la web."""

import logging
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands

from api_client import APIClient, AuthenticationError, AuthorizationError
from config import Config
from utils.helpers import format_number, is_officer

logger = logging.getLogger(__name__)

_FIELD_MAX = 1024


def _parse_ts(value) -> str:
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


def _member_display(member: discord.abc.User | discord.Member) -> str:
    return getattr(member, "display_name", None) or getattr(member, "name", str(member))


class PointsCog(commands.Cog):
    """Ranking, consulta y ajustes de puntos."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    # ------------------------------------------------------------------ #
    #                          Helpers                                     #
    # ------------------------------------------------------------------ #

    async def _get_points(self, discord_user_id: str) -> dict | None:
        try:
            result, status = await APIClient.get_user_points(discord_user_id)
        except (AuthenticationError, AuthorizationError):
            return None
        if status == 200 and isinstance(result, dict):
            return result
        return None

    async def _send_points_dm(
        self,
        member: discord.abc.User | discord.Member,
        title: str,
        description: str,
        color: int,
        reason: str,
        performer: str,
        new_total: int | None,
    ) -> bool:
        embed = discord.Embed(title=title, description=description, color=color)
        embed.add_field(name="Motivo", value=_truncate(reason, _FIELD_MAX), inline=False)
        if new_total is not None:
            embed.add_field(
                name="Puntos actuales",
                value=f"**{format_number(new_total)}**",
                inline=False,
            )
        embed.set_footer(text=f"Realizado por {performer}")
        try:
            await member.send(embed=embed)
            return True
        except (discord.Forbidden, discord.HTTPException):
            return False

    # ------------------------------------------------------------------ #
    #                            /ranking                                  #
    # ------------------------------------------------------------------ #

    @app_commands.command(
        name="ranking",
        description="Muestra el ranking de puntos del gremio",
    )
    @app_commands.describe(top="Cuántos miembros mostrar (1-25)")
    async def ranking(self, interaction: discord.Interaction, top: int = 10):
        await interaction.response.defer(thinking=True)

        limit = max(1, min(25, top))
        try:
            result, status = await APIClient.get_ranking(limit=limit)
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not isinstance(result, list):
            await interaction.followup.send(
                "❌ No se pudo consultar el ranking.", ephemeral=True
            )
            return

        if not result:
            await interaction.followup.send(
                "🏆 Aún no hay puntos registrados en el gremio."
            )
            return

        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines: list[str] = []
        for index, item in enumerate(result[:limit], start=1):
            user_id = str(item.get("discord_user_id") or "")
            name = item.get("personaje_name") or user_id or "—"
            points = int(item.get("total_points") or 0)
            prefix = medals.get(index, f"**{index}.**")
            mention = f"<@{user_id}>" if user_id else name
            lines.append(
                f"{prefix} {mention} — **{format_number(points)} pts**"
                + (f" · *{name}*" if name and name != user_id else "")
            )

        embed = discord.Embed(
            title="🏆 Ranking de puntos",
            description="\n".join(lines)[:4096],
            color=Config.EMBED_ACCENT,
        )
        embed.set_footer(text=f"{Config.GUILD_NAME} · Top {len(lines)}")
        await interaction.followup.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    # ------------------------------------------------------------------ #
    #                        Grupo /puntos                                 #
    # ------------------------------------------------------------------ #

    puntos_group = app_commands.Group(
        name="puntos",
        description="Consulta y gestión de puntos del gremio",
    )

    @puntos_group.command(
        name="ver",
        description="Muestra tus puntos y tu posición en el ranking",
    )
    @app_commands.describe(miembro="[Oficiales] Consultar a otro miembro")
    async def ver(
        self,
        interaction: discord.Interaction,
        miembro: discord.Member | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        target = miembro or interaction.user
        if target.id != interaction.user.id and not await is_officer(interaction):
            await interaction.followup.send(
                "❌ Solo oficiales pueden consultar a otros miembros.", ephemeral=True
            )
            return
        if getattr(target, "bot", False):
            await interaction.followup.send("❌ Un bot no tiene puntos.", ephemeral=True)
            return

        data = await self._get_points(str(target.id))
        if data is None:
            await interaction.followup.send(
                "❌ No se pudieron consultar los puntos.", ephemeral=True
            )
            return

        total = int(data.get("total_points") or 0)
        position = data.get("position")
        personaje = data.get("personaje_name") or _member_display(target)

        embed = discord.Embed(
            title=f"📊 Puntos de {personaje}",
            description=f"Acumula un total de **{format_number(total)} puntos**.",
            color=Config.EMBED_ACCENT,
        )
        embed.add_field(
            name="Posición en el ranking",
            value="sin clasificar" if total <= 0 else f"#{position}",
            inline=True,
        )
        embed.add_field(name="Discord", value=target.mention, inline=True)
        embed.set_footer(text=Config.GUILD_NAME)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @puntos_group.command(
        name="agregar",
        description="[Oficiales] Añade puntos manualmente a un miembro",
    )
    @app_commands.describe(
        miembro="Miembro que recibe los puntos",
        cantidad="Cantidad de puntos a añadir",
        motivo="Motivo del ajuste",
    )
    async def agregar(
        self,
        interaction: discord.Interaction,
        miembro: discord.Member,
        cantidad: int,
        motivo: str,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return
        if miembro.bot:
            await interaction.followup.send("❌ No puedes dar puntos a un bot.", ephemeral=True)
            return
        if cantidad < 1:
            await interaction.followup.send(
                "❌ La cantidad debe ser al menos 1.", ephemeral=True
            )
            return

        reason = motivo.strip()
        if not reason:
            await interaction.followup.send("❌ El motivo es obligatorio.", ephemeral=True)
            return

        try:
            result, status = await APIClient.add_points(
                discord_user_id=str(miembro.id),
                amount=cantidad,
                reason=reason,
                performed_by_discord_id=str(interaction.user.id),
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudieron añadir los puntos."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        data = await self._get_points(str(miembro.id))
        new_total = int(data.get("total_points") or 0) if data else None
        dm_ok = await self._send_points_dm(
            miembro,
            title="⭐ Puntos añadidos",
            description=f"Has recibido **{format_number(cantidad)} puntos**.",
            color=0x5CCB45,
            reason=reason,
            performer=_member_display(interaction.user),
            new_total=new_total,
        )

        embed = discord.Embed(
            title="✅ Puntos añadidos",
            description=(
                f"**{format_number(cantidad)} puntos** para {miembro.mention}.\n"
                f"**Motivo:** {_truncate(reason, 500)}"
            ),
            color=0x5CCB45,
        )
        if new_total is not None:
            embed.add_field(
                name="Nuevo total",
                value=f"**{format_number(new_total)}**",
                inline=True,
            )
        embed.add_field(
            name="DM",
            value="✅ Enviado" if dm_ok else "⚠️ No se pudo enviar (DM cerrado)",
            inline=True,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @puntos_group.command(
        name="gastar",
        description="[Oficiales] Resta puntos a un miembro (canje de recompensa)",
    )
    @app_commands.describe(
        miembro="Miembro al que se le restan puntos",
        cantidad="Cantidad de puntos a restar",
        motivo="Motivo del canje",
    )
    async def gastar(
        self,
        interaction: discord.Interaction,
        miembro: discord.Member,
        cantidad: int,
        motivo: str,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return
        if miembro.bot:
            await interaction.followup.send("❌ Un bot no tiene puntos.", ephemeral=True)
            return
        if cantidad < 1:
            await interaction.followup.send(
                "❌ La cantidad debe ser al menos 1.", ephemeral=True
            )
            return

        reason = motivo.strip()
        if not reason:
            await interaction.followup.send("❌ El motivo es obligatorio.", ephemeral=True)
            return

        try:
            result, status = await APIClient.spend_points(
                discord_user_id=str(miembro.id),
                amount=cantidad,
                reason=reason,
                performed_by_discord_id=str(interaction.user.id),
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not result.get("success"):
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudieron gastar los puntos."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        data = await self._get_points(str(miembro.id))
        new_total = int(data.get("total_points") or 0) if data else None
        dm_ok = await self._send_points_dm(
            miembro,
            title="💰 Puntos gastados",
            description=f"Has gastado **{format_number(cantidad)} puntos**.",
            color=0xE0A030,
            reason=reason,
            performer=_member_display(interaction.user),
            new_total=new_total,
        )

        embed = discord.Embed(
            title="✅ Puntos gastados",
            description=(
                f"**{format_number(cantidad)} puntos** restados a {miembro.mention}.\n"
                f"**Motivo:** {_truncate(reason, 500)}"
            ),
            color=0xE0A030,
        )
        if new_total is not None:
            embed.add_field(
                name="Puntos restantes",
                value=f"**{format_number(new_total)}**",
                inline=True,
            )
        embed.add_field(
            name="DM",
            value="✅ Enviado" if dm_ok else "⚠️ No se pudo enviar (DM cerrado)",
            inline=True,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @puntos_group.command(
        name="historial",
        description="[Oficiales] Muestra el historial de puntos de un miembro",
    )
    @app_commands.describe(
        miembro="Miembro a consultar",
        limite="Número de movimientos (1-25)",
    )
    async def historial(
        self,
        interaction: discord.Interaction,
        miembro: discord.Member,
        limite: int = 10,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        limit = max(1, min(25, limite))
        try:
            result, status = await APIClient.get_points_history(
                discord_user_id=str(miembro.id),
                limit=limit,
            )
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200 or not isinstance(result, list):
            await interaction.followup.send(
                "❌ No se pudo consultar el historial.", ephemeral=True
            )
            return

        if not result:
            await interaction.followup.send(
                f"📭 **{_member_display(miembro)}** no tiene movimientos registrados.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title=f"📜 Historial de {_member_display(miembro)}",
            description=f"Últimos {len(result)} movimiento(s).",
            color=Config.EMBED_ACCENT,
        )
        for transaction in result[:limit]:
            amount = int(transaction.get("amount") or 0)
            sign = "+" if amount > 0 else "−"
            icon = "➕" if amount > 0 else "➖"
            performer = str(transaction.get("performed_by_discord_id") or "")
            value = f"📝 {_truncate(transaction.get('reason') or '—', 300)}"
            if performer:
                value += f"\n👤 Por: <@{performer}>"
            value += f"\n🕒 {_parse_ts(transaction.get('created_at'))}"
            embed.add_field(
                name=f"{icon} {sign}{format_number(abs(amount))} pts",
                value=_truncate(value, _FIELD_MAX),
                inline=False,
            )

        embed.set_footer(text=Config.GUILD_NAME)
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ------------------------------------------------------------------ #
    #                        Error handler                                 #
    # ------------------------------------------------------------------ #

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ):
        logger.error("Error en PointsCog: %s", error, exc_info=error)
        message = "❌ Ocurrió un error inesperado. Intenta de nuevo."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(PointsCog(bot))
