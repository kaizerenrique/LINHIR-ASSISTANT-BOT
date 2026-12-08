import os
from dotenv import load_dotenv

load_dotenv()


def _int_env(name: str, default: int = 0) -> int:
    """Lee una variable de entorno como int, con fallback seguro."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


class Config:
    # =================================================================
    #  DISCORD
    # =================================================================
    DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
    DEV_GUILD_ID = _int_env("DEV_GUILD_ID") or None

    # =================================================================
    #  WEB API
    # =================================================================
    API_BASE_URL = os.getenv("API_BASE_URL", "https://linhir.online").rstrip("/")
    API_PREFIX = os.getenv("API_PREFIX", "/api/bot").rstrip("/")
    API_TIMEOUT = _int_env("API_TIMEOUT", 10)
    BOT_ACCESS_TOKEN = os.getenv("BOT_ACCESS_TOKEN", "").strip()

    # =================================================================
    #  PERSONALIZACIÓN
    # =================================================================
    GUILD_NAME = os.getenv("GUILD_NAME", "Linhir")
    EMBED_COLOR = int(os.getenv("EMBED_COLOR", "0xC54B47"), 16)
    EMBED_ACCENT = int(os.getenv("EMBED_ACCENT", "0xD4B44A"), 16)

    # =================================================================
    #  ROLES DE DISCORD (para /register)
    # =================================================================
    LINHIR_ROLE_ID = _int_env("LINHIR_ROLE_ID")
    PUBLICO_ROLE_ID = _int_env("PUBLICO_ROLE_ID")
    HRL_ROLE_ID = _int_env("HRL_ROLE_ID")
    NICKNAME_PREFIX = os.getenv("NICKNAME_PREFIX", "[LH]")

    # =================================================================
    #  AUDITORÍA
    # =================================================================
    AUDIT_CHANNEL_ID = _int_env("AUDIT_CHANNEL_ID")

    # =================================================================
    #  ROLES DE OFICIAL (para comandos administrativos)
    # =================================================================
    OFFICER_ROLE_IDS = [
        int(x.strip())
        for x in os.getenv("OFFICER_ROLE_IDS", "").split(",")
        if x.strip() and x.strip().isdigit()
    ]

    # =================================================================
    #  REPORTES AUTOMÁTICOS
    # =================================================================
    REPORT_CHANNEL_ID = _int_env("REPORT_CHANNEL_ID")
    REPORT_HOUR_UTC = os.getenv("REPORT_HOUR_UTC", "12:00")

    # =================================================================
    #  RECORDATORIOS
    # =================================================================
    REMINDER_DM_DELAY = float(os.getenv("REMINDER_DM_DELAY", "1.2"))

    # =================================================================
    #  CANAL DE IDENTIFICACIÓN (panel de registro)
    # =================================================================
    IDENTIFY_CHANNEL_ID = _int_env("IDENTIFY_CHANNEL_ID")

    # =================================================================
    #  CANAL DE ANUNCIOS DE CTAs
    # =================================================================
    CTA_ANNOUNCE_CHANNEL_ID = _int_env("CTA_ANNOUNCE_CHANNEL_ID")
    CTA_CONTENT_CHANNEL_ID = _int_env("CTA_CONTENT_CHANNEL_ID")
    # Mencionar el rol al anunciar una CTA. La web no lo menciona por defecto;
    # se deja en false para mantener el mismo comportamiento.
    CTA_MENTION_ROLE = os.getenv("CTA_MENTION_ROLE", "false").strip().lower() in (
        "1", "true", "yes", "si", "sí",
    )
    # En Config, junto a las otras variables:
    VOICE_CATEGORY_ID = _int_env("VOICE_CATEGORY_ID")

    # =================================================================
    #  CTAs
    # =================================================================
    # Los recordatorios por DM de las CTAs los envía la web
    # (scheduler `ctas:send-reminders`). El bot no los duplica.

    # Duración mínima de una CTA (minutos)
    CTA_MIN_DURATION_MIN = _int_env("CTA_MIN_DURATION_MIN", 15)

    # =================================================================
    #  TAREAS, REPORTES Y PUNTOS
    # =================================================================
    # Canal donde se publican las tareas activas (embed + botón Reportar).
    TASK_CHANNEL_ID = _int_env("TASK_CHANNEL_ID")
    # Canal donde se publican los reportes pendientes (botones Aprobar/Rechazar).
    TASK_REVIEW_CHANNEL_ID = _int_env("TASK_REVIEW_CHANNEL_ID")
    # Segundos entre ciclos de sincronización (mínimo 15).
    TASK_POLL_SECONDS = _int_env("TASK_POLL_SECONDS", 60)
    # ¿Publicar en Discord las tareas que ya existían al arrancar por primera vez?
    TASK_ANNOUNCE_EXISTING = os.getenv("TASK_ANNOUNCE_EXISTING", "false").strip().lower() in (
        "1", "true", "yes", "si", "sí",
    )

    # =================================================================
    #  REEQUIPOS
    # =================================================================
    # Canal donde se publican las muertes elegibles con botón de solicitud.
    REEQUIP_ANNOUNCE_CHANNEL_ID = _int_env("REEQUIP_ANNOUNCE_CHANNEL_ID")
    # Segundos entre ciclos de anuncios de reequipo (mínimo 30).
    REEQUIP_POLL_SECONDS = _int_env("REEQUIP_POLL_SECONDS", 120)

    # =================================================================
    #  HELPERS
    # =================================================================
    @classmethod
    def report_hour_and_minute(cls) -> tuple[int, int]:
        """Parsea 'HH:MM' y devuelve (hora, minuto). Fallback a 12:00."""
        try:
            h, m = cls.REPORT_HOUR_UTC.split(":")
            return int(h), int(m)
        except (ValueError, AttributeError):
            return 12, 0

    @classmethod
    def api_url(cls, path: str) -> str:
        """Compone URLs: /horario → https://linhir.online/api/bot/horario"""
        path = "/" + path.lstrip("/")
        return f"{cls.API_BASE_URL}{cls.API_PREFIX}{path}"

    @classmethod
    def auth_headers(cls) -> dict:
        """Headers con Bearer token de Sanctum."""
        return {
            "Authorization": f"Bearer {cls.BOT_ACCESS_TOKEN}",
            "Accept": "application/json",
        }

    @classmethod
    def validate(cls) -> None:
        """Valida que las variables críticas estén presentes."""
        if not cls.DISCORD_TOKEN:
            raise ValueError("DISCORD_TOKEN no configurado en .env")
        if not cls.BOT_ACCESS_TOKEN:
            raise ValueError(
                "BOT_ACCESS_TOKEN no configurado. Copia el token de la cuenta bot "
                "generado en el panel de administración de Linhir."
            )
        if not cls.API_BASE_URL:
            raise ValueError("API_BASE_URL no configurado en .env")
        if not cls.LINHIR_ROLE_ID:
            raise ValueError(
                "LINHIR_ROLE_ID no configurado en .env. "
                "Copia el ID del rol @Linhir desde Discord."
            )
        if not cls.PUBLICO_ROLE_ID:
            raise ValueError(
                "PUBLICO_ROLE_ID no configurado en .env. "
                "Copia el ID del rol @Publico desde Discord."
            )
        if not cls.HRL_ROLE_ID:
            raise ValueError(
                "HRL_ROLE_ID no configurado en .env. "
                "Copia el ID del rol @HRL desde Discord."
            )
        # AUDIT_CHANNEL_ID: solo warning, no bloquea el arranque
        if not cls.AUDIT_CHANNEL_ID:
            import logging
            logging.getLogger(__name__).warning(
                "AUDIT_CHANNEL_ID no configurado. Los registros no se auditarán en Discord."
            )