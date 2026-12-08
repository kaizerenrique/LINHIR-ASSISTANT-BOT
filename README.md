# 🤖 Linhir Assistant Bot

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![discord.py](https://img.shields.io/badge/discord.py-2.4.0-blue.svg)](https://github.com/Rapptz/discord.py)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

Bot oficial de **Linhir** en Albion Online. Gestiona la identidad de los
miembros del gremio, verifica la integridad del roster, envía notificaciones
masivas y expone utilidades del juego directamente en Discord.

Autenticado vía **Sanctum** contra la API privada de
[linhir.online](https://linhir.online).

---

## 📋 Tabla de contenidos

- [Características](#-características)
- [Comandos disponibles](#-comandos-disponibles)
- [Requisitos](#-requisitos)
- [Instalación local](#-instalación-local)
- [Configuración (.env)](#-configuración-env)
- [Ejecución](#-ejecución)
- [Despliegue en producción](#-despliegue-en-producción)
- [Estructura del proyecto](#-estructura-del-proyecto)
- [Solución de problemas](#-solución-de-problemas)
- [Flujo de Git](#-flujo-de-git)
- [Licencia](#-licencia)

---

## ✨ Características

- ✅ **Comandos slash** nativos de Discord (`/`).
- ✅ **Autenticación Sanctum** con token de cuenta bot dedicada.
- ✅ **Registro de identidad** Albion ↔ Discord (con verificación contra la API de Albion).
- ✅ **Sincronización bidireccional** de roles (`@Linhir`, `@Publico`) y nicknames.
- ✅ **Reporte de integridad diario** al canal de oficiales.
- ✅ **Detección de retiros** del gremio con confirmación por botones.
- ✅ **CTAs**: anuncios diferidos, canales de voz automáticos y medición de asistencia
  persistente entre reinicios.
  Los recordatorios por DM los envía la web (`ctas:send-reminders`); el bot no los duplica.
- ✅ **Mensajes de CTA** con el mismo formato y botones que publica la web.
- ✅ **Tareas y reportes**: publicación de tareas con botón *Reportar*, revisión con
  botones *Aprobar/Rechazar* y sincronización con la web.
- ✅ **Puntos y ranking** integrados con el ranking de la web.
- ✅ **Reequipos**: anuncio de muertes con botón de solicitud (integrante u oficial),
  revisión por comandos de oficial y seguimiento en la web. Sin DMs.
- ✅ **Cofres**: consulta de solo lectura de cofres asignados y mapas privados de
  propiedad/edificio, con selección interactiva.
- ✅ **Recordatorios masivos** por DM con barra de progreso en vivo.
- ✅ **Anuncios por rol** con menciones controladas.
- ✅ **Sesión HTTP persistente** con reintentos exponenciales.
- ✅ **Logging estructurado** con rotación diaria.

---

## 🎮 Comandos disponibles

| Comando | Subcomando | Descripción | Permisos |
|---|---|---|---|
| `/hora` | — | Hora actual del servidor Albion y zonas hispanohablantes | Todos |
| `/oro` | — | Precio actual del oro en Albion West | Todos |
| `/register` | `start` | Vincula tu personaje con tu cuenta de Discord | Todos |
| `/register` | `manager` | Registra a otro miembro | Oficiales |
| `/register` | `update` | Sincroniza roles según estado actual en Albion | Todos / Oficiales (a otros) |
| `/report` | — | Genera el reporte de integridad de miembros | Oficiales |
| `/tarea` | `listar` | Lista las tareas activas (paginado) | Todos |
| `/tarea` | `reportar` | Reporta una tarea completada (evidencia opcional) | Todos |
| `/tarea` | `pendientes` | Lista los reportes pendientes | Oficiales |
| `/tarea` | `aprobar` / `rechazar` | Resuelve un reporte por ID (alternativa a los botones) | Oficiales |
| `/tarea` | `crear` / `editar` / `desactivar` / `activar` | Gestión de tareas | Oficiales |
| `/ranking` | — | Ranking de puntos del gremio | Todos |
| `/puntos` | `ver` | Puntos y posición (propios o de otro miembro) | Todos / Oficiales (a otros) |
| `/puntos` | `agregar` / `gastar` | Ajustes manuales de puntos (envía DM) | Oficiales |
| `/puntos` | `historial` | Historial de movimientos de un miembro | Oficiales |
| `/reequipo` | `pendientes` | Lista las solicitudes de reequipo pendientes | Oficiales |
| `/reequipo` | `aprobar` / `rechazar` / `entregar` | Resuelve una solicitud de reequipo | Oficiales |
| `/cofre` | `ver` | Muestra los cofres asignados y sus mapas (propios; a otros solo oficiales) | Todos / Oficiales (a otros) |
| `/cofre` | `buscar` | Busca un personaje por nombre y consulta sus cofres | Oficiales |
| `/recordar` | — | Envía un DM a todos los miembros con un rol | Oficiales |
| `/anuncio` | — | Menciona a un rol en un canal con un mensaje | Oficiales |

> **Nota**: "Oficiales" incluye administradores nativos de Discord **y** cualquier
> rol cuyo ID esté listado en `OFFICER_ROLE_IDS` del `.env`. Además, para aprobar
> reportes o ajustar puntos, el oficial debe estar vinculado a su cuenta web con
> el permiso correspondiente (`review_reports` / `manage_points`).

> **DM de tareas**: la web envía el DM al aprobar o rechazar un reporte; el bot
> no lo duplica. Los DMs de `agregar`/`gastar` puntos sí los envía el bot.

### Canales de tareas y puntos

| Variable | Uso |
|---|---|
| `TASK_CHANNEL_ID` | Canal donde se publican las tareas con botón **Reportar**. |
| `TASK_REVIEW_CHANNEL_ID` | Canal donde llegan los reportes con botones **Aprobar/Rechazar**. |
| `TASK_POLL_SECONDS` | Segundos entre sincronizaciones (mínimo 15, default 60). |
| `TASK_ANNOUNCE_EXISTING` | `true` publica en Discord las tareas que ya existían al arrancar. |
| `REEQUIP_ANNOUNCE_CHANNEL_ID` | Canal donde se publican las muertes con botón **Solicitar reequipo**. |
| `REEQUIP_POLL_SECONDS` | Segundos entre anuncios de reequipo (mínimo 30, default 120). |

El bot requiere en la web un token con abilities `read` y `write`; la cuenta dueña
del token debe tener `manage_tasks`, `review_reports`, `manage_points` y
`manage_reequipments`.

### Cofres

`/cofre ver` y `/cofre buscar` son de **solo lectura**: no crean, editan ni liberan
asignaciones. Los mapas se descargan con el Bearer del bot y se envían como adjunto
efímero, porque la web los sirve como archivos privados. La búsqueda está limitada a
oficiales y devuelve como máximo 25 coincidencias.

> `CTA_MENTION_ROLE=true` hace que los anuncios de CTA mencionen el rol. Por defecto
> no se menciona, igual que la web.

---

## 🛠️ Requisitos

### Runtime
- **Python** 3.10 o superior
- **pip** y **venv**
- Acceso a Internet (API de Albion Online + API de Linhir)
- Bot de Discord con los siguientes **privileged intents** activados:
  - ✅ **SERVER MEMBERS INTENT** (obligatorio para `/report`)

