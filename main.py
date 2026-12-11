#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🏆 ANALIZADOR DE APUESTAS PRO — Bot Premium
API: Football-Data.org | Cache SQLite | PNG | Premium | Transfermóvil
"""

import os
import asyncio
import time
import sqlite3
import json
from io import BytesIO
from datetime import datetime, date, timedelta

import numpy as np
import requests
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ContextTypes, ApplicationHandlerStop, filters
)

from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.patches import Rectangle, FancyBboxPatch

# ============================================================================
# CONFIG
# ============================================================================
load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
FD_KEY = os.getenv("FOOTBALL_DATA_KEY", "")
GRUPO_ID = int(os.getenv("GRUPO_ID", "0"))
GRUPO_ADMIN_ID = int(os.getenv("GRUPO_ADMIN_ID", "0"))
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
ALLOWED_USERS_ENV = os.getenv("ALLOWED_USERS", "")

TARJETA = os.getenv("TARJETA", "0000 0000 0000 0000")
NUM_VERIFICACION = os.getenv("NUM_VERIFICACION", "00000000")
PRECIO_CUP = int(os.getenv("PRECIO_CUP", "200"))
DIAS_SUSCRIPCION = int(os.getenv("DIAS_SUSCRIPCION", "30"))

BASE = "https://api.football-data.org/v4"
HEADERS = {"X-Auth-Token": FD_KEY}
DB_PATH = os.getenv("DB_PATH", "bot.db")

COMPETICIONES = {
    "2014": "🇪🇸 La Liga",
    "2021": "🏴 Premier League",
    "2019": "🇮🇹 Serie A",
    "2002": "🇩🇪 Bundesliga",
    "2015": "🇫🇷 Ligue 1",
    "2001": "🏆 Champions League",
}

TTL_FIXTURES = 1800
TTL_TEAM_MATCHES = 7200
TTL_STANDINGS = 7200

# Comandos que SIEMPRE pasan el middleware (aunque no seas premium)
COMANDOS_LIBRES = (
    "/start", "/premium", "/mipremium", "/pagar",
    "/ayuda", "/about", "/whoami", "/menu",
)

# Callbacks que SIEMPRE pasan (para que el flujo premium funcione)
CALLBACKS_LIBRES = ("premium:",)

_last_call = 0.0


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


# ============================================================================
# DB
# ============================================================================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS cache (
        key TEXT PRIMARY KEY,
        data TEXT,
        ts REAL
    );
    CREATE TABLE IF NOT EXISTS predicciones (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        username TEXT,
        match_id INTEGER,
        liga TEXT,
        liga_nombre TEXT,
        local TEXT,
        visitante TEXT,
        fecha TEXT,
        prob_local REAL,
        prob_empate REAL,
        prob_visitante REAL,
        prob_over25 REAL,
        prob_ambos REAL,
        xg_local REAL,
        xg_visitante REAL,
        goles_total REAL,
        tarjetas_total REAL,
        over45_tarjetas REAL,
        prediccion TEXT,
        confianza TEXT,
        creada_en TEXT,
        estado TEXT DEFAULT 'pendiente',
        marcada_por INTEGER,
        marcada_en TEXT
    );
    CREATE TABLE IF NOT EXISTS usuarios_autorizados (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        nombre TEXT,
        premium_hasta TEXT,
        added_by INTEGER,
        added_at TEXT
    );
    CREATE TABLE IF NOT EXISTS pagos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        username TEXT,
        foto_file_id TEXT,
        monto REAL,
        estado TEXT DEFAULT 'pendiente',
        creado_en TEXT,
        aprobado_por INTEGER,
        aprobado_en TEXT,
        nota TEXT
    );
    """)
    conn.commit()

    # Migración: si la tabla existía sin premium_hasta, añadirla
    try:
        conn.execute("SELECT premium_hasta FROM usuarios_autorizados LIMIT 1")
    except sqlite3.OperationalError:
        try:
            conn.execute("ALTER TABLE usuarios_autorizados ADD COLUMN premium_hasta TEXT")
            conn.commit()
            log("🔧 Migración: columna premium_hasta añadida")
        except Exception as e:
            log(f"⚠️ Migración premium_hasta: {e}")

    conn.close()


def init_usuarios_autorizados():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS usuarios_autorizados (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            nombre TEXT,
            premium_hasta TEXT,
            added_by INTEGER,
            added_at TEXT
        )
    """)
    conn.commit()

    count = conn.execute("SELECT COUNT(*) FROM usuarios_autorizados").fetchone()[0]

    if count == 0 and ALLOWED_USERS_ENV:
        log("🔧 Primera ejecución: sembrando usuarios desde ALLOWED_USERS")
        ahora = datetime.now()
        exp = (ahora + timedelta(days=365 * 10)).isoformat()  # 10 años "premium"
        for uid_str in ALLOWED_USERS_ENV.split(","):
            uid_str = uid_str.strip()
            if not uid_str:
                continue
            try:
                uid = int(uid_str)
                conn.execute(
                    "INSERT OR IGNORE INTO usuarios_autorizados "
                    "(user_id, premium_hasta, added_by, added_at) VALUES (?, ?, 0, ?)",
                    (uid, exp, ahora.isoformat())
                )
            except ValueError:
                log(f"⚠️ ID inválido en ALLOWED_USERS: {uid_str}")
        conn.commit()

    if ADMIN_ID:
        ahora = datetime.now()
        exp = (ahora + timedelta(days=365 * 10)).isoformat()
        conn.execute(
            "INSERT OR IGNORE INTO usuarios_autorizados "
            "(user_id, premium_hasta, added_by, added_at) VALUES (?, ?, 0, ?)",
            (ADMIN_ID, exp, ahora.isoformat())
        )
        conn.commit()

    total = conn.execute("SELECT COUNT(*) FROM usuarios_autorizados").fetchone()[0]
    log(f"👥 Usuarios en DB: {total}")
    conn.close()


# ---------------------------------------------------------------------------
# Suscripción
# ---------------------------------------------------------------------------
def estado_suscripcion(user_id):
    """Devuelve: 'admin', 'activo', 'expirado' o 'no_autorizado'."""
    if ADMIN_ID and user_id == ADMIN_ID:
        return "admin"
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute(
        "SELECT premium_hasta FROM usuarios_autorizados WHERE user_id = ?",
        (user_id,)
    ).fetchone()
    conn.close()
    if not row:
        return "no_autorizado"
    premium_hasta = row[0]
    if not premium_hasta:
        return "expirado"
    try:
        fecha_fin = datetime.fromisoformat(premium_hasta)
        return "activo" if fecha_fin > datetime.now() else "expirado"
    except Exception:
        return "expirado"


def obtener_premium_hasta(user_id):
    """Devuelve la fecha de expiración (datetime) o None."""
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute(
        "SELECT premium_hasta FROM usuarios_autorizados WHERE user_id = ?",
        (user_id,)
    ).fetchone()
    conn.close()
    if not row or not row[0]:
        return None
    try:
        return datetime.fromisoformat(row[0])
    except Exception:
        return None


def texto_tiempo_restante(user_id):
    """Devuelve string legible: '15 días, 3 horas', '2 horas, 15 min', etc."""
    fecha = obtener_premium_hasta(user_id)
    if not fecha:
        return "sin suscripción"
    delta = fecha - datetime.now()
    if delta.total_seconds() <= 0:
        return "expirado"
    dias = delta.days
    horas, resto = divmod(delta.seconds, 3600)
    minutos = resto // 60
    if dias > 0:
        return f"{dias}d {horas}h"
    if horas > 0:
        return f"{horas}h {minutos}min"
    return f"{minutos}min"


def agregar_o_extender_usuario(user_id, dias, added_by, username=None, nombre=None):
    """Añade un usuario o extiende su suscripción. Devuelve la nueva fecha."""
    ahora = datetime.now()
    conn = sqlite3.connect(DB_PATH)

    existe = conn.execute(
        "SELECT premium_hasta FROM usuarios_autorizados WHERE user_id = ?",
        (user_id,)
    ).fetchone()

    base = ahora
    if existe and existe[0]:
        try:
            prev = datetime.fromisoformat(existe[0])
            base = max(ahora, prev)
        except Exception:
            base = ahora

    nueva = base + timedelta(days=dias)

    if existe:
        conn.execute("""
            UPDATE usuarios_autorizados SET premium_hasta = ?, username = COALESCE(?, username)
            WHERE user_id = ?
        """, (nueva.isoformat(), username, user_id))
    else:
        conn.execute("""
            INSERT INTO usuarios_autorizados
            (user_id, username, nombre, premium_hasta, added_by, added_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (user_id, username, nombre, nueva.isoformat(), added_by, ahora.isoformat()))

    conn.commit()
    conn.close()
    return nueva


def quitar_usuario(user_id):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute("DELETE FROM usuarios_autorizados WHERE user_id = ?", (user_id,))
    conn.commit()
    filas = cur.rowcount
    conn.close()
    return filas > 0


def listar_usuarios():
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("""
        SELECT user_id, username, nombre, premium_hasta, added_at
        FROM usuarios_autorizados ORDER BY added_at DESC
    """).fetchall()
    conn.close()
    return rows


# ---------------------------------------------------------------------------
# Pagos
# ---------------------------------------------------------------------------
def registrar_pago(user_id, username, foto_file_id, monto):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute("""
        INSERT INTO pagos (user_id, username, foto_file_id, monto, estado, creado_en)
        VALUES (?, ?, ?, ?, 'pendiente', ?)
    """, (user_id, username, foto_file_id, monto, datetime.now().isoformat()))
    conn.commit()
    pid = cur.lastrowid
    conn.close()
    return pid


def get_pago(pago_id):
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("""
        SELECT id, user_id, username, foto_file_id, monto, estado, creado_en
        FROM pagos WHERE id = ?
    """, (pago_id,)).fetchone()
    conn.close()
    return row


def aprobar_pago(pago_id, admin_id):
    """Aprueba un pago y extiende la suscripción. Devuelve (user_id, nueva_fecha)."""
    conn = sqlite3.connect(DB_PATH)
    pago = conn.execute("""
        SELECT user_id FROM pagos WHERE id = ? AND estado = 'pendiente'
    """, (pago_id,)).fetchone()
    if not pago:
        conn.close()
        return None
    user_id = pago[0]
    conn.execute("""
        UPDATE pagos SET estado = 'aprobado', aprobado_por = ?, aprobado_en = ?
        WHERE id = ?
    """, (admin_id, datetime.now().isoformat(), pago_id))
    conn.commit()
    conn.close()
    nueva_fecha = agregar_o_extender_usuario(user_id, DIAS_SUSCRIPCION, admin_id)
    return user_id, nueva_fecha


def rechazar_pago(pago_id, admin_id, nota=""):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute("""
        UPDATE pagos SET estado = 'rechazado', aprobado_por = ?, aprobado_en = ?, nota = ?
        WHERE id = ? AND estado = 'pendiente'
    """, (admin_id, datetime.now().isoformat(), nota, pago_id))
    conn.commit()
    filas = cur.rowcount
    conn.close()
    return filas > 0


def listar_pagos_pendientes():
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("""
        SELECT id, user_id, username, monto, creado_en
        FROM pagos WHERE estado = 'pendiente'
        ORDER BY creado_en ASC
    """).fetchall()
    conn.close()
    return rows


# ---------------------------------------------------------------------------
# Cache y predicciones
# ---------------------------------------------------------------------------
def cache_get(key, ttl):
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT data, ts FROM cache WHERE key = ?", (key,)).fetchone()
    conn.close()
    if not row:
        return None
    data, ts = row
    if time.time() - ts > ttl:
        return None
    return json.loads(data)


def cache_set(key, data):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("INSERT OR REPLACE INTO cache (key, data, ts) VALUES (?, ?, ?)",
                 (key, json.dumps(data), time.time()))
    conn.commit()
    conn.close()


def guardar_prediccion(p):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute("""
        INSERT INTO predicciones (
            user_id, username, match_id, liga, liga_nombre, local, visitante, fecha,
            prob_local, prob_empate, prob_visitante, prob_over25, prob_ambos,
            xg_local, xg_visitante, goles_total, tarjetas_total, over45_tarjetas,
            prediccion, confianza, creada_en, estado
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pendiente')
    """, (
        p['user_id'], p.get('username'), p['match_id'], p['liga'], p['liga_nombre'],
        p['local'], p['visitante'], p['fecha'],
        p['prob_local'], p['prob_empate'], p['prob_visitante'],
        p['prob_over25'], p['prob_ambos'],
        p['xg_local'], p['xg_visitante'], p['goles_total'],
        p['tarjetas_total'], p['over45_tarjetas'],
        p['prediccion'], p['confianza'], datetime.now().isoformat()
    ))
    conn.commit()
    pid = cur.lastrowid
    conn.close()
    return pid


def predicciones_user(user_id, limite=5):
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("""
        SELECT id, local, visitante, fecha, prediccion, confianza,
               prob_local, prob_empate, prob_visitante, estado, liga_nombre
        FROM predicciones WHERE user_id = ?
        ORDER BY id DESC LIMIT ?
    """, (user_id, limite)).fetchall()
    conn.close()
    return rows


def marcar_resultado(pred_id, estado, marcada_por):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute("""
        UPDATE predicciones SET estado = ?, marcada_por = ?, marcada_en = ?
        WHERE id = ? AND estado = 'pendiente'
    """, (estado, marcada_por, datetime.now().isoformat(), pred_id))
    conn.commit()
    filas = cur.rowcount
    conn.close()
    return filas > 0


def resumen_user(user_id):
    conn = sqlite3.connect(DB_PATH)
    rows = dict(conn.execute("""
        SELECT estado, COUNT(*) FROM predicciones
        WHERE user_id = ? AND estado != 'pendiente'
        GROUP BY estado
    """, (user_id,)).fetchall())
    pendientes = conn.execute("""
        SELECT COUNT(*) FROM predicciones WHERE user_id = ? AND estado = 'pendiente'
    """, (user_id,)).fetchone()[0]
    conn.close()
    return rows.get('acierto', 0), rows.get('fallo', 0), pendientes


def get_prediccion_by_id(pred_id):
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("""
        SELECT id, user_id, local, visitante, prediccion, estado
        FROM predicciones WHERE id = ?
    """, (pred_id,)).fetchone()
    conn.close()
    return row


# ============================================================================
# MIDDLEWARE PREMIUM
# ============================================================================
async def auth_middleware(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        raise ApplicationHandlerStop

    # Admin siempre pasa
    if ADMIN_ID and user.id == ADMIN_ID:
        return

    # Fotos: siempre pasan (el handler decide si es captura de pago o no)
    if update.message and update.message.photo:
        return

    # Comandos libres: pasan
    if update.message and update.message.text and update.message.text.startswith("/"):
        cmd = update.message.text.split()[0].lower().split("@")[0]
        if cmd in COMANDOS_LIBRES:
            return

    # Callbacks libres (flujo premium)
    if update.callback_query and update.callback_query.data:
        for pref in CALLBACKS_LIBRES:
            if update.callback_query.data.startswith(pref):
                return

    # Verificar suscripción
    try:
        estado = estado_suscripcion(user.id)
    except Exception as e:
        log(f"⚠️ Error verificando suscripción user={user.id}: {e}")
        estado = "no_autorizado"

    if estado == "activo":
        return  # usuario premium, adelante

    # No premium: mostrar pantalla premium y detener
    es_grupo = update.effective_chat and update.effective_chat.type in ("group", "supergroup")

    if update.callback_query:
        try:
            await update.callback_query.answer(
                "💎 Necesitas ser premium. Usa /premium para más info.",
                show_alert=True
            )
        except Exception:
            pass
        raise ApplicationHandlerStop

    if es_grupo:
        # En grupo: silencio para no spamear
        log(f"⛔ (grupo) user {user.id} no premium")
        raise ApplicationHandlerStop

    # En privado: mensaje premium
    log(f"⛔ (privado) user {user.id} no premium ({estado})")
    await _enviar_pantalla_premium(update.message, user, estado)
    raise ApplicationHandlerStop


async def _enviar_pantalla_premium(message, user, estado):
    """Mensaje promocional para usuarios no premium."""
    if estado == "expirado":
        encabezado = "⚠️ *Tu suscripción expiró*"
        fecha = obtener_premium_hasta(user.id)
        if fecha:
            extra = f"\n📅 Expiró el *{fecha.strftime('%d/%m/%Y %H:%M')}*"
        else:
            extra = ""
    else:
        encabezado = "💎 *Contenido Premium*"
        extra = ""

    texto = (
        f"{encabezado}{extra}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🏆 *ANALIZADOR DE APUESTAS PRO*\n\n"
        f"Este bot usa análisis estadístico avanzado:\n"
        f"  🎲 20,000 simulaciones Montecarlo por partido\n"
        f"  📊 Stats de toda la temporada de cada equipo\n"
        f"  ⚽ Mercados de goles + 🟨 tarjetas\n"
        f"  🖼️ Imagen profesional por predicción\n"
        f"  📋 Historial personal de aciertos\n\n"
        f"💎 *Suscripción Premium:*\n"
        f"  💵 *{PRECIO_CUP} CUP / mes*\n"
        f"  📅 Acceso por {DIAS_SUSCRIPCION} días\n"
        f"  🔄 Renovable cuando quieras\n\n"
        f"👉 Pulsa el botón para ver los datos de pago."
    )

    kb = [
        [InlineKeyboardButton("💎 Hacerme Premium", callback_data="premium:info")],
    ]
    if estado == "expirado":
        kb.insert(0, [InlineKeyboardButton("🔄 Renovar", callback_data="premium:info")])

    try:
        await message.reply_text(texto, parse_mode="Markdown",
                                  reply_markup=InlineKeyboardMarkup(kb))
    except Exception as e:
        log(f"⚠️ No se pudo enviar pantalla premium: {e}")


# ============================================================================
# API CLIENT
# ============================================================================
def _get(endpoint, params=None, ttl=3600):
    key = endpoint + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    cached = cache_get(key, ttl)
    if cached is not None:
        log(f"💾 cache HIT  {key}")
        return cached
    log(f"🌐 cache MISS {key}")

    global _last_call
    delta = time.time() - _last_call
    if delta < 6:
        time.sleep(6 - delta)

    try:
        r = requests.get(f"{BASE}/{endpoint}", headers=HEADERS, params=params, timeout=20)
    except requests.RequestException as e:
        raise Exception(f"Error de red: {e}")
    _last_call = time.time()

    if r.status_code == 429:
        raise Exception("Rate limit (10 req/min). Espera un momento.")
    if r.status_code == 403:
        raise Exception("API key inválida o sin permisos.")
    if r.status_code != 200:
        raise Exception(f"API {r.status_code}: {r.text[:200]}")

    data = r.json()
    cache_set(key, data)
    return data


def get_partidos_por_jornada(cid, limite=10):
    hoy = date.today().isoformat()
    try:
        data_hoy = _get(f"competitions/{cid}/matches",
                        {"dateFrom": hoy, "dateTo": hoy}, ttl=TTL_FIXTURES)
        partidos_hoy = data_hoy.get('matches', [])
        if partidos_hoy:
            partidos_hoy.sort(key=lambda x: x['utcDate'])
            return partidos_hoy[:limite], "hoy"
    except Exception as e:
        log(f"⚠️ Error buscando partidos de hoy: {e}")

    hasta = (date.today() + timedelta(days=90)).isoformat()
    data_fut = _get(f"competitions/{cid}/matches",
                    {"dateFrom": hoy, "dateTo": hasta}, ttl=TTL_FIXTURES)
    todos = data_fut.get('matches', [])
    futuros = [m for m in todos if m.get('status') in ('SCHEDULED', 'TIMED')]

    if not futuros:
        return [], "sin partidos próximos"

    matchdays = [m.get('matchday') for m in futuros if m.get('matchday') is not None]
    if matchdays:
        proxima = min(matchdays)
        jornada = [m for m in futuros if m.get('matchday') == proxima]
        jornada.sort(key=lambda x: x['utcDate'])
        return jornada[:limite], f"jornada {proxima} (próxima sin jugar)"

    futuros.sort(key=lambda x: x['utcDate'])
    return futuros[:limite], "próximos partidos"


def _get_match(match_id):
    try:
        data = _get(f"matches/{match_id}", ttl=TTL_FIXTURES)
        if isinstance(data, dict) and 'homeTeam' in data:
            return data
        if isinstance(data, dict) and data.get('matches'):
            return data['matches'][0]
        return None
    except Exception as e:
        log(f"⚠️ Error _get_match({match_id}): {e}")
        return None


def obtener_matches_equipo(team_id, cid, limite=20):
    key = f"teams/{team_id}/matches?competitions={cid}&status=FINISHED&limit={limite}"
    cached = cache_get(key, TTL_TEAM_MATCHES)
    if cached is not None:
        log(f"💾 cache HIT stats team={team_id} liga={cid}")
        if isinstance(cached, dict):
            return cached.get('matches', [])
        return cached

    log(f"🌐 cache MISS stats team={team_id} liga={cid}")
    global _last_call
    delta = time.time() - _last_call
    if delta < 6:
        time.sleep(6 - delta)

    try:
        r = requests.get(
            f"{BASE}/teams/{team_id}/matches",
            headers=HEADERS,
            params={"competitions": cid, "status": "FINISHED", "limit": limite},
            timeout=20
        )
    except requests.RequestException as e:
        raise Exception(f"Error de red stats: {e}")
    _last_call = time.time()

    if r.status_code == 429:
        raise Exception("Rate limit (10 req/min) al pedir stats. Espera.")
    if r.status_code != 200:
        raise Exception(f"API stats {r.status_code}: {r.text[:200]}")

    data = r.json()
    cache_set(key, data)
    return data.get('matches', [])


def obtener_standings(cid):
    key = f"competitions/{cid}/standings"
    cached = cache_get(key, TTL_STANDINGS)
    if cached is not None:
        return cached
    return _get(f"competitions/{cid}/standings", ttl=TTL_STANDINGS)


def stats_desde_matches(matches, team_id, condicion):
    gf = gc = partidos = w = d = l = 0
    tarjetas_amarillas = 0
    tarjetas_rojas = 0
    partidos_con_tarjeta = 0

    for m in matches:
        if m.get('status') != 'FINISHED':
            continue
        hid = m['homeTeam']['id']
        aid = m['awayTeam']['id']
        if team_id not in (hid, aid):
            continue
        es_local = (hid == team_id)
        if condicion == 'home' and not es_local:
            continue
        if condicion == 'away' and es_local:
            continue

        score = m.get('score', {}).get('fullTime', {})
        gh = score.get('home')
        ga = score.get('away')
        if gh is None or ga is None:
            continue

        if es_local:
            gf += gh; gc += ga
            if gh > ga: w += 1
            elif gh == ga: d += 1
            else: l += 1
        else:
            gf += ga; gc += gh
            if ga > gh: w += 1
            elif ga == gh: d += 1
            else: l += 1

        bookings = m.get('bookings', []) or []
        amarillas_equipo = 0
        for b in bookings:
            team_book = b.get('team', {}).get('id')
            if team_book != team_id:
                continue
            card = b.get('card', '')
            if card in ('YELLOW_CARD', 'RED_CARD', 'YELLOW_RED_CARD'):
                amarillas_equipo += 1
                if card == 'RED_CARD':
                    tarjetas_rojas += 1
        tarjetas_amarillas += amarillas_equipo
        if amarillas_equipo > 0:
            partidos_con_tarjeta += 1

        partidos += 1

    if partidos == 0:
        return None

    return {
        'partidos': partidos, 'victorias': w, 'empates': d, 'derrotas': l,
        '%_victorias': w / partidos * 100,
        '%_empates': d / partidos * 100,
        '%_derrotas': l / partidos * 100,
        'goles_favor': gf / partidos,
        'goles_contra': gc / partidos,
        'tarjetas_media': tarjetas_amarillas / partidos,
        'tarjetas_rojas_media': tarjetas_rojas / partidos,
        'prob_recibe_tarjeta': (partidos_con_tarjeta / partidos) * 100,
    }


def stats_desde_standings(standings, team_id):
    for tabla in standings.get('standings', []):
        if tabla.get('type') != 'TOTAL':
            continue
        for row in tabla.get('table', []):
            if row['team']['id'] == team_id:
                pg = row.get('playedGames', 1) or 1
                return {
                    'partidos': pg,
                    'victorias': row.get('won', 0),
                    'empates': row.get('draw', 0),
                    'derrotas': row.get('lost', 0),
                    '%_victorias': row.get('won', 0) / pg * 100,
                    '%_empates': row.get('draw', 0) / pg * 100,
                    '%_derrotas': row.get('lost', 0) / pg * 100,
                    'goles_favor': (row.get('goalsFor', 0) or 0) / pg,
                    'goles_contra': (row.get('goalsAgainst', 0) or 0) / pg,
                }
    return None


def obtener_stats_equipo(team_id, cid, condicion):
    try:
        matches = obtener_matches_equipo(team_id, cid, limite=20)
    except Exception as e:
        log(f"⚠️ No se pudieron obtener matches team={team_id}: {e}")
        matches = []

    stats = stats_desde_matches(matches, team_id, condicion)

    if (not stats or stats['partidos'] < 3) and matches:
        log(f"ℹ️ team={team_id} pocos partidos en '{condicion}', usando todos")
        stats_all = stats_desde_matches(matches, team_id, 'all')
        if stats_all:
            stats = stats_all

    if not stats or stats['partidos'] < 3:
        log(f"ℹ️ team={team_id} sin datos suficientes, usando standings")
        try:
            standings = obtener_standings(cid)
            stats_st = stats_desde_standings(standings, team_id)
            if stats_st:
                stats = stats_st
        except Exception as e:
            log(f"⚠️ Error standings: {e}")

    return stats


# ============================================================================
# MONTECARLO
# ============================================================================
class SimuladorMontecarlo:
    def __init__(self, n=20000):
        self.n = n

    def ejecutar(self, sl, sv, factor_localia=0.45):
        xg_l = sl['goles_favor'] * 0.60 + sv['goles_contra'] * 0.40 + 0.10
        xg_v = sv['goles_favor'] * 0.60 + sl['goles_contra'] * 0.40 + 0.10
        xg_l *= (1 + factor_localia * 0.10)
        xg_l = max(0.3, min(3.5, xg_l))
        xg_v = max(0.3, min(3.5, xg_v))

        gl = np.random.poisson(xg_l, self.n)
        gv = np.random.poisson(xg_v, self.n)
        total = gl + gv

        tarj_l_media = sl.get('tarjetas_media', 2.2) * 0.95
        tarj_v_media = sv.get('tarjetas_media', 2.6) * 1.10
        tarj_l_media = max(0.5, min(5.0, tarj_l_media))
        tarj_v_media = max(0.5, min(5.0, tarj_v_media))

        tl = np.random.poisson(tarj_l_media, self.n)
        tv = np.random.poisson(tarj_v_media, self.n)
        tarjetas_total = tl + tv

        return {
            '1': float(np.mean(gl > gv)) * 100,
            'X': float(np.mean(gl == gv)) * 100,
            '2': float(np.mean(gl < gv)) * 100,
            'over_15': float(np.mean(total > 1.5)) * 100,
            'over_25': float(np.mean(total > 2.5)) * 100,
            'over_35': float(np.mean(total > 3.5)) * 100,
            'ambos_marcan': float(np.mean((gl > 0) & (gv > 0))) * 100,
            'goles_local_medio': float(np.mean(gl)),
            'goles_visitante_medio': float(np.mean(gv)),
            'goles_total_medio': float(np.mean(total)),
            'xg_local': float(xg_l),
            'xg_visitante': float(xg_v),
            'tarjetas_local_medio': float(np.mean(tl)),
            'tarjetas_visitante_medio': float(np.mean(tv)),
            'tarjetas_total_medio': float(np.mean(tarjetas_total)),
            'over_35_tarjetas': float(np.mean(tarjetas_total > 3.5)) * 100,
            'over_45_tarjetas': float(np.mean(tarjetas_total > 4.5)) * 100,
            'over_55_tarjetas': float(np.mean(tarjetas_total > 5.5)) * 100,
            'ambos_tarjeta': float(np.mean((tl > 0) & (tv > 0))) * 100,
        }


# ============================================================================
# PNG
# ============================================================================
def _trunc(s, n=14):
    return s if len(s) <= n else s[:n-1] + "…"


def generar_png(info, prob, pred_id):
    fig = Figure(figsize=(10, 15), facecolor='#0f1923')
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 10); ax.set_ylim(0, 15); ax.axis('off')

    ax.add_patch(Rectangle((0, 14), 10, 1, facecolor='#1a2332'))
    ax.text(5, 14.65, 'PREDICCIÓN PREMIUM', color='#f1c40f', fontsize=22,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 14.15, info['liga_nombre'], color='#7f8c8d', fontsize=12,
            ha='center', va='center')

    ax.text(2.5, 13.0, _trunc(info['home'], 15), color='#3498db', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 13.0, 'VS', color='#e74c3c', fontsize=15,
            ha='center', va='center', fontweight='bold')
    ax.text(7.5, 13.0, _trunc(info['away'], 15), color='#e74c3c', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 12.3, info['fecha'], color='#7f8c8d', fontsize=10,
            ha='center', va='center')

    ax.text(5, 11.4, 'PROBABILIDADES 1X2', color='white', fontsize=14,
            ha='center', va='center', fontweight='bold')
    y = 10.6
    for label, val, color in [
        ('Local', prob['1'], '#2ecc71'),
        ('Empate', prob['X'], '#f1c40f'),
        ('Visitante', prob['2'], '#e74c3c'),
    ]:
        ax.add_patch(Rectangle((1.8, y-0.15), 6, 0.3, facecolor='#2c3e50'))
        ax.add_patch(Rectangle((1.8, y-0.15), 6*(val/100), 0.3, facecolor=color))
        ax.text(1.6, y, label, color='white', fontsize=11, ha='right', va='center')
        ax.text(8.1, y, f'{val:.1f}%', color=color, fontsize=12,
                ha='left', va='center', fontweight='bold')
        y -= 0.6

    maxp = max(prob['1'], prob['X'], prob['2'])
    if maxp == prob['1']:
        pt, pc = f'GANA {_trunc(info["home"], 12)}', '#2ecc71'
    elif maxp == prob['2']:
        pt, pc = f'GANA {_trunc(info["away"], 12)}', '#e74c3c'
    else:
        pt, pc = 'EMPATE', '#f1c40f'

    ax.add_patch(FancyBboxPatch((1, 8.2), 8, 0.9,
                                 boxstyle="round,pad=0.05",
                                 facecolor='#1a2332', edgecolor=pc, linewidth=2.5))
    ax.text(5, 8.65, f'{pt}  ({maxp:.1f}%)', color=pc, fontsize=15,
            ha='center', va='center', fontweight='bold')

    ax.text(5, 7.5, 'GOLES ESPERADOS', color='white', fontsize=14,
            ha='center', va='center', fontweight='bold')
    y = 6.8
    for label, val in [
        ('xG Local', prob['xg_local']),
        ('xG Visitante', prob['xg_visitante']),
        ('Total', prob['goles_total_medio']),
    ]:
        ax.text(1.5, y, label, color='#bdc3c7', fontsize=11, ha='left', va='center')
        ax.text(8.5, y, f'{val:.2f}', color='#ecf0f1', fontsize=12,
                ha='right', va='center', fontweight='bold')
        y -= 0.45

    ax.text(5, 5.1, 'MERCADOS GOLES', color='white', fontsize=13,
            ha='center', va='center', fontweight='bold')
    y = 4.5
    for label, val in [
        ('Over 1.5', prob['over_15']),
        ('Over 2.5', prob['over_25']),
        ('Over 3.5', prob['over_35']),
        ('Ambos marcan', prob['ambos_marcan']),
    ]:
        ax.text(1.3, y, label, color='#bdc3c7', fontsize=10, ha='left', va='center')
        ax.add_patch(Rectangle((4.8, y-0.10), 3.5, 0.20, facecolor='#2c3e50'))
        ax.add_patch(Rectangle((4.8, y-0.10), 3.5*(val/100), 0.20, facecolor='#3498db'))
        ax.text(8.5, y, f'{val:.1f}%', color='#3498db', fontsize=10,
                ha='right', va='center', fontweight='bold')
        y -= 0.40

    ax.text(5, 2.5, '🟨 TARJETAS', color='#f1c40f', fontsize=13,
            ha='center', va='center', fontweight='bold')
    y = 1.9
    ax.text(1.3, y, 'Media Local', color='#bdc3c7', fontsize=10, ha='left', va='center')
    ax.text(8.5, y, f"{prob['tarjetas_local_medio']:.1f}",
            color='#ecf0f1', fontsize=11, ha='right', va='center', fontweight='bold')
    y -= 0.35
    ax.text(1.3, y, 'Media Visitante', color='#bdc3c7', fontsize=10, ha='left', va='center')
    ax.text(8.5, y, f"{prob['tarjetas_visitante_medio']:.1f}",
            color='#ecf0f1', fontsize=11, ha='right', va='center', fontweight='bold')
    y -= 0.35
    ax.text(1.3, y, 'Total esperado', color='#f1c40f', fontsize=10, ha='left', va='center')
    ax.text(8.5, y, f"{prob['tarjetas_total_medio']:.1f}",
            color='#f1c40f', fontsize=12, ha='right', va='center', fontweight='bold')
    y -= 0.35
    ax.text(1.3, y, 'Over 4.5 tarjetas', color='#bdc3c7', fontsize=10, ha='left', va='center')
    ax.add_patch(Rectangle((4.8, y-0.10), 3.5, 0.20, facecolor='#2c3e50'))
    ax.add_patch(Rectangle((4.8, y-0.10), 3.5*(prob['over_45_tarjetas']/100), 0.20,
                            facecolor='#f1c40f'))
    ax.text(8.5, y, f"{prob['over_45_tarjetas']:.1f}%", color='#f1c40f',
            fontsize=10, ha='right', va='center', fontweight='bold')

    if maxp > 50:
        conf, conf_col = 'ALTA', '#2ecc71'
    elif maxp > 40:
        conf, conf_col = 'MEDIA', '#f1c40f'
    else:
        conf, conf_col = 'BAJA', '#e67e22'
    ax.add_patch(FancyBboxPatch((3.5, 0.25), 3, 0.4,
                                 boxstyle="round,pad=0.05",
                                 facecolor=conf_col, edgecolor='none'))
    ax.text(5, 0.45, f'CONFIANZA {conf}', color='white', fontsize=11,
            ha='center', va='center', fontweight='bold')

    ax.text(0.3, 0.08, f'Predicción #{pred_id}', color='#7f8c8d', fontsize=9,
            ha='left', va='center')
    ax.text(9.7, 0.08, datetime.now().strftime('%d/%m/%Y %H:%M'),
            color='#7f8c8d', fontsize=9, ha='right', va='center')

    buf = BytesIO()
    fig.savefig(buf, format='png', dpi=100, facecolor='#0f1923',
                bbox_inches='tight', pad_inches=0.1)
    buf.seek(0)
    return buf


# ============================================================================
# STATE / HELPERS
# ============================================================================
STATE = {}


def st(uid):
    if uid not in STATE:
        STATE[uid] = {}
    return STATE[uid]


def texto_resultado(info, prob, pred_id):
    maxp = max(prob['1'], prob['X'], prob['2'])
    if maxp == prob['1']:
        pred = f"🏠 {info['home']}"
    elif maxp == prob['2']:
        pred = f"✈️ {info['away']}"
    else:
        pred = "🤝 Empate"
    conf = "ALTA" if maxp > 50 else ("MEDIA" if maxp > 40 else "BAJA")
    return (
        f"🏆 *{info['home']} vs {info['away']}*\n"
        f"📅 {info['fecha']}  ·  {info['liga_nombre']}\n\n"
        f"🔮 *Predicción:* {pred} ({maxp:.1f}%)\n"
        f"🎯 Confianza: *{conf}*\n\n"
        f"⚽ *Goles:* Over 2.5 {prob['over_25']:.0f}% · "
        f"Ambos marcan {prob['ambos_marcan']:.0f}%\n"
        f"🟨 *Tarjetas:* Total {prob['tarjetas_total_medio']:.1f} "
        f"(Over 4.5: {prob['over_45_tarjetas']:.0f}%)\n"
        f"🆔 Predicción #{pred_id}"
    )


# ============================================================================
# HANDLERS: START / MENÚ
# ============================================================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    estado = estado_suscripcion(user.id)

    # Por seguridad, si llega aquí y no está activo, redirigir a premium
    if estado not in ("admin", "activo"):
        await _enviar_pantalla_premium(update.message, user, estado)
        return

    if estado == "admin":
        badge = "👑 *ADMIN*"
    else:
        restante = texto_tiempo_restante(user.id)
        badge = f"💎 *Premium* · ⏳ {restante}"

    texto = (
        f"🏆 *ANALIZADOR DE APUESTAS PRO*\n"
        f"{badge}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 Stats históricas + 20,000 simulaciones\n"
        f"⚽ Goles · 🟨 Tarjetas\n"
        f"🖼️ Imagen profesional por predicción\n\n"
        f"Elige una opción:"
    )
    kb = [
        [InlineKeyboardButton("⚽ Predecir partido", callback_data="menu:predecir")],
        [InlineKeyboardButton("📋 Mis predicciones", callback_data="menu:mispreds"),
         InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen")],
        [InlineKeyboardButton("💎 Mi suscripción", callback_data="premium:mipremium"),
         InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
    ]
    await update.message.reply_text(texto, parse_mode="Markdown",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def menu_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":", 1)[1]

    if accion == "main":
        # Reciclar cmd_start pero con edit
        user = q.from_user
        estado = estado_suscripcion(user.id)
        if estado not in ("admin", "activo"):
            await _enviar_pantalla_premium(q.message, user, estado)
            return
        if estado == "admin":
            badge = "👑 *ADMIN*"
        else:
            badge = f"💎 *Premium* · ⏳ {texto_tiempo_restante(user.id)}"
        texto = (
            f"🏆 *ANALIZADOR DE APUESTAS PRO*\n{badge}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Elige una opción:"
        )
        kb = [
            [InlineKeyboardButton("⚽ Predecir partido", callback_data="menu:predecir")],
            [InlineKeyboardButton("📋 Mis predicciones", callback_data="menu:mispreds"),
             InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen")],
            [InlineKeyboardButton("💎 Mi suscripción", callback_data="premium:mipremium"),
             InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
        ]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "predecir":
        kb = [[InlineKeyboardButton(n, callback_data=f"liga:{cid}")]
              for cid, n in COMPETICIONES.items()]
        kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")])
        await q.edit_message_text("🏆 *Elige un torneo*", parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb)); return

    if accion == "ayuda":
        texto = (
            "ℹ️ *AYUDA*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "🔮 *Flujo principal:*\n"
            "  /start → Predecir partido → Crear predicción\n\n"
            "📋 *Comandos:*\n"
            "  /start — Menú principal\n"
            "  /ligas — Torneos disponibles\n"
            "  /mispredicciones — Tus últimas 5\n"
            "  /resumen — Tu historial\n"
            "  /resultado <id> ✅|❌ — Marcar resultado\n"
            "  /premium — Ver info de suscripción\n"
            "  /mipremium — Ver tu suscripción\n"
            "  /whoami — Ver tu ID y estado\n"
            "  /ayuda — Esta ayuda\n\n"
            "👑 *Solo admin:*\n"
            "  /adduser <id> [días] — Añadir/renovar usuario\n"
            "  /removeuser <id> — Quitar acceso\n"
            "  /listusers — Lista de usuarios\n"
            "  /pendientes — Pagos pendientes\n"
            "  /aprobar <pago_id> — Aprobar pago\n"
            "  /rechazar <pago_id> [nota] — Rechazar pago"
        )
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")]]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb)); return

    if accion == "resumen":
        await mostrar_resumen(q); return

    if accion == "mispreds":
        await mostrar_mispreds(q); return


# ============================================================================
# HANDLERS: PREMIUM (pago)
# ============================================================================
async def premium_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":", 1)[1]

    if accion == "info":
        texto = (
            f"💎 *SUSCRIPCIÓN PREMIUM*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"💵 *Precio:* {PRECIO_CUP} CUP\n"
            f"📅 *Duración:* {DIAS_SUSCRIPCION} días\n\n"
            f"📲 *Datos de pago (Transfermóvil):*\n"
            f"  💳 Tarjeta: `{TARJETA}`\n"
            f"  🔢 Confirmación: `{NUM_VERIFICACION}`\n"
            f"  💰 Importe: `{PRECIO_CUP} CUP`\n\n"
            f"📝 *Cómo pagar:*\n"
            f"1️⃣ Abre Transfermóvil\n"
            f"2️⃣ Selecciona \"Transferir\"\n"
            f"3️⃣ Ingresa la tarjeta de arriba\n"
            f"4️⃣ Pon el importe exacto: *{PRECIO_CUP} CUP*\n"
            f"5️⃣ Confirma la operación\n"
            f"6️⃣ Toma captura del comprobante\n"
            f"7️⃣ Envíala a este bot con 📸\n\n"
            f"⏳ *Tu pago será revisado manualmente.* "
            f"Recibirás una notificación cuando sea aprobado.\n\n"
            f"👇 Cuando tengas la captura, pulsa el botón."
        )
        kb = [
            [InlineKeyboardButton("📸 Enviar captura", callback_data="premium:enviar")],
            [InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")],
        ]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb)); return

    if accion == "enviar":
        texto = (
            "📸 *Envía la captura ahora*\n\n"
            "Adjunta la foto del comprobante de Transfermóvil "
            "como una *imagen* (no como archivo).\n\n"
            "El bot la reenviará al equipo de administración para su verificación."
        )
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="premium:info")]]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb)); return

    if accion == "mipremium":
        user = q.from_user
        estado = estado_suscripcion(user.id)
        if estado == "admin":
            texto = "👑 *Eres el administrador*\nAcceso total sin límite."
        elif estado == "activo":
            fecha = obtener_premium_hasta(user.id)
            restante = texto_tiempo_restante(user.id)
            texto = (
                f"💎 *SUSCRIPCIÓN ACTIVA*\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📅 Vence: *{fecha.strftime('%d/%m/%Y %H:%M')}*\n"
                f"⏳ Te quedan: *{restante}*\n\n"
                f"Para renovar, pulsa el botón."
            )
        elif estado == "expirado":
            fecha = obtener_premium_hasta(user.id)
            texto = (
                f"⚠️ *SUSCRIPCIÓN EXPIRADA*\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📅 Expiró: *{fecha.strftime('%d/%m/%Y %H:%M') if fecha else '?'}*\n\n"
                f"Renueva para seguir usando el bot."
            )
        else:
            texto = "💎 Aún no tienes suscripción activa."
        kb = [
            [InlineKeyboardButton("💎 Renovar / Pagar", callback_data="premium:info")],
            [InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")],
        ]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb)); return


