import asyncio
import logging
from urllib.parse import quote

import aiohttp

from config import Config

logger = logging.getLogger(__name__)


class AuthenticationError(Exception):
    """Token inválido, expirado o revocado (401)."""


class AuthorizationError(Exception):
    """Token válido pero sin ability suficiente (403)."""


class APIClient:
    """
    Cliente HTTP asíncrono con Sanctum Bearer auth,
    sesión persistente y reintentos exponenciales.
    """

    _session: aiohttp.ClientSession | None = None

    # ============================ Infraestructura ============================

    @classmethod
    async def get_session(cls) -> aiohttp.ClientSession:
        """Devuelve la sesión compartida, creándola si es necesario."""
        if cls._session is None or cls._session.closed:
            timeout = aiohttp.ClientTimeout(total=Config.API_TIMEOUT)
            cls._session = aiohttp.ClientSession(
                timeout=timeout,
                headers=Config.auth_headers(),
            )
        return cls._session

    @classmethod
    async def close(cls) -> None:
        """Cierra la sesión (llamar en shutdown del bot)."""
        if cls._session and not cls._session.closed:
            await cls._session.close()
            cls._session = None

    @classmethod
    async def _request(
        cls,
        method: str,
        path: str,
        data: dict | None = None,
        retries: int = 2,
    ) -> tuple[dict | list, int]:
        """
        Request autenticado con reintentos exponenciales.
        Soporta GET, POST, PUT, DELETE.

        Retorna siempre (body, status_code). Nunca lanza excepción de red.
        Cualquier 2xx se considera éxito (200, 201, ...).
        Distingue 401 (auth) y 403 (permisos) para logging apropiado.
        """
        session = await cls.get_session()
        url = Config.api_url(path)
        last_error: Exception | None = None

        for attempt in range(retries + 1):
            try:
                async with session.request(method, url, json=data) as resp:
                    try:
                        body = await resp.json()
                    except (aiohttp.ContentTypeError, ValueError):
                        body = {"raw": await resp.text()}

                    if resp.status == 401:
                        logger.critical(
                            "🚨 Token Sanctum inválido/expirado para %s %s. "
                            "Regenera el token desde el panel de administración.",
                            method, path,
                        )
                        raise AuthenticationError(
                            "Token Sanctum inválido o expirado. "
                            "Contacta al administrador del bot."
                        )

                    if resp.status == 403:
                        detail = ""
                        if isinstance(body, dict):
                            detail = body.get("message") or body.get("error") or ""
                        logger.error(
                            "⛔ Token sin ability suficiente para %s %s: %s",
                            method, path, body,
                        )
                        raise AuthorizationError(
                            "El bot no tiene permisos para esta acción. Verifica las "
                            "abilities del token y que la cuenta de Discord esté vinculada "
                            "en la web con el permiso necesario."
                            + (f" Detalle: {detail}" if detail else "")
                        )

                    # --- MANEJO DE ERRORES DE LARAVEL ---
                    if resp.status >= 400:
                        logger.warning("API %s %s → %s: %s", method, path, resp.status, body)

                        # Error de validación (422 Unprocessable Entity)
                        if resp.status == 422 and isinstance(body, dict) and "errors" in body:
                            errors = body["errors"]
                            if errors:
                                first_error = list(errors.values())[0][0]
                                return {"error": first_error}, 422
                            return {"error": body.get("message", "Datos inválidos.")}, 422

                        # Error interno del servidor (500): conservar el motivo
                        # cuando Laravel lo envía (ej. rejected() de identidad).
                        if resp.status >= 500:
                            if isinstance(body, dict) and (body.get("reason") or body.get("message")):
                                return body, resp.status
                            return {"error": "Error interno en el servidor de Linhir. Revisa los logs."}, resp.status

                        # Otros errores (400-499): el cuerpo ya trae reason/message.
                        return body, resp.status

                    # Cualquier 2xx es éxito (200, 201, 204...)
                    return body, resp.status

            except (AuthenticationError, AuthorizationError):
                # No reintentar: son errores permanentes
                raise

            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                last_error = exc
                logger.warning(
                    "API %s %s intento %d/%d falló: %s",
                    method, path, attempt + 1, retries + 1, exc,
                )
                if attempt < retries:
                    await asyncio.sleep(1.5 ** attempt)

        return {"error": str(last_error)}, 500

    @classmethod
    async def _get(cls, path: str, retries: int = 2) -> tuple[dict | list, int]:
        """Atajo para GET."""
        return await cls._request("GET", path, None, retries)

    # ============================ Endpoints ============================

    @classmethod
    async def get_server_time(cls) -> tuple[dict, int]:
        """GET /api/bot/horario"""
        return await cls._get("/horario")

    @classmethod
    async def get_gold_price(cls) -> tuple[dict, int]:
        """GET /api/bot/oro"""
        return await cls._get("/oro")

    @classmethod
    async def sync_registration(cls, discord_user_id: str) -> tuple[dict, int]:
        """POST /api/bot/sync-registration"""
        payload = {"discord_user_id": discord_user_id}
        return await cls._request("POST", "/sync-registration", payload)

    @classmethod
    async def get_registered_members(cls) -> tuple[dict, int]:
        """GET /api/bot/members"""
        return await cls._get("/members")

    @classmethod
    async def search_character(cls, name: str) -> tuple[dict, int]:
        """POST /api/bot/search-character"""
        return await cls._request("POST", "/search-character", {"character_name": name})

    @classmethod
    async def register_character(
        cls,
        character_name: str | None = None,
        character_id: str | None = None,
        discord_user_id: str = "",
        birthdate: str | None = None,
        discord_username: str | None = None,
        performed_by_discord_id: str | None = None,
    ) -> tuple[dict, int]:
        """POST /api/bot/register-character"""
        payload: dict = {"discord_user_id": discord_user_id}
        if character_id:
            payload["character_id"] = character_id
        elif character_name:
            payload["character_name"] = character_name
        if birthdate:
            payload["birthdate"] = birthdate
        if discord_username:
            payload["discord_username"] = discord_username
        if performed_by_discord_id:
            payload["performed_by_discord_id"] = performed_by_discord_id
        return await cls._request("POST", "/register-character", payload)

    @classmethod
    async def get_my_balance(cls, discord_user_id: str) -> tuple[dict, int]:
        return await cls._get(f"/members/{discord_user_id}/balance")

    @classmethod
    async def create_withdrawal(cls, discord_user_id: str, amount: int) -> tuple[dict, int]:
        return await cls._request("POST", "/withdrawals", {"discord_user_id": discord_user_id, "amount": int(amount)})

    @classmethod
    async def get_my_withdrawals(cls, discord_user_id: str, limit: int = 10) -> tuple[dict, int]:
        return await cls._get(f"/withdrawals/mine?discord_user_id={discord_user_id}&limit={int(limit)}")

    @classmethod
    async def get_pending_withdrawals(cls) -> tuple[dict, int]:
        return await cls._get("/withdrawals/pending")

    @classmethod
    async def approve_withdrawal(cls, withdrawal_id: int, reviewer_discord_id: str, reviewer_name: str) -> tuple[dict, int]:
        payload = {"reviewer_discord_id": reviewer_discord_id, "reviewer_name": reviewer_name}
        return await cls._request("POST", f"/withdrawals/{withdrawal_id}/approve", payload)

    @classmethod
    async def reject_withdrawal(cls, withdrawal_id: int, reviewer_discord_id: str, reviewer_name: str, reason: str) -> tuple[dict, int]:
        payload = {"reviewer_discord_id": reviewer_discord_id, "reviewer_name": reviewer_name, "reason": reason[:255]}
        return await cls._request("POST", f"/withdrawals/{withdrawal_id}/reject", payload)

    @classmethod
    async def get_guild_balance(cls) -> tuple[dict, int]:
        return await cls._get("/guild-balance")

    @classmethod
    async def get_guild_transactions(cls, limit: int = 15, offset: int = 0, tipo: str | None = None) -> tuple[dict, int]:
        path = f"/guild-transactions?limit={int(limit)}&offset={int(offset)}"
        if tipo:
            path += f"&type={tipo}"
        return await cls._get(path)

    @classmethod
    async def create_guild_transaction(cls, tipo: str, amount: int, reason: str, performed_by_discord_id: str, performed_by_name: str, image_url: str | None = None) -> tuple[dict, int]:
        payload = {"type": tipo, "amount": int(amount), "reason": reason[:255], "performed_by_discord_id": performed_by_discord_id, "performed_by_name": performed_by_name}
        if image_url:
            payload["image_url"] = image_url
        return await cls._request("POST", "/guild-transactions", payload)

    @classmethod
    async def create_activity(cls, payload: dict) -> tuple[dict, int]:
        return await cls._request("POST", "/activities", payload)

    @classmethod
    async def get_activities(cls, limit: int = 20, offset: int = 0) -> tuple[dict, int]:
        return await cls._get(f"/activities?limit={int(limit)}&offset={int(offset)}")

    @classmethod
    async def get_activity(cls, activity_id: int) -> tuple[dict, int]:
        return await cls._get(f"/activities/{int(activity_id)}")

    @classmethod
    async def get_compositions(cls) -> tuple[dict, int]:
        return await cls._get("/compositions")

    @classmethod
    async def create_composition(cls, name: str, description: str | None, weapons: list[dict]) -> tuple[dict, int]:
        payload = {"name": name[:120], "weapons": [{"name": w["name"][:120], "icon": (w.get("icon") or None)} for w in weapons]}
        if description:
            payload["description"] = description[:500]
        return await cls._request("POST", "/compositions", payload)

    @classmethod
    async def delete_composition(cls, composition_id: int) -> tuple[dict, int]:
        return await cls._request("DELETE", f"/compositions/{int(composition_id)}")

    @classmethod
    async def get_active_ctas(cls) -> tuple[dict, int]:
        return await cls._get("/ctas/active")

    @classmethod
    async def get_cta(cls, cta_id: int) -> tuple[dict, int]:
        return await cls._get(f"/ctas/{int(cta_id)}")

    @classmethod
    async def create_cta(cls, payload: dict) -> tuple[dict, int]:
        return await cls._request("POST", "/ctas", payload)

    @classmethod
    async def cta_join(cls, cta_id: int, discord_user_id: str, user_name: str, weapon_id: int) -> tuple[dict, int]:
        payload = {"discord_user_id": discord_user_id, "user_name": user_name, "weapon_id": int(weapon_id)}
        return await cls._request("POST", f"/ctas/{int(cta_id)}/join", payload)

    @classmethod
    async def cta_absent(cls, cta_id: int, discord_user_id: str) -> tuple[dict, int]:
        payload = {"discord_user_id": discord_user_id}
        return await cls._request("POST", f"/ctas/{int(cta_id)}/absent", payload)

    @classmethod
    async def cta_cancel(cls, cta_id: int) -> tuple[dict, int]:
        return await cls._request("POST", f"/ctas/{int(cta_id)}/cancel")

    @classmethod
    async def get_ctas(cls, status: str | None = None, paid: bool | None = None, limit: int = 20, offset: int = 0, order: str = "desc") -> tuple[dict, int]:
        params = [f"limit={int(limit)}", f"offset={int(offset)}", f"order={order}"]
        if status:
            params.append(f"status={status}")
        if paid is not None:
            params.append(f"paid={'true' if paid else 'false'}")
        path = "/ctas?" + "&".join(params)
        return await cls._get(path)

    @classmethod
    async def get_pending_payment_ctas(cls) -> tuple[dict, int]:
        return await cls._get("/ctas/pending-payment")
    
    @classmethod
    async def get_allied_guilds(cls) -> tuple[dict, int]:
        return await cls._get("/allied-guilds")
    
    @classmethod
    async def get_pending_announcements(cls) -> tuple[dict, int]:
        return await cls._get("/ctas/pending-announcements")

    @classmethod
    async def mark_announced(cls, cta_id: int, message_id: str, channel_id: str) -> tuple[dict, int]:
        payload = {"discord_message_id": message_id, "discord_channel_id": channel_id}
        return await cls._request("POST", f"/ctas/{int(cta_id)}/mark-announced", payload)

    @classmethod
    async def update_voice_channel(cls, cta_id: int, voice_channel_id: str) -> tuple[dict, int]:
        payload = {"discord_voice_channel_id": voice_channel_id}
        return await cls._request("POST", f"/ctas/{int(cta_id)}/voice-channel", payload)

    @classmethod
    async def add_voice_time(cls, cta_id: int, discord_user_id: str, seconds: int) -> tuple[dict, int]:
        payload = {"discord_user_id": discord_user_id, "seconds": seconds}
        return await cls._request("POST", f"/ctas/{int(cta_id)}/voice-time", payload)
    
    @classmethod
    async def update_cta_announce(cls, cta_id: int, announce_at: str) -> tuple[dict, int]:
        payload = {"announce_at": announce_at}
        return await cls._request("POST", f"/ctas/{int(cta_id)}/announce", payload)
    
    @classmethod
    async def get_ctas_with_voice(cls) -> tuple[dict, int]:
        """GET /api/bot/ctas/voice-channels"""
        return await cls._get("/ctas/voice-channels")

    @classmethod
    async def clear_voice_channel(cls, cta_id: int) -> tuple[dict, int]:
        """POST /api/bot/ctas/{id}/clear-voice-channel"""
        return await cls._request("POST", f"/ctas/{int(cta_id)}/clear-voice-channel")

    # ============================ Tareas ============================

    @classmethod
    async def get_tasks(cls) -> tuple[dict | list, int]:
        """GET /api/bot/tasks — tareas activas."""
        return await cls._get("/tasks")

    @classmethod
    async def create_task(
        cls,
        name: str,
        points: int,
        description: str | None = None,
        repeatable: bool = False,
    ) -> tuple[dict, int]:
        """POST /api/bot/tasks"""
        payload: dict = {
            "name": name[:255],
            "points": max(1, int(points)),
            "repeatable": bool(repeatable),
        }
        if description is not None:
            payload["description"] = description
        return await cls._request("POST", "/tasks", payload)

    @classmethod
    async def update_task(cls, task_id: int, **fields) -> tuple[dict, int]:
        """PUT /api/bot/tasks/{id}"""
        if isinstance(fields.get("name"), str):
            fields["name"] = fields["name"][:255]
        return await cls._request("PUT", f"/tasks/{int(task_id)}", fields)

    @classmethod
    async def delete_task(cls, task_id: int) -> tuple[dict, int]:
        """DELETE /api/bot/tasks/{id} — desactiva la tarea."""
        return await cls._request("DELETE", f"/tasks/{int(task_id)}")

    # ============================ Reportes ============================

    @classmethod
    async def get_pending_reports(cls) -> tuple[dict | list, int]:
        """GET /api/bot/reports/pending"""
        return await cls._get("/reports/pending")

    @classmethod
    async def create_report(
        cls,
        task_id: int,
        discord_user_id: str,
        evidence: str | None = None,
    ) -> tuple[dict, int]:
        """POST /api/bot/reports"""
        payload: dict = {
            "task_id": int(task_id),
            "discord_user_id": str(discord_user_id),
        }
        if evidence:
            payload["evidence"] = evidence
        return await cls._request("POST", "/reports", payload)

    @classmethod
    async def approve_report(
        cls,
        report_id: int,
        reviewer_discord_id: str,
        notes: str | None = None,
    ) -> tuple[dict, int]:
        """PUT /api/bot/reports/{id}/approve"""
        payload: dict = {"reviewer_discord_id": str(reviewer_discord_id)}
        if notes:
            payload["notes"] = notes
        return await cls._request("PUT", f"/reports/{int(report_id)}/approve", payload)

    @classmethod
    async def reject_report(
        cls,
        report_id: int,
        reviewer_discord_id: str,
        reason: str,
    ) -> tuple[dict, int]:
        """PUT /api/bot/reports/{id}/reject"""
        payload = {
            "reviewer_discord_id": str(reviewer_discord_id),
            "reason": reason[:2000],
        }
        return await cls._request("PUT", f"/reports/{int(report_id)}/reject", payload)

    # ============================ Puntos ============================

    @classmethod
    async def get_ranking(cls, limit: int = 10) -> tuple[dict | list, int]:
        """GET /api/bot/ranking?limit=N"""
        safe_limit = max(1, min(100, int(limit)))
        return await cls._get(f"/ranking?limit={safe_limit}")

    @classmethod
    async def get_user_points(cls, discord_user_id: str) -> tuple[dict, int]:
        """GET /api/bot/points/{discord_user_id}"""
        return await cls._get(f"/points/{discord_user_id}")

    @classmethod
    async def get_points_history(
        cls,
        discord_user_id: str,
        limit: int = 10,
    ) -> tuple[dict | list, int]:
        """GET /api/bot/points/history/{discord_user_id}?limit=N"""
        safe_limit = max(1, min(100, int(limit)))
        return await cls._get(
            f"/points/history/{discord_user_id}?limit={safe_limit}"
        )

    @classmethod
    async def add_points(
        cls,
        discord_user_id: str,
        amount: int,
        reason: str,
        performed_by_discord_id: str,
    ) -> tuple[dict, int]:
        """POST /api/bot/points/add"""
        payload = {
            "discord_user_id": str(discord_user_id),
            "amount": max(1, int(amount)),
            "reason": reason[:255],
            "performed_by_discord_id": str(performed_by_discord_id),
        }
        return await cls._request("POST", "/points/add", payload)

    @classmethod
    async def spend_points(
        cls,
        discord_user_id: str,
        amount: int,
        reason: str,
        performed_by_discord_id: str,
    ) -> tuple[dict, int]:
        """POST /api/bot/points/spend"""
        payload = {
            "discord_user_id": str(discord_user_id),
            "amount": max(1, int(amount)),
            "reason": reason[:255],
            "performed_by_discord_id": str(performed_by_discord_id),
        }
        return await cls._request("POST", "/points/spend", payload)
    # ============================ Reequipos ============================

    @classmethod
    async def get_pending_reequipments(cls) -> tuple[dict, int]:
        """GET /api/bot/reequipments/announcements/pending"""
        return await cls._get("/reequipments/announcements/pending")

    @classmethod
    async def mark_reequipment_announced(
        cls,
        event_id: int,
        channel_id: int | str,
        message_id: int | str,
    ) -> tuple[dict, int]:
        """POST /api/bot/reequipments/events/{eventId}/announced"""
        payload = {
            "channel_id": str(channel_id),
            "message_id": str(message_id),
        }
        return await cls._request(
            "POST",
            f"/reequipments/events/{int(event_id)}/announced",
            payload,
        )

    @classmethod
    async def create_reequipment_request(
        cls,
        event_id: int,
        actor_discord_user_id: str,
        requested_for_discord_user_id: str | None = None,
        actor_is_officer: bool = False,
    ) -> tuple[dict, int]:
        """POST /api/bot/reequipments/requests"""
        payload: dict = {
            "event_id": int(event_id),
            "actor_discord_user_id": str(actor_discord_user_id),
        }
        if requested_for_discord_user_id:
            payload["requested_for_discord_user_id"] = str(
                requested_for_discord_user_id
            )
        if actor_is_officer:
            payload["actor_is_officer"] = True
        return await cls._request("POST", "/reequipments/requests", payload)

    @classmethod
    async def get_pending_reequipment_requests(
        cls,
        reviewer_discord_user_id: str,
        reviewer_is_officer: bool = False,
    ) -> tuple[dict, int]:
        """GET /api/bot/reequipments/requests/pending?reviewer_discord_user_id=..."""
        path = (
            f"/reequipments/requests/pending"
            f"?reviewer_discord_user_id={reviewer_discord_user_id}"
        )
        if reviewer_is_officer:
            path += "&reviewer_is_officer=1"
        return await cls._get(path)

    @classmethod
    async def approve_reequipment_request(
        cls,
        request_id: int,
        actor_discord_user_id: str,
        notes: str | None = None,
        actor_is_officer: bool = False,
    ) -> tuple[dict, int]:
        """POST /api/bot/reequipments/requests/{id}/approve"""
        payload: dict = {"actor_discord_user_id": str(actor_discord_user_id)}
        if notes:
            payload["notes"] = notes
        if actor_is_officer:
            payload["actor_is_officer"] = True
        return await cls._request(
            "POST",
            f"/reequipments/requests/{int(request_id)}/approve",
            payload,
        )

    @classmethod
    async def reject_reequipment_request(
        cls,
        request_id: int,
        actor_discord_user_id: str,
        reason: str,
        actor_is_officer: bool = False,
    ) -> tuple[dict, int]:
        """POST /api/bot/reequipments/requests/{id}/reject"""
        payload = {
            "actor_discord_user_id": str(actor_discord_user_id),
            "reason": reason[:2000],
        }
        if actor_is_officer:
            payload["actor_is_officer"] = True
        return await cls._request(
            "POST",
            f"/reequipments/requests/{int(request_id)}/reject",
            payload,
        )

    @classmethod
    async def deliver_reequipment_request(
        cls,
        request_id: int,
        actor_discord_user_id: str,
        notes: str | None = None,
        actor_is_officer: bool = False,
    ) -> tuple[dict, int]:
        """POST /api/bot/reequipments/requests/{id}/deliver"""
        payload: dict = {"actor_discord_user_id": str(actor_discord_user_id)}
        if notes:
            payload["notes"] = notes
        if actor_is_officer:
            payload["actor_is_officer"] = True
        return await cls._request(
            "POST",
            f"/reequipments/requests/{int(request_id)}/deliver",
            payload,
        )

    # ============================ Cofres ============================

    @classmethod
    async def get_chests_member(cls, discord_user_id: str) -> tuple[dict, int]:
        """GET /api/bot/chests/members/{discordUserId}"""
        return await cls._get(f"/chests/members/{discord_user_id}")

    @classmethod
    async def search_chest_characters(cls, query: str) -> tuple[dict, int]:
        """GET /api/bot/chests/characters?q=..."""
        safe_query = quote(query.strip()[:80])
        return await cls._get(f"/chests/characters?q={safe_query}")

    @classmethod
    async def get_chest_character(cls, albion_id: str | int) -> tuple[dict, int]:
        """GET /api/bot/chests/characters/{albionId}"""
        return await cls._get(f"/chests/characters/{albion_id}")

    @classmethod
    async def download_chest_image(
        cls,
        url: str,
    ) -> tuple[bytes | None, str | None, int]:
        """Descarga un mapa privado de cofre con el Bearer del bot."""
        if url.startswith("/"):
            url = f"{Config.API_BASE_URL}{url}"
        session = await cls.get_session()
        try:
            async with session.get(url, headers={"Accept": "*/*"}) as resp:
                if resp.status != 200:
                    return None, None, resp.status
                content = await resp.read()
                return content, resp.headers.get("Content-Type"), resp.status
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            logger.warning("No se pudo descargar el mapa del cofre: %s", exc)
            return None, None, 500
