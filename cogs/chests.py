"""Cog de cofres: consulta de ubicaciones y mapas privados (solo lectura).

La web es la fuente de verdad. No hay endpoints de escritura: este cog solo
consulta personajes, asignaciones y descarga los mapas privados con el
Bearer del bot.
"""

import io
import logging
import mimetypes

import discord
from discord import app_commands
from discord.ext import commands

from api_client import APIClient, AuthenticationError, AuthorizationError
from config import Config
from utils.helpers import is_officer

logger = logging.getLogger(__name__)

_FIELD_MAX = 1024
_MAX_FIELDS = 10
_MAX_MAP_OPTIONS = 25
_MAX_FILE_BYTES = 8 * 1024 * 1024


# ===================================================================== #
#                            Helpers                                    #
# ===================================================================== #

def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


async def _send_chest_embed(
    interaction: discord.Interaction,
    embed: discord.Embed,
    view: discord.ui.View | None,
) -> None:
    """Envía el embed omitiendo `view` cuando no hay mapas.

    discord.py rechaza `view=None` explícito; hay que omitir el kwarg.
    """
    if view is None:
        await interaction.followup.send(embed=embed, ephemeral=True)
    else:
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)


def _character_entries(payload: dict) -> list[dict]:
    """Normaliza la respuesta de cofres a una lista de {character, assignments}."""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        return [data]
    return []


def _building_label(building: dict) -> str:
    name = str(building.get("name") or "").strip()
    if name:
        return name
    number = str(building.get("number") or "").strip()
    return f"Edificio {number}" if number else "Edificio —"


def _assignment_text(assignments: list[dict]) -> str:
    if not assignments:
        return "*Sin cofres asignados.*"

    lines: list[str] = []
    for assignment in assignments[:6]:
        chest = assignment.get("chest") or {}
        building = assignment.get("building") or {}
        prop = assignment.get("property") or {}
        coassigned = (
            chest.get("coassigned_characters")
            or assignment.get("coassigned_characters")
            or []
        )

        co_names = ", ".join(
            str(member.get("name"))
            for member in coassigned
            if isinstance(member, dict) and member.get("name")
        ) or "—"

        building_label = _building_label(building)

        location = (
            chest.get("location_description")
            or building.get("description")
            or prop.get("description")
            or "Sin ubicación"
        )

        lines.append(
            f"• **{chest.get('label') or 'Cofre'}** — "
            f"{prop.get('name') or 'Propiedad'} ({prop.get('type') or '—'})\n"
            f"  🏢 {building_label}\n"
            f"  📍 {_truncate(str(location), 300)}\n"
            f"  👥 {co_names}"
        )

    if len(assignments) > 6:
        lines.append(f"… y **{len(assignments) - 6}** más")

    return "\n".join(lines)


def build_chests_embed(entries: list[dict], owner_label: str) -> discord.Embed:
    """Embed con las ubicaciones de cofres de uno o varios personajes."""
    characters = [entry for entry in entries if entry.get("character")]
    if not characters:
        return discord.Embed(
            title="🏠 Cofres",
            description="No se encontraron personajes de Linhir vinculados.",
            color=Config.EMBED_ACCENT,
        )

    if len(characters) == 1:
        character = characters[0].get("character") or {}
        title = f"🏠 Cofres de {character.get('name') or owner_label}"
    else:
        title = f"🏠 Cofres de {owner_label}"

    embed = discord.Embed(
        title=_truncate(title, 256),
        description=(
            "Ubicaciones de cofres asignados. Usa el menú para consultar "
            "los mapas privados."
        ),
        color=Config.EMBED_ACCENT,
    )

    for entry in characters[:_MAX_FIELDS]:
        character = entry.get("character") or {}
        assignments = entry.get("assignments") or []
        field_name = (
            f"🏠 {character.get('name') or 'Personaje'} · "
            f"{character.get('albion_id') or '—'}"
        )
        embed.add_field(
            name=_truncate(field_name, 256),
            value=_truncate(_assignment_text(assignments), _FIELD_MAX),
            inline=False,
        )

    if len(characters) > _MAX_FIELDS:
        footer = (
            f"Mostrando {_MAX_FIELDS} de {len(characters)} personajes · "
            "Linhir · Cofres"
        )
    else:
        footer = "Linhir · Cofres (solo lectura)"
    embed.set_footer(text=_truncate(footer, 2048))
    return embed


def _collect_map_options(entries: list[dict]) -> tuple[list[tuple[str, str]], int]:
    """Recolecta mapas únicos (propiedad/edificio) y cuántos quedaron fuera."""
    options: list[tuple[str, str]] = []
    seen: set[str] = set()

    for entry in entries:
        character = entry.get("character") or {}
        char_name = character.get("name") or "Personaje"
        for assignment in entry.get("assignments") or []:
            chest = assignment.get("chest") or {}
            building = assignment.get("building") or {}
            prop = assignment.get("property") or {}
            base = f"{char_name} · {chest.get('label') or 'Cofre'}"

            prop_url = prop.get("map_image_url")
            if prop_url and prop_url not in seen:
                seen.add(prop_url)
                options.append(
                    (
                        f"🏠 {base} · {prop.get('name') or 'Propiedad'}",
                        prop_url,
                    )
                )

            building_url = building.get("map_image_url")
            if building_url and building_url not in seen:
                seen.add(building_url)
                options.append(
                    (
                        f"🏢 {base} · {_building_label(building)}",
                        building_url,
                    )
                )

    extra = max(0, len(options) - _MAX_MAP_OPTIONS)
    return options[:_MAX_MAP_OPTIONS], extra


# ===================================================================== #
#                        Selector de mapas                              #
# ===================================================================== #