async def cmd_premium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = (
        f"💎 *SUSCRIPCIÓN PREMIUM*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"💵 *Precio:* {PRECIO_CUP} CUP\n"
        f"📅 *Duración:* {DIAS_SUSCRIPCION} días\n\n"
        f"📲 *Datos de pago (Transfermóvil):*\n"
        f"  💳 Tarjeta: `{TARJETA}`\n"
        f"  🔢 Confirmación: `{NUM_VERIFICACION}`\n"
        f"  💰 Importe: `{PRECIO_CUP} CUP`\n\n"
        f"Después de pagar, envía la captura del comprobante al bot."
    )
    kb = [
        [InlineKeyboardButton("📸 Enviar captura", callback_data="premium:enviar")],
    ]
    await update.message.reply_text(texto, parse_mode="Markdown",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def cmd_mipremium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    estado = estado_suscripcion(user.id)
    if estado == "admin":
        texto = "👑 *Eres el administrador*"
    elif estado == "activo":
        fecha = obtener_premium_hasta(user.id)
        texto = (
            f"💎 *Suscripción activa*\n"
            f"📅 Vence: *{fecha.strftime('%d/%m/%Y %H:%M')}*\n"
            f"⏳ Te quedan: *{texto_tiempo_restante(user.id)}*"
        )
    elif estado == "expirado":
        fecha = obtener_premium_hasta(user.id)
        texto = (
            f"⚠️ *Suscripción expirada*\n"
            f"📅 Expiró: *{fecha.strftime('%d/%m/%Y %H:%M') if fecha else '?'}*\n"
            f"Usa /premium para renovar."
        )
    else:
        texto = "💎 Aún no tienes suscripción. Usa /premium."
    await update.message.reply_text(texto, parse_mode="Markdown")


# ============================================================================
# HANDLER: CAPTURA DE PAGO (FOTO)
# ============================================================================
async def foto_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    estado = estado_suscripcion(user.id)

    # Admin y premium activos no necesitan enviar capturas
    if estado == "admin":
        return
    if estado == "activo":
        await update.message.reply_text(
            "💎 Ya eres premium. No necesitas enviar captura.\n"
            "Usa /mipremium para ver tu estado."
        )
        return

    # Guardar captura
    foto = update.message.photo[-1]  # mayor resolución
    file_id = foto.file_id

    pago_id = registrar_pago(user.id, user.username, file_id, PRECIO_CUP)

    # Responder al usuario
    await update.message.reply_text(
        f"✅ *Captura recibida*\n\n"
        f"🆔 Pago: *#{pago_id}*\n"
        f"💵 Monto declarado: *{PRECIO_CUP} CUP*\n"
        f"⏳ Estado: *Pendiente de revisión*\n\n"
        f"El administrador revisará tu pago y recibirás una notificación. "
        f"Cuando sea aprobado, escribe /start de nuevo.",
        parse_mode="Markdown"
    )

    # Reenviar al grupo admin
    if GRUPO_ADMIN_ID:
        try:
            ahora = datetime.now()
            caption = (
                f"🆕 *PAGO PENDIENTE #{pago_id}*\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 Usuario: @{user.username or user.first_name}\n"
                f"🆔 ID: `{user.id}`\n"
                f"💵 Monto: *{PRECIO_CUP} CUP*\n"
                f"📅 Enviado: {ahora.strftime('%d/%m/%Y %H:%M')}\n\n"
                f"✅ Aprobar = añade {DIAS_SUSCRIPCION} días\n"
                f"❌ Rechazar = el usuario recibe notificación"
            )
            kb = [
                [InlineKeyboardButton("✅ Aprobar", callback_data=f"pago:ok:{pago_id}"),
                 InlineKeyboardButton("❌ Rechazar", callback_data=f"pago:ko:{pago_id}")],
            ]
            await context.bot.send_photo(
                chat_id=GRUPO_ADMIN_ID,
                photo=file_id,
                caption=caption,
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(kb)
            )
        except Exception as e:
            log(f"⚠️ No se pudo reenviar al grupo admin: {e}")


# ============================================================================
# HANDLERS: APROBAR/RECHAZAR PAGO
# ============================================================================
async def pago_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    user = q.from_user

    # Solo admin puede aprobar/rechazar
    if user.id != ADMIN_ID:
        await q.answer("⛔ Solo el admin", show_alert=True)
        return

    await q.answer()
    parts = q.data.split(":")
    if len(parts) != 3:
        return
    accion = parts[1]
    pago_id = int(parts[2])

    if accion == "ok":
        resultado = aprobar_pago(pago_id, user.id)
        if not resultado:
            await q.edit_message_caption(
                caption=(q.message.caption or "") + "\n\n⚠️ Pago no encontrado o ya procesado.",
                parse_mode="Markdown"
            )
            return
        target_user_id, nueva_fecha = resultado
        # Editar mensaje del grupo admin
        try:
            await q.edit_message_caption(
                caption=(q.message.caption or "") +
                        f"\n\n✅ *APROBADO* por @{user.username or user.id}\n"
                        f"📅 Nueva expiración: *{nueva_fecha.strftime('%d/%m/%Y %H:%M')}*",
                parse_mode="Markdown"
            )
        except Exception:
            pass

        # Notificar al usuario
        try:
            restante = (nueva_fecha - datetime.now()).days
            await context.bot.send_message(
                chat_id=target_user_id,
                text=(
                    f"🎉 *¡PAGO APROBADO!*\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"💎 Ya eres *Premium*\n"
                    f"📅 Vence: *{nueva_fecha.strftime('%d/%m/%Y %H:%M')}*\n"
                    f"⏳ Duración: *{restante} días*\n\n"
                    f"Escribe /start para empezar a usar el bot."
                ),
                parse_mode="Markdown"
            )
        except Exception as e:
            log(f"⚠️ No se pudo notificar al usuario {target_user_id}: {e}")

        # Publicar en el grupo público
        if GRUPO_ID:
            try:
                await context.bot.send_message(
                    chat_id=GRUPO_ID,
                    text=(
                        f"💎 *NUEVA SUSCRIPCIÓN PREMIUM*\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"👤 @{q.message.caption.split('@')[1].split()[0] if '@' in (q.message.caption or '') else 'usuario'}\n"
                        f"📅 Pagado: *{datetime.now().strftime('%d/%m/%Y %H:%M')}*\n"
                        f"📅 Vence: *{nueva_fecha.strftime('%d/%m/%Y %H:%M')}*\n"
                        f"⏳ Tiempo restante: *{restante} días*\n"
                        f"💵 Monto: *{PRECIO_CUP} CUP*"
                    ),
                    parse_mode="Markdown"
                )
            except Exception as e:
                log(f"⚠️ No se pudo publicar en el grupo: {e}")

    elif accion == "ko":
        ok = rechazar_pago(pago_id, user.id, "Rechazado por admin")
        if not ok:
            await q.edit_message_caption(
                caption=(q.message.caption or "") + "\n\n⚠️ Pago no encontrado o ya procesado.",
                parse_mode="Markdown"
            )
            return
        # Buscar user_id del pago
        pago = get_pago(pago_id)
        target_user_id = pago[1] if pago else None

        try:
            await q.edit_message_caption(
                caption=(q.message.caption or "") +
                        f"\n\n❌ *RECHAZADO* por @{user.username or user.id}",
                parse_mode="Markdown"
            )
        except Exception:
            pass

        if target_user_id:
            try:
                await context.bot.send_message(
                    chat_id=target_user_id,
                    text=(
                        f"❌ *Pago rechazado*\n\n"
                        f"🆔 Pago: #{pago_id}\n\n"
                        f"El comprobante no pudo ser validado. "
                        f"Contacta con el administrador o vuelve a enviar "
                        f"una captura clara usando /premium."
                    ),
                    parse_mode="Markdown"
                )
            except Exception as e:
                log(f"⚠️ No se pudo notificar rechazo a {target_user_id}: {e}")


# ============================================================================
# HANDLERS: ADMIN
# ============================================================================
async def cmd_adduser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Solo admin.")
        return

    if not context.args:
        await update.message.reply_text(
            "Uso:\n"
            "`/adduser <user_id>` — añade/renueva con 30 días\n"
            "`/adduser <user_id> <días>` — días personalizados\n\n"
            "💡 El ID lo obtienes del mensaje del bot al usuario no autorizado.",
            parse_mode="Markdown"
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ ID inválido.")
        return

    dias = DIAS_SUSCRIPCION
    if len(context.args) > 1:
        try:
            dias = int(context.args[1])
        except ValueError:
            await update.message.reply_text("❌ Días inválidos.")
            return

    nueva = agregar_o_extender_usuario(target_id, dias, update.effective_user.id)
    log(f"➕ Admin añadió/extendió user={target_id} hasta {nueva}")

    await update.message.reply_text(
        f"✅ Usuario actualizado\n"
        f"🆔 `{target_id}`\n"
        f"📅 Vence: *{nueva.strftime('%d/%m/%Y %H:%M')}*\n"
        f"⏳ Duración: {dias} días",
        parse_mode="Markdown"
    )

    # Notificar al usuario
    try:
        await context.bot.send_message(
            chat_id=target_id,
            text=(
                f"🎉 *¡Acceso Premium activado!*\n\n"
                f"📅 Vence: *{nueva.strftime('%d/%m/%Y %H:%M')}*\n\n"
                f"Escribe /start para empezar."
            ),
            parse_mode="Markdown"
        )
    except Exception as e:
        log(f"⚠️ No se pudo notificar a {target_id}: {e}")

    # Publicar en grupo
    if GRUPO_ID:
        try:
            restante = (nueva - datetime.now()).days
            await context.bot.send_message(
                chat_id=GRUPO_ID,
                text=(
                    f"💎 *NUEVA SUSCRIPCIÓN PREMIUM*\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"🆔 Usuario: `{target_id}`\n"
                    f"📅 Pagado: *{datetime.now().strftime('%d/%m/%Y %H:%M')}*\n"
                    f"📅 Vence: *{nueva.strftime('%d/%m/%Y %H:%M')}*\n"
                    f"⏳ Tiempo restante: *{restante} días*"
                ),
                parse_mode="Markdown"
            )
        except Exception as e:
            log(f"⚠️ Grupo: {e}")


async def cmd_removeuser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Solo admin.")
        return
    if not context.args:
        await update.message.reply_text("Uso: `/removeuser <user_id>`", parse_mode="Markdown")
        return
    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ ID inválido.")
        return
    if target_id == ADMIN_ID:
        await update.message.reply_text("⛔ No puedes eliminarte a ti mismo.")
        return
    if quitar_usuario(target_id):
        log(f"➖ Admin quitó user={target_id}")
        await update.message.reply_text(f"✅ Usuario `{target_id}` eliminado.",
                                         parse_mode="Markdown")
    else:
        await update.message.reply_text(f"⚠️ Usuario `{target_id}` no existía.")


async def cmd_listusers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Solo admin.")
        return
    rows = listar_usuarios()
    if not rows:
        await update.message.reply_text("No hay usuarios.")
        return
    texto = f"👥 *Usuarios ({len(rows)}):*\n\n"
    for uid, un, nom, ph, added in rows:
        marca = "👑" if uid == ADMIN_ID else "👤"
        if ph:
            try:
                fecha = datetime.fromisoformat(ph)
                activo = "✅" if fecha > datetime.now() else "❌"
                exp = fecha.strftime('%d/%m/%y')
            except Exception:
                activo, exp = "?", "?"
        else:
            activo, exp = "❌", "?"
        texto += f"{marca} `{uid}` {activo} {exp}\n"
        if len(texto) > 3500:
            await update.message.reply_text(texto, parse_mode="Markdown")
            texto = ""
    if texto:
        await update.message.reply_text(texto, parse_mode="Markdown")


async def cmd_pendientes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Solo admin.")
        return
    rows = listar_pagos_pendientes()
    if not rows:
        await update.message.reply_text("✅ No hay pagos pendientes.")
        return
    texto = f"⏳ *Pagos pendientes ({len(rows)}):*\n\n"
    for pid, uid, un, monto, creado in rows:
        texto += (
            f"• *#{pid}* — @{un or '?'} (`{uid}`)\n"
            f"  💵 {monto} CUP · 📅 {creado[:16]}\n"
            f"  `/aprobar {pid}` · `/rechazar {pid}`\n\n"
        )
    await update.message.reply_text(texto, parse_mode="Markdown")


async def cmd_aprobar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Solo admin.")
        return
    if not context.args:
        await update.message.reply_text("Uso: `/aprobar <pago_id>`", parse_mode="Markdown")
        return
    try:
        pago_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ ID inválido.")
        return

    resultado = aprobar_pago(pago_id, update.effective_user.id)
    if not resultado:
        await update.message.reply_text("⚠️ Pago no encontrado o ya procesado.")
        return
    target_user_id, nueva_fecha = resultado
    await update.message.reply_text(
        f"✅ Pago #{pago_id} aprobado\n"
        f"👤 Usuario: `{target_user_id}`\n"
        f"📅 Vence: *{nueva_fecha.strftime('%d/%m/%Y %H:%M')}*",
        parse_mode="Markdown"
    )
    try:
        await context.bot.send_message(
            chat_id=target_user_id,
            text=(
                f"🎉 *¡PAGO APROBADO!*\n\n"
                f"💎 Ya eres Premium\n"
                f"📅 Vence: *{nueva_fecha.strftime('%d/%m/%Y %H:%M')}*\n\n"
                f"Escribe /start para empezar."
            ),
            parse_mode="Markdown"
        )
    except Exception as e:
        log(f"⚠️ Notificar: {e}")


async def cmd_rechazar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Solo admin.")
        return
    if not context.args:
        await update.message.reply_text("Uso: `/rechazar <pago_id> [nota]`", parse_mode="Markdown")
        return
    try:
        pago_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ ID inválido.")
        return
    nota = " ".join(context.args[1:]) if len(context.args) > 1 else "Rechazado por admin"
    pago = get_pago(pago_id)
    if not pago:
        await update.message.reply_text("⚠️ Pago no encontrado.")
        return
    target_user_id = pago[1]
    ok = rechazar_pago(pago_id, update.effective_user.id, nota)
    if not ok:
        await update.message.reply_text("⚠️ Pago ya procesado.")
        return
    await update.message.reply_text(f"✅ Pago #{pago_id} rechazado.")
    try:
        await context.bot.send_message(
            chat_id=target_user_id,
            text=(
                f"❌ *Pago rechazado*\n\n"
                f"🆔 #{pago_id}\n"
                f"📝 Motivo: {nota}\n\n"
                f"Usa /premium para reintentar."
            ),
            parse_mode="Markdown"
        )
    except Exception as e:
        log(f"⚠️ Notificar: {e}")


# ============================================================================
# HANDLERS: PREDICCIÓN (resto)
# ============================================================================
async def liga_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cid = q.data.split(":")[1]
    st(q.from_user.id)["liga"] = cid
    await q.edit_message_text(f"⏳ Buscando partidos de {COMPETICIONES[cid]}...")

    try:
        partidos, origen = await asyncio.to_thread(get_partidos_por_jornada, cid, 10)
    except Exception as e:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")]]
        await q.edit_message_text(f"❌ Error API: {e}",
                                   reply_markup=InlineKeyboardMarkup(kb)); return

    if not partidos:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")]]
        await q.edit_message_text(
            f"No hay partidos en {COMPETICIONES[cid]} ({origen}).",
            reply_markup=InlineKeyboardMarkup(kb)); return

    kb = []
    for m in partidos:
        h = m['homeTeam'].get('name') or m['homeTeam'].get('shortName', '?')
        a = m['awayTeam'].get('name') or m['awayTeam'].get('shortName', '?')
        fecha = m['utcDate'][:16].replace("T", " ")
        estado = m.get('status', '')
        sufijo = ""
        if estado in ('IN_PLAY', 'PAUSED'):
            sufijo = " 🔴 EN VIVO"
        elif estado == 'FINISHED':
            sufijo = " ✅ Finalizado"
        elif estado in ('SCHEDULED', 'TIMED'):
            sufijo = " ⏳"
        kb.append([InlineKeyboardButton(
            f"{h} vs {a}\n{fecha}{sufijo}",
            callback_data=f"match:{m['id']}"
        )])
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")])

    await q.edit_message_text(
        f"⚽ *Partidos ({origen})* — {COMPETICIONES[cid]}",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb)
    )


async def match_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    match_id = int(q.data.split(":")[1])
    cid = st(q.from_user.id).get("liga")

    await q.edit_message_text("⏳ Cargando datos del partido...")
    try:
        match = await asyncio.to_thread(_get_match, match_id)
        if not match:
            raise Exception("Partido no encontrado")
    except Exception as e:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")]]
        await q.edit_message_text(f"❌ Error: {e}",
                                   reply_markup=InlineKeyboardMarkup(kb)); return

    info = {
        "match_id": match_id,
        "home_id": match['homeTeam']['id'],
        "away_id": match['awayTeam']['id'],
        "home": match['homeTeam'].get('name') or match['homeTeam'].get('shortName', '?'),
        "away": match['awayTeam'].get('name') or match['awayTeam'].get('shortName', '?'),
        "fecha": match['utcDate'][:16].replace("T", " "),
        "liga": cid,
        "liga_nombre": COMPETICIONES.get(cid, "?"),
    }
    st(q.from_user.id)["info"] = info

    estado = match.get('status', '')
    nota = ""
    if estado == 'FINISHED':
        nota = "\n\n⚠️ *Este partido ya terminó.*"
    elif estado in ('IN_PLAY', 'PAUSED'):
        nota = "\n\n🔴 *Partido en juego ahora mismo.*"

    kb = [
        [InlineKeyboardButton("✅ Crear predicción", callback_data="crear")],
        [InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")],
    ]
    await q.edit_message_text(
        f"🏆 *{info['home']} vs {info['away']}*\n"
        f"📅 {info['fecha']}\n"
        f"🏆 {info['liga_nombre']}\n\n"
        f"¿Crear predicción?{nota}",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb)
    )


async def crear_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    info = st(q.from_user.id).get("info")
    if not info:
        kb = [[InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]
        await q.edit_message_text("❌ No hay partido seleccionado.",
                                   reply_markup=InlineKeyboardMarkup(kb)); return

    await q.edit_message_text(
        f"⏳ *Calculando predicción...*\n\n"
        f"1/3 Stats de {info['home']}\n"
        f"2/3 Stats de {info['away']}\n"
        f"3/3 20,000 simulaciones",
        parse_mode="Markdown"
    )

    try:
        prob = await asyncio.to_thread(_predecir, info)
    except Exception as e:
        log(f"❌ Error en _predecir: {e}")
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")]]
        await q.edit_message_text(
            f"❌ *No se pudo predecir*\n\n`{e}`\n\n"
            f"• Sin stats suficientes\n"
            f"• Rate limit (espera 1 min)\n"
            f"• Liga sin datos",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(kb)
        ); return

    maxp = max(prob['1'], prob['X'], prob['2'])
    pred = 'H' if maxp == prob['1'] else ('A' if maxp == prob['2'] else 'D')
    conf = "ALTA" if maxp > 50 else ("MEDIA" if maxp > 40 else "BAJA")

    pred_id = guardar_prediccion({
        "user_id": q.from_user.id,
        "username": q.from_user.username,
        "match_id": info['match_id'],
        "liga": info['liga'],
        "liga_nombre": info['liga_nombre'],
        "local": info['home'],
        "visitante": info['away'],
        "fecha": info['fecha'],
        "prob_local": prob['1'],
        "prob_empate": prob['X'],
        "prob_visitante": prob['2'],
        "prob_over25": prob['over_25'],
        "prob_ambos": prob['ambos_marcan'],
        "xg_local": prob['xg_local'],
        "xg_visitante": prob['xg_visitante'],
        "goles_total": prob['goles_total_medio'],
        "tarjetas_total": prob['tarjetas_total_medio'],
        "over45_tarjetas": prob['over_45_tarjetas'],
        "prediccion": pred,
        "confianza": conf,
    })

    try:
        png = await asyncio.to_thread(generar_png, info, prob, pred_id)
    except Exception as e:
        await q.edit_message_text(f"⚠️ Predicción #{pred_id} guardada, PNG falló: {e}")
        return

    texto = texto_resultado(info, prob, pred_id)
    kb_user = [
        [InlineKeyboardButton("✅ Acerté", callback_data=f"mark:{pred_id}:ok"),
         InlineKeyboardButton("❌ Fallé", callback_data=f"mark:{pred_id}:ko")],
        [InlineKeyboardButton("⚽ Otra liga", callback_data="menu:predecir"),
         InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]

    await context.bot.send_photo(
        chat_id=q.from_user.id,
        photo=png,
        caption=texto,
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb_user)
    )
    await q.delete_message()

    if GRUPO_ID:
        try:
            png.seek(0)
            kb_group = [
                [InlineKeyboardButton("✅ Acerté", callback_data=f"mark:{pred_id}:ok"),
                 InlineKeyboardButton("❌ Fallé", callback_data=f"mark:{pred_id}:ko")],
            ]
            await context.bot.send_photo(
                chat_id=GRUPO_ID,
                photo=png,
                caption=f"🆕 *Nueva predicción*\n👤 @{q.from_user.username or q.from_user.first_name}\n\n{texto}",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(kb_group)
            )
        except Exception as e:
            log(f"No se pudo enviar al grupo: {e}")


def _predecir(info):
    cid = info['liga']
    log(f"🎯 Prediciendo {info['home']} vs {info['away']} (liga {cid})")

    log(f"📊 Stats local: {info['home']} (id={info['home_id']})")
    sl = obtener_stats_equipo(info['home_id'], cid, 'home')
    if not sl:
        raise Exception(f"Sin stats de {info['home']}")

    log(f"📊 Stats visitante: {info['away']} (id={info['away_id']})")
    sv = obtener_stats_equipo(info['away_id'], cid, 'away')
    if not sv:
        raise Exception(f"Sin stats de {info['away']}")

    log(f"✅ Stats OK: {info['home']} {sl['partidos']}P "
        f"GF={sl['goles_favor']:.2f} GC={sl['goles_contra']:.2f} "
        f"🟨={sl.get('tarjetas_media', 0):.2f} | "
        f"{info['away']} {sv['partidos']}P "
        f"GF={sv['goles_favor']:.2f} GC={sv['goles_contra']:.2f} "
        f"🟨={sv.get('tarjetas_media', 0):.2f}")

    sim = SimuladorMontecarlo(20000)
    return sim.ejecutar(sl, sv)


async def mark_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split(":")
    if len(parts) != 3:
        return
    pred_id = int(parts[1])
    estado = "acierto" if parts[2] == "ok" else "fallo"

    pred = get_prediccion_by_id(pred_id)
    if not pred:
        await q.answer("Predicción no encontrada", show_alert=True); return

    # Solo el dueño o admin puede marcar
    if pred[1] != q.from_user.id and q.from_user.id != ADMIN_ID:
        await q.answer("⛔ Solo el dueño o admin", show_alert=True); return

    ok = marcar_resultado(pred_id, estado, q.from_user.id)
    if ok:
        emoji = "✅" if estado == "acierto" else "❌"
        await q.answer(f"{emoji} Predicción #{pred_id} → {estado}")
        try:
            if q.message.caption:
                nueva = q.message.caption + f"\n\n{emoji} *{estado.upper()}*"
                await q.edit_message_caption(caption=nueva, parse_mode="Markdown",
                                              reply_markup=None)
            else:
                await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
    else:
        await q.answer("Ya fue marcada", show_alert=True)


async def cmd_resultado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or len(context.args) < 2:
        await update.message.reply_text(
            "Uso: `/resultado <id> ✅|❌`", parse_mode="Markdown"); return
    try:
        pred_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("ID inválido"); return

    estado = "acierto" if "✅" in context.args[1] or context.args[1].lower() == "ok" else "fallo"
    pred = get_prediccion_by_id(pred_id)
    if not pred:
        await update.message.reply_text("No encontrada"); return
    if pred[1] != update.effective_user.id and update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("Solo dueño o admin."); return

    if marcar_resultado(pred_id, estado, update.effective_user.id):
        emoji = "✅" if estado == "acierto" else "❌"
        await update.message.reply_text(f"{emoji} #{pred_id} → {estado}")
    else:
        await update.message.reply_text("Ya fue marcada.")


async def mostrar_mispreds(q):
    rows = predicciones_user(q.from_user.id, 5)
    if not rows:
        kb = [[InlineKeyboardButton("⚽ Predecir", callback_data="menu:predecir")],
              [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]
        await q.edit_message_text("📋 *Sin predicciones aún.*",
                                   parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb)); return

    texto = "📋 *Tus últimas predicciones:*\n━━━━━━━━━━━━━━━━━━━━\n"
    kb = []
    for r in rows:
        pid, local, away, fecha, pred, conf, pl, pe, pv, estado, liga_nombre = r
        emoji = {"pendiente": "⏳", "acierto": "✅", "fallo": "❌"}.get(estado, "❓")
        if pred == 'H':
            pred_txt = f"🏠 {local} ({pl:.0f}%)"
        elif pred == 'A':
            pred_txt = f"✈️ {away} ({pv:.0f}%)"
        else:
            pred_txt = f"🤝 Empate ({pe:.0f}%)"
        texto += (f"\n{emoji} *#{pid}* — {local} vs {away}\n"
                  f"     {fecha} · {liga_nombre}\n"
                  f"     {pred_txt} · {conf}\n")
        if estado == "pendiente":
            kb.append([
                InlineKeyboardButton(f"✅ #{pid}", callback_data=f"mark:{pid}:ok"),
                InlineKeyboardButton(f"❌ #{pid}", callback_data=f"mark:{pid}:ko"),
            ])
    kb.append([InlineKeyboardButton("⚽ Nueva", callback_data="menu:predecir"),
               InlineKeyboardButton("🏠 Menú", callback_data="menu:main")])
    await q.edit_message_text(texto, parse_mode="Markdown",
                               reply_markup=InlineKeyboardMarkup(kb))


async def mostrar_resumen(q):
    a, f, p = resumen_user(q.from_user.id)
    total = a + f
    pct = (a / total * 100) if total else 0
    texto = (f"📈 *TU RESUMEN*\n━━━━━━━━━━━━━━━━━━━━\n"
             f"✅ Aciertos: *{a}*\n❌ Fallos: *{f}*\n⏳ Pendientes: *{p}*\n"
             f"━━━━━━━━━━━━━━━━━━━━\n"
             f"🎯 Efectividad: *{pct:.1f}%* ({total} verificadas)")
    kb = [[InlineKeyboardButton("📋 Mis predicciones", callback_data="menu:mispreds")],
          [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]
    await q.edit_message_text(texto, parse_mode="Markdown",
                               reply_markup=InlineKeyboardMarkup(kb))


async def cmd_mispreds(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = predicciones_user(update.effective_user.id, 5)
    if not rows:
        await update.message.reply_text("📋 Sin predicciones. Usa /start"); return
    texto = "📋 *Tus últimas predicciones:*\n━━━━━━━━━━━━━━━━━━━━\n"
    kb = []
    for r in rows:
        pid, local, away, fecha, pred, conf, pl, pe, pv, estado, liga_nombre = r
        emoji = {"pendiente": "⏳", "acierto": "✅", "fallo": "❌"}.get(estado, "❓")
        texto += f"\n{emoji} *#{pid}* — {local} vs {away}\n     {fecha} · {liga_nombre}\n"
        if estado == "pendiente":
            kb.append([
                InlineKeyboardButton(f"✅ #{pid}", callback_data=f"mark:{pid}:ok"),
                InlineKeyboardButton(f"❌ #{pid}", callback_data=f"mark:{pid}:ko"),
            ])
    kb.append([InlineKeyboardButton("🏠 Menú", callback_data="menu:main")])
    await update.message.reply_text(texto, parse_mode="Markdown",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def cmd_resumen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    a, f, p = resumen_user(update.effective_user.id)
    total = a + f
    pct = (a / total * 100) if total else 0
    await update.message.reply_text(
        f"📈 *Resumen*\n✅ Aciertos: {a}\n❌ Fallos: {f}\n⏳ Pendientes: {p}\n"
        f"🎯 Efectividad: {pct:.1f}%",
        parse_mode="Markdown")


async def cmd_ligas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = [[InlineKeyboardButton(n, callback_data=f"liga:{cid}")]
          for cid, n in COMPETICIONES.items()]
    kb.append([InlineKeyboardButton("🏠 Menú", callback_data="menu:main")])
    await update.message.reply_text("🏆 *Elige un torneo*", parse_mode="Markdown",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def cmd_ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ *COMANDOS*\n"
        "/start — Menú\n/ligas — Torneos\n/mispredicciones — Tus últimas\n"
        "/resumen — Historial\n/resultado <id> ✅|❌ — Marcar\n"
        "/premium — Suscripción\n/mipremium — Tu estado\n"
        "/whoami — Tu ID\n/ayuda — Esta ayuda",
        parse_mode="Markdown")


async def cmd_about(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🏆 *ANALIZADOR DE APUESTAS PRO*\n\n"
        "📊 Montecarlo 20,000 simulaciones\n"
        "🌐 Football-Data.org\n"
        "⚽ Goles + 🟨 Tarjetas\n"
        "💎 Sistema Premium\n\n"
        f"💵 {PRECIO_CUP} CUP / {DIAS_SUSCRIPCION} días",
        parse_mode="Markdown")


async def cmd_whoami(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    estado = estado_suscripcion(u.id)
    if estado == "admin":
        info = "👑 Admin"
    elif estado == "activo":
        info = f"💎 Premium · ⏳ {texto_tiempo_restante(u.id)}"
    elif estado == "expirado":
        info = "⚠️ Expirado"
    else:
        info = "❌ No autorizado"
    await update.message.reply_text(
        f"👤 *Tu información*\n\n"
        f"🆔 ID: `{u.id}`\n"
        f"📛 @{u.username or 'sin username'}\n"
        f"🔑 Estado: {info}",
        parse_mode="Markdown"
    )


# ============================================================================
# MAIN
# ============================================================================
def main():
    if not TELEGRAM_TOKEN:
        log("❌ Falta TELEGRAM_TOKEN"); return
    if not FD_KEY:
        log("❌ Falta FOOTBALL_DATA_KEY"); return
    if not ADMIN_ID:
        log("⚠️ ADMIN_ID no configurado. Nadie podrá usar el bot.")

    init_db()
    init_usuarios_autorizados()

    log(f"🔑 FD: ...{FD_KEY[-6:]}")
    log(f"👑 Admin: {ADMIN_ID}")
    log(f"💾 DB: {DB_PATH}")
    log(f"💵 Precio: {PRECIO_CUP} CUP / {DIAS_SUSCRIPCION}d")
    log(f"💳 Tarjeta: {TARJETA} · Verif: {NUM_VERIFICACION}")

    app = Application.builder().token(TELEGRAM_TOKEN).build()

    # 🔒 Middleware (group -1 corre ANTES)
    app.add_handler(MessageHandler(filters.ALL, auth_middleware), group=-1)
    app.add_handler(CallbackQueryHandler(auth_middleware), group=-1)

    # Comandos públicos
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("menu", cmd_start))
    app.add_handler(CommandHandler("ligas", cmd_ligas))
    app.add_handler(CommandHandler("mispredicciones", cmd_mispreds))
    app.add_handler(CommandHandler("resumen", cmd_resumen))
    app.add_handler(CommandHandler("resultado", cmd_resultado))
    app.add_handler(CommandHandler("premium", cmd_premium))
    app.add_handler(CommandHandler("mipremium", cmd_mipremium))
    app.add_handler(CommandHandler("whoami", cmd_whoami))
    app.add_handler(CommandHandler("ayuda", cmd_ayuda))
    app.add_handler(CommandHandler("about", cmd_about))

    # Comandos admin
    app.add_handler(CommandHandler("adduser", cmd_adduser))
    app.add_handler(CommandHandler("removeuser", cmd_removeuser))
    app.add_handler(CommandHandler("listusers", cmd_listusers))
    app.add_handler(CommandHandler("pendientes", cmd_pendientes))
    app.add_handler(CommandHandler("aprobar", cmd_aprobar))
    app.add_handler(CommandHandler("rechazar", cmd_rechazar))

    # Fotos (capturas de pago)
    app.add_handler(MessageHandler(filters.PHOTO, foto_handler))

    # Callbacks
    app.add_handler(CallbackQueryHandler(menu_cb, pattern="^menu:"))
    app.add_handler(CallbackQueryHandler(premium_cb, pattern="^premium:"))
    app.add_handler(CallbackQueryHandler(pago_cb, pattern="^pago:"))
    app.add_handler(CallbackQueryHandler(liga_cb, pattern="^liga:"))
    app.add_handler(CallbackQueryHandler(match_cb, pattern="^match:"))
    app.add_handler(CallbackQueryHandler(crear_cb, pattern="^crear$"))
    app.add_handler(CallbackQueryHandler(mark_cb, pattern="^mark:"))

    log("🤖 Bot corriendo...")
    app.run_polling()


if __name__ == "__main__":
    main()
