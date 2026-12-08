"""Persistencia simple en JSON para el estado de los cogs."""

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

STATE_DIR = Path(__file__).resolve().parent.parent / "state"


def _safe_path(name: str) -> Path:
    """Impide rutas fuera del directorio de estado."""
    if Path(name).name != name:
        raise ValueError(f"Nombre de estado inválido: {name!r}")
    return STATE_DIR / name


def load_state(name: str, default: Any | None = None) -> Any:
    """Carga un JSON de state/; devuelve `default` si no existe o está corrupto."""
    fallback = default if default is not None else {}
    path = _safe_path(name)
    if not path.exists():
        return fallback
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("No se pudo leer el estado %s: %s", path, exc)
        return fallback


def save_state(name: str, data: Any) -> None:
    """Guarda el JSON de forma atómica (tmp + replace)."""
    path = _safe_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("No se pudo guardar el estado %s: %s", path, exc)