class ChestMapSelect(discord.ui.Select):
    def __init__(self, author_id: int, maps: list[tuple[str, str]]):
        self.author_id = author_id
        self.maps = maps
        options = [
            discord.SelectOption(
                label=_truncate(label, 100),
                value=str(index),
            )
            for index, (label, _url) in enumerate(maps[:_MAX_MAP_OPTIONS])
        ]
        super().__init__(
            placeholder="Ver mapa de ubicación...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "❌ Solo quien ejecutó el comando puede consultar los mapas.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        try:
            index = int(self.values[0])
            label, url = self.maps[index]
        except (ValueError, IndexError):
            await interaction.followup.send(
                "❌ No se pudo identificar el mapa seleccionado.", ephemeral=True
            )
            return

        data, content_type, status = await APIClient.download_chest_image(url)
        if not data:
            await interaction.followup.send(
                "❌ No se pudo descargar el mapa. Puede no estar disponible "
                "o el token no tener acceso.",
                ephemeral=True,
            )
            return

        if len(data) > _MAX_FILE_BYTES:
            await interaction.followup.send(
                "❌ El mapa es demasiado grande para enviarlo por Discord.",
                ephemeral=True,
            )
            return

        mime = (content_type or "image/png").split(";")[0].strip()
        extension = mimetypes.guess_extension(mime) or ".png"
        filename = f"mapa_cofre{extension}"

        embed = discord.Embed(
            title=_truncate(label, 256),
            color=Config.EMBED_ACCENT,
        )
        embed.set_image(url=f"attachment://{filename}")
        embed.set_footer(text="Linhir · Mapa privado")

        try:
            file = discord.File(io.BytesIO(data), filename=filename)
            await interaction.followup.send(
                embed=embed, file=file, ephemeral=True
            )
        except (discord.HTTPException, ValueError) as exc:
            logger.warning("No se pudo enviar el mapa del cofre: %s", exc)
            await interaction.followup.send(
                "❌ No se pudo enviar el mapa.", ephemeral=True
            )


class ChestMapView(discord.ui.View):
    def __init__(self, author_id: int, maps: list[tuple[str, str]], timeout: int = 300):
        super().__init__(timeout=timeout)
        self.add_item(ChestMapSelect(author_id, maps))


class ChestCharacterSelect(discord.ui.Select):
    def __init__(self, cog: "ChestsCog", author_id: int, matches: list[dict]):
        self.cog = cog
        self.author_id = author_id
        options = [
            discord.SelectOption(
                label=_truncate(
                    f"{match.get('name') or 'Personaje'} · "
                    f"{match.get('albion_id') or '—'}",
                    100,
                ),
                value=str(match.get("albion_id")),
            )
            for match in matches[:_MAX_MAP_OPTIONS]
            if match.get("albion_id") is not None
        ]
        super().__init__(
            placeholder="Selecciona el personaje...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "❌ Solo quien ejecutó la búsqueda puede seleccionar.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        embed, view, error = await self.cog.build_character_view(
            self.values[0], self.author_id
        )
        if error:
            await interaction.followup.send(error, ephemeral=True)
            return

        # `view=None` explícito no es válido en discord.py; un View vacío
        # limpia el selector de personajes cuando el personaje no tiene mapas.
        await interaction.edit_original_response(
            content=None,
            embed=embed,
            view=view if view is not None else discord.ui.View(),
        )


class ChestCharacterView(discord.ui.View):
    def __init__(self, cog: "ChestsCog", author_id: int, matches: list[dict]):
        super().__init__(timeout=180)
        self.add_item(ChestCharacterSelect(cog, author_id, matches))


# ===================================================================== #
#                              Cog                                      #
# ===================================================================== #

class ChestsCog(commands.Cog):
    """Consulta de cofres y mapas privados."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def build_character_view(
        self,
        albion_id: str,
        author_id: int,
    ) -> tuple[discord.Embed | None, discord.ui.View | None, str | None]:
        try:
            result, status = await APIClient.get_chest_character(albion_id)
        except (AuthenticationError, AuthorizationError) as exc:
            return None, None, f"🔐 {exc}"

        if status != 200:
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo consultar el personaje."
            )
            return None, None, f"❌ {message}"

        entries = _character_entries(result)
        if not entries:
            return None, None, "❌ No se encontró el personaje."

        character = entries[0].get("character") or {}
        owner = character.get("name") or "Personaje"
        embed = build_chests_embed(entries, owner)

        maps, extra = _collect_map_options(entries)
        if extra:
            embed.set_footer(
                text=_truncate(
                    f"{embed.footer.text} · {extra} mapas más en la web", 2048
                )
            )

        view = ChestMapView(author_id, maps) if maps else None
        return embed, view, None

    # ------------------------------------------------------------------ #
    #                        Grupo /cofre                                  #
    # ------------------------------------------------------------------ #

    cofre_group = app_commands.Group(
        name="cofre",
        description="Consulta las ubicaciones de cofres del gremio",
    )

    @cofre_group.command(
        name="ver",
        description="Muestra tus cofres asignados (oficiales pueden ver a otros)",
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
                "❌ Solo oficiales pueden consultar los cofres de otros miembros.",
                ephemeral=True,
            )
            return
        if getattr(target, "bot", False):
            await interaction.followup.send(
                "❌ Un bot no tiene cofres.", ephemeral=True
            )
            return

        try:
            result, status = await APIClient.get_chests_member(str(target.id))
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200:
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudieron consultar los cofres."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        target_label = getattr(target, "display_name", None) or str(target)

        entries = _character_entries(result)
        if not entries:
            await interaction.followup.send(
                f"📭 **{target_label}** no tiene "
                "personajes de Linhir vinculados.",
                ephemeral=True,
            )
            return

        embed = build_chests_embed(entries, target_label)
        maps, extra = _collect_map_options(entries)
        if extra:
            embed.set_footer(
                text=_truncate(
                    f"{embed.footer.text} · {extra} mapas más en la web", 2048
                )
            )
        view = ChestMapView(interaction.user.id, maps) if maps else None

        await _send_chest_embed(interaction, embed, view)

    @cofre_group.command(
        name="buscar",
        description="[Oficiales] Busca un personaje y consulta sus cofres",
    )
    @app_commands.describe(nombre="Nombre (o parte) del personaje")
    async def buscar(self, interaction: discord.Interaction, nombre: str):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await is_officer(interaction):
            await interaction.followup.send("❌ Solo oficiales.", ephemeral=True)
            return

        query = nombre.strip()
        if len(query) < 2:
            await interaction.followup.send(
                "❌ Escribe al menos 2 caracteres.", ephemeral=True
            )
            return

        try:
            result, status = await APIClient.search_chest_characters(query)
        except (AuthenticationError, AuthorizationError) as exc:
            await interaction.followup.send(f"🔐 {exc}", ephemeral=True)
            return

        if status != 200:
            message = (
                result.get("message")
                or result.get("reason")
                or result.get("error")
                or "No se pudo buscar personajes."
            )
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
            return

        matches = [
            match for match in (result.get("data") or [])
            if isinstance(match, dict) and match.get("albion_id") is not None
        ]
        if not matches:
            await interaction.followup.send(
                f"📭 No se encontraron personajes para **{query}**.", ephemeral=True
            )
            return

        if len(matches) == 1:
            embed, view, error = await self.build_character_view(
                str(matches[0]["albion_id"]), interaction.user.id
            )
            if error:
                await interaction.followup.send(error, ephemeral=True)
                return
            await _send_chest_embed(interaction, embed, view)
            return

        view = ChestCharacterView(self, interaction.user.id, matches)
        await interaction.followup.send(
            f"🔎 **{len(matches)}** personajes encontrados. Selecciona uno:",
            view=view,
            ephemeral=True,
        )

    # ------------------------------------------------------------------ #
    #                        Error handler                                 #
    # ------------------------------------------------------------------ #

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ):
        logger.error("Error en ChestsCog: %s", error, exc_info=error)
        message = "❌ Ocurrió un error inesperado. Intenta de nuevo."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(ChestsCog(bot))
