#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🏆 ANALIZADOR DE APUESTAS PRO — Postgres/Neon + Cuotas + Verificación automática
"""

import os
import asyncio
import time
import json
import threading
import html
from io import BytesIO
from datetime import datetime, date, timedelta
from contextlib import contextmanager

import numpy as np
import requests
import psycopg2
from psycopg2 import pool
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
DATABASE_URL = os.getenv("DATABASE_URL", "")

TARJETA = os.getenv("TARJETA", "0000 0000 0000 0000")
NUM_VERIFICACION = os.getenv("NUM_VERIFICACION", "00000000")
PRECIO_CUP = int(os.getenv("PRECIO_CUP", "200"))
DIAS_SUSCRIPCION = int(os.getenv("DIAS_SUSCRIPCION", "30"))

# Cuotas
MARGEN_CASA = 0.07          # 7% de margen
CUOTA_MIN = 1.01
CUOTA_MAX = 100.0

# Verificación automática
VERIFICAR_INTERVALO_MIN = 15   # cada 15 min
HORAS_MARGEN_VERIFICACION = 2  # esperar 2h tras la hora de inicio

BASE = "https://api.football-data.org/v4"
HEADERS = {"X-Auth-Token": FD_KEY}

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

COMANDOS_LIBRES = (
    "/start", "/premium", "/mipremium", "/pagar",
    "/ayuda", "/about", "/whoami", "/menu",
)
COMANDOS_ADMIN = (
    "/adduser", "/removeuser", "/listusers", "/pendientes",
    "/aprobar", "/rechazar", "/modotest", "/dbinfo", "/resetpagos",
    "/statsgeneral", "/verificar",
)
CALLBACKS_LIBRES = ("premium:",)

_last_call = 0.0
_pool = None


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


def escape_md(t):
    """Escapa caracteres de Markdown v1 (para usernames con _ * [ ] `)."""
    if not t:
        return t
    for c in ['_', '*', '[', ']', '`']:
        t = str(t).replace(c, '\\' + c)
    return t


# ============================================================================
# MERCADOS
# ============================================================================
MERCADOS = {
    '1X2': {
        'titulo': '⚽ Resultado final (1X2)',
        'corto': '1X2',
        'opciones': [
            ('LOCAL', '🏠 Local', lambda p: p['1']),
            ('EMPATE', '🤝 Empate', lambda p: p['X']),
            ('VISITANTE', '✈️ Visitante', lambda p: p['2']),
        ],
    },
    'DOBLE': {
        'titulo': '🔀 Doble oportunidad',
        'corto': 'Doble',
        'opciones': [
            ('1X', '1X (Local o Empate)', lambda p: p['1'] + p['X']),
            ('12', '12 (Local o Visitante)', lambda p: p['1'] + p['2']),
            ('X2', 'X2 (Empate o Visitante)', lambda p: p['X'] + p['2']),
        ],
    },
    'GOLES_15': {
        'titulo': '⚽ Goles: Over/Under 1.5',
        'corto': 'O/U 1.5',
        'linea': 1.5,
        'opciones': [
            ('OVER', '⬆️ Over 1.5', lambda p: p['over_15']),
            ('UNDER', '⬇️ Under 1.5', lambda p: 100 - p['over_15']),
        ],
    },
    'GOLES_25': {
        'titulo': '⚽ Goles: Over/Under 2.5',
        'corto': 'O/U 2.5',
        'linea': 2.5,
        'opciones': [
            ('OVER', '⬆️ Over 2.5', lambda p: p['over_25']),
            ('UNDER', '⬇️ Under 2.5', lambda p: 100 - p['over_25']),
        ],
    },
    'GOLES_35': {
        'titulo': '⚽ Goles: Over/Under 3.5',
        'corto': 'O/U 3.5',
        'linea': 3.5,
        'opciones': [
            ('OVER', '⬆️ Over 3.5', lambda p: p['over_35']),
            ('UNDER', '⬇️ Under 3.5', lambda p: 100 - p['over_35']),
        ],
    },
    'BTTS': {
        'titulo': '🥅 Ambos equipos marcan',
        'corto': 'BTTS',
        'opciones': [
            ('SI', '✅ Sí', lambda p: p['ambos_marcan']),
            ('NO', '❌ No', lambda p: 100 - p['ambos_marcan']),
        ],
    },
    'TARJETAS_45': {
        'titulo': '🟨 Tarjetas: Over/Under 4.5',
        'corto': 'Tarj. 4.5',
        'linea': 4.5,
        'opciones': [
            ('OVER', '⬆️ Over 4.5', lambda p: p['over_45_tarjetas']),
            ('UNDER', '⬇️ Under 4.5', lambda p: 100 - p['over_45_tarjetas']),
        ],
    },
}


def prob_a_cuota(prob_pct):
    """Convierte probabilidad % a cuota decimal con margen de casa."""
    if prob_pct is None or prob_pct <= 0:
        return CUOTA_MAX
    if prob_pct >= 99:
        prob_pct = 99
    cuota_justa = 100.0 / prob_pct
    cuota_con_margen = cuota_justa * (1 - MARGEN_CASA)
    return round(max(CUOTA_MIN, min(CUOTA_MAX, cuota_con_margen)), 2)


def prob_de_seleccion(mercado, seleccion, prob):
    """Devuelve la probabilidad % de una selección concreta."""
    cfg = MERCADOS.get(mercado)
    if not cfg:
        return 0.0
    for op_key, _, fn in cfg['opciones']:
        if op_key == seleccion:
            try:
                return float(fn(prob))
            except Exception:
                return 0.0
    return 0.0


def verificar_seleccion(mercado, seleccion, score_home, score_away,
                        tarjetas_home, tarjetas_away):
    """Devuelve True si la selección acertó según el resultado real."""
    total = score_home + score_away

    if mercado == '1X2':
        if seleccion == 'LOCAL': return score_home > score_away
        if seleccion == 'EMPATE': return score_home == score_away
        if seleccion == 'VISITANTE': return score_home < score_away

    if mercado == 'DOBLE':
        if seleccion == '1X': return score_home >= score_away
        if seleccion == '12': return score_home != score_away
        if seleccion == 'X2': return score_home <= score_away

    if mercado == 'GOLES_15':
        return (total > 1.5) if seleccion == 'OVER' else (total < 1.5)
    if mercado == 'GOLES_25':
        return (total > 2.5) if seleccion == 'OVER' else (total < 2.5)
    if mercado == 'GOLES_35':
        return (total > 3.5) if seleccion == 'OVER' else (total < 3.5)

    if mercado == 'BTTS':
        ambos = score_home > 0 and score_away > 0
        return ambos if seleccion == 'SI' else (not ambos)

    if mercado == 'TARJETAS_45':
        total_t = tarjetas_home + tarjetas_away
        return (total_t > 4.5) if seleccion == 'OVER' else (total_t < 4.5)

    return None


# ============================================================================
# POOL
# ============================================================================
def init_pool():
    global _pool
    if not DATABASE_URL:
        raise Exception("❌ Falta DATABASE_URL")
    _pool = pool.SimpleConnectionPool(1, 10, dsn=DATABASE_URL)
    log("🔌 Pool Postgres listo")


@contextmanager
def get_conn():
    conn = _pool.getconn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _pool.putconn(conn)


# ============================================================================
# INIT DB + MIGRACIÓN
# ============================================================================
def init_db():
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
        CREATE TABLE IF NOT EXISTS cache (
            key TEXT PRIMARY KEY,
            data TEXT,
            ts DOUBLE PRECISION
        );
        CREATE TABLE IF NOT EXISTS usuarios_autorizados (
            user_id BIGINT PRIMARY KEY,
            username TEXT,
            nombre TEXT,
            premium_hasta TEXT,
            added_by BIGINT,
            added_at TEXT
        );
        CREATE TABLE IF NOT EXISTS pagos (
            id SERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL,
            username TEXT,
            foto_file_id TEXT,
            monto REAL,
            estado TEXT DEFAULT 'pendiente',
            creado_en TEXT,
            aprobado_por BIGINT,
            aprobado_en TEXT,
            nota TEXT
        );
        CREATE TABLE IF NOT EXISTS admin_config (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS predicciones (
            id SERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL,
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
            prob_over15 REAL,
            prob_over25 REAL,
            prob_over35 REAL,
            prob_ambos REAL,
            xg_local REAL,
            xg_visitante REAL,
            goles_total REAL,
            tarjetas_total REAL,
            over45_tarjetas REAL,
            mercado TEXT,
            seleccion TEXT,
            cuota REAL,
            prob_seleccion REAL,
            estado TEXT DEFAULT 'pendiente',
            resultado_real TEXT,
            verificado_en TEXT,
            notificado INTEGER DEFAULT 0,
            creada_en TEXT,
            marcada_por BIGINT,
            marcada_en TEXT
        );
        """)
    # Migración de columnas nuevas (si ya existía)
    migraciones = [
        ("ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS prob_over15 REAL", None),
        ("ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS prob_over25 REAL", None),
        ("ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS prob_over35 REAL", None),
        ("ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS mercado TEXT", None),
        ("ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS seleccion TEXT", None),
        ("ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS cuota REAL", None),
        ("ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS prob_seleccion REAL", None),
        ("ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS resultado_real TEXT", None),
        ("ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS verificado_en TEXT", None),
        ("ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS notificado INTEGER DEFAULT 0", None),
    ]
    for sql, _ in migraciones:
        try:
            with get_conn() as conn:
                conn.cursor().execute(sql)
        except Exception as e:
            log(f"⚠️ Migración: {e}")
    log("✅ Tablas verificadas")


def init_usuarios_autorizados():
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM usuarios_autorizados")
        count = cur.fetchone()[0]

        if count == 0 and ALLOWED_USERS_ENV:
            log("🔧 Sembrando usuarios desde ALLOWED_USERS")
            ahora = datetime.now()
            exp = (ahora + timedelta(days=3650)).isoformat()
            for uid_str in ALLOWED_USERS_ENV.split(","):
                uid_str = uid_str.strip()
                if not uid_str:
                    continue
                try:
                    uid = int(uid_str)
                    cur.execute("""
                        INSERT INTO usuarios_autorizados
                        (user_id, premium_hasta, added_by, added_at)
                        VALUES (%s, %s, 0, %s)
                        ON CONFLICT (user_id) DO NOTHING
                    """, (uid, exp, ahora.isoformat()))
                except ValueError:
                    pass

        if ADMIN_ID:
            ahora = datetime.now()
            exp = (ahora + timedelta(days=3650)).isoformat()
            cur.execute("""
                INSERT INTO usuarios_autorizados
                (user_id, premium_hasta, added_by, added_at)
                VALUES (%s, %s, 0, %s)
                ON CONFLICT (user_id) DO NOTHING
            """, (ADMIN_ID, exp, ahora.isoformat()))

        cur.execute("SELECT COUNT(*) FROM usuarios_autorizados")
        log(f"👥 Usuarios: {cur.fetchone()[0]}")


# ============================================================================
# ADMIN CONFIG
# ============================================================================
def get_admin_config(key, default=None):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT value FROM admin_config WHERE key = %s", (key,))
        row = cur.fetchone()
    return row[0] if row else default


def set_admin_config(key, value):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO admin_config (key, value) VALUES (%s, %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """, (key, value))


def modo_test_activo():
    return get_admin_config("modo_test", "off") == "on"


def toggle_modo_test():
    actual = get_admin_config("modo_test", "off")
    nuevo = "off" if actual == "on" else "on"
    set_admin_config("modo_test", nuevo)
    return nuevo


# ============================================================================
# AUTH CACHE
# ============================================================================
_AUTH_CACHE = {}
_AUTH_CACHE_TTL = 30
_AUTH_LOCK = threading.Lock()


def _invalidar_auth(user_id=None):
    with _AUTH_LOCK:
        if user_id is None:
            _AUTH_CACHE.clear()
        else:
            _AUTH_CACHE.pop(user_id, None)


# ============================================================================
# SUSCRIPCIÓN
# ============================================================================
def estado_suscripcion(user_id):
    if ADMIN_ID and user_id == ADMIN_ID and not modo_test_activo():
        return "admin"

    now = time.time()
    with _AUTH_LOCK:
        cached = _AUTH_CACHE.get(user_id)
        if cached and now < cached[1]:
            return cached[0]

    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT premium_hasta FROM usuarios_autorizados WHERE user_id = %s",
                    (user_id,))
        row = cur.fetchone()

    if not row:
        estado = "no_autorizado"
    else:
        ph = row[0]
        if not ph:
            estado = "expirado"
        else:
            try:
                estado = "activo" if datetime.fromisoformat(ph) > datetime.now() else "expirado"
            except Exception:
                estado = "expirado"

    with _AUTH_LOCK:
        _AUTH_CACHE[user_id] = (estado, now + _AUTH_CACHE_TTL)
    return estado


def obtener_premium_hasta(user_id):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT premium_hasta FROM usuarios_autorizados WHERE user_id = %s",
                    (user_id,))
        row = cur.fetchone()
    if not row or not row[0]:
        return None
    try:
        return datetime.fromisoformat(row[0])
    except Exception:
        return None


def texto_tiempo_restante(user_id):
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
    ahora = datetime.now()
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT premium_hasta FROM usuarios_autorizados WHERE user_id = %s",
                    (user_id,))
        existe = cur.fetchone()
        base = ahora
        if existe and existe[0]:
            try:
                base = max(ahora, datetime.fromisoformat(existe[0]))
            except Exception:
                base = ahora
        nueva = base + timedelta(days=dias)
        if existe:
            cur.execute("""
                UPDATE usuarios_autorizados
                SET premium_hasta = %s, username = COALESCE(%s, username)
                WHERE user_id = %s
            """, (nueva.isoformat(), username, user_id))
        else:
            cur.execute("""
                INSERT INTO usuarios_autorizados
                (user_id, username, nombre, premium_hasta, added_by, added_at)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (user_id, username, nombre, nueva.isoformat(),
                  added_by, ahora.isoformat()))
    _invalidar_auth(user_id)
    return nueva


def quitar_usuario(user_id):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM usuarios_autorizados WHERE user_id = %s", (user_id,))
        filas = cur.rowcount
    _invalidar_auth(user_id)
    return filas > 0


def listar_usuarios():
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT user_id, username, nombre, premium_hasta, added_at
            FROM usuarios_autorizados ORDER BY added_at DESC
        """)
        return cur.fetchall()


# ============================================================================
# PAGOS
# ============================================================================
def registrar_pago(user_id, username, foto_file_id, monto):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO pagos (user_id, username, foto_file_id, monto, estado, creado_en)
            VALUES (%s, %s, %s, %s, 'pendiente', %s) RETURNING id
        """, (user_id, username, foto_file_id, monto, datetime.now().isoformat()))
        return cur.fetchone()[0]


def get_pago(pago_id):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, user_id, username, foto_file_id, monto, estado, creado_en FROM pagos WHERE id = %s",
                    (pago_id,))
        return cur.fetchone()


def aprobar_pago(pago_id, admin_id):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM pagos WHERE id = %s AND estado = 'pendiente'",
                    (pago_id,))
        pago = cur.fetchone()
        if not pago:
            return None
        user_id = pago[0]
        cur.execute("""
            UPDATE pagos SET estado = 'aprobado', aprobado_por = %s, aprobado_en = %s
            WHERE id = %s
        """, (admin_id, datetime.now().isoformat(), pago_id))
    nueva = agregar_o_extender_usuario(user_id, DIAS_SUSCRIPCION, admin_id)
    return user_id, nueva


def rechazar_pago(pago_id, admin_id, nota=""):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            UPDATE pagos SET estado = 'rechazado', aprobado_por = %s, aprobado_en = %s, nota = %s
            WHERE id = %s AND estado = 'pendiente'
        """, (admin_id, datetime.now().isoformat(), nota, pago_id))
        return cur.rowcount > 0


def listar_pagos_pendientes():
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, user_id, username, monto, creado_en
            FROM pagos WHERE estado = 'pendiente' ORDER BY creado_en ASC
        """)
        return cur.fetchall()


# ============================================================================
# CACHE / PREDICCIONES
# ============================================================================
def cache_get(key, ttl):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT data, ts FROM cache WHERE key = %s", (key,))
        row = cur.fetchone()
    if not row:
        return None
    data, ts = row
    if time.time() - ts > ttl:
        return None
    return json.loads(data)


def cache_set(key, data):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO cache (key, data, ts) VALUES (%s, %s, %s)
            ON CONFLICT (key) DO UPDATE SET data = EXCLUDED.data, ts = EXCLUDED.ts
        """, (key, json.dumps(data), time.time()))


def guardar_prediccion(p):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO predicciones (
                user_id, username, match_id, liga, liga_nombre, local, visitante, fecha,
                prob_local, prob_empate, prob_visitante, prob_over15, prob_over25, prob_over35,
                prob_ambos, xg_local, xg_visitante, goles_total, tarjetas_total, over45_tarjetas,
                mercado, seleccion, cuota, prob_seleccion,
                creada_en, estado
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                      %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pendiente')
            RETURNING id
        """, (
            p['user_id'], p.get('username'), p['match_id'], p['liga'], p['liga_nombre'],
            p['local'], p['visitante'], p['fecha'],
            p['prob_local'], p['prob_empate'], p['prob_visitante'],
            p.get('prob_over15'), p.get('prob_over25'), p.get('prob_over35'),
            p['prob_ambos'], p['xg_local'], p['xg_visitante'], p['goles_total'],
            p['tarjetas_total'], p['over45_tarjetas'],
            p['mercado'], p['seleccion'], p['cuota'], p['prob_seleccion'],
            datetime.now().isoformat()
        ))
        return cur.fetchone()[0]


def predicciones_user(user_id, limite=5):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, local, visitante, fecha, mercado, seleccion, cuota,
                   prob_seleccion, estado, liga_nombre
            FROM predicciones WHERE user_id = %s
            ORDER BY id DESC LIMIT %s
        """, (user_id, limite))
        return cur.fetchall()


def resumen_user(user_id):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT estado, COUNT(*) FROM predicciones
            WHERE user_id = %s AND estado IN ('acierto', 'fallo')
            GROUP BY estado
        """, (user_id,))
        rows = dict(cur.fetchall())
        cur.execute("SELECT COUNT(*) FROM predicciones WHERE user_id = %s AND estado = 'pendiente'",
                    (user_id,))
        pend = cur.fetchone()[0]
    return rows.get('acierto', 0), rows.get('fallo', 0), pend


def get_prediccion_by_id(pred_id):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, user_id, local, visitante, mercado, seleccion, estado FROM predicciones WHERE id = %s",
                    (pred_id,))
        return cur.fetchone()


# ============================================================================
# VERIFICACIÓN AUTOMÁTICA
# ============================================================================
def verificar_prediccion(pred_id, match_id, mercado, seleccion):
    """Consulta la API y devuelve (resultado_ok, score_home, score_away, tarjetas_h, tarjetas_a) o None."""
    try:
        match = _get_match(match_id)
        if not match:
            return None
        status = match.get('status', '')
        if status != 'FINISHED':
            return None

        score = match.get('score', {}).get('fullTime', {}) or {}
        gh = score.get('home')
        ga = score.get('away')
        if gh is None or ga is None:
            return None

        bookings = match.get('bookings', []) or []
        hid = match['homeTeam']['id']
        aid = match['awayTeam']['id']
        th = sum(1 for b in bookings
                 if b.get('team', {}).get('id') == hid
                 and b.get('card') in ('YELLOW_CARD', 'RED_CARD', 'YELLOW_RED_CARD'))
        ta = sum(1 for b in bookings
                 if b.get('team', {}).get('id') == aid
                 and b.get('card') in ('YELLOW_CARD', 'RED_CARD', 'YELLOW_RED_CARD'))

        ok = verificar_seleccion(mercado, seleccion, gh, ga, th, ta)
        return (ok, gh, ga, th, ta)
    except Exception as e:
        log(f"⚠️ verificar_prediccion {pred_id}: {e}")
        return None


async def job_verificar_predicciones(context: ContextTypes.DEFAULT_TYPE):
    """Job periódico: verifica predicciones de partidos terminados."""
    log("🔍 Job verificación iniciado")

    limite_tiempo = datetime.now() - timedelta(hours=HORAS_MARGEN_VERIFICACION)

    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT id, user_id, match_id, mercado, seleccion, cuota,
                       local, visitante, fecha
                FROM predicciones
                WHERE estado = 'pendiente'
                  AND notificado = 0
                  AND mercado IS NOT NULL
                ORDER BY id ASC
                LIMIT 100
            """)
            rows = cur.fetchall()
    except Exception as e:
        log(f"❌ Error leyendo pendientes: {e}")
        return

    procesadas = 0
    for pred_id, user_id, match_id, mercado, seleccion, cuota, local, visitante, fecha in rows:
        # Filtrar por fecha: solo si ya pasó el margen
        try:
            fecha_dt = datetime.fromisoformat(fecha.replace(" ", "T"))
            if fecha_dt > limite_tiempo:
                continue
        except Exception:
            # Si no se puede parsear, intentamos de todas formas
            pass

        res = await asyncio.to_thread(verificar_prediccion, pred_id, match_id, mercado, seleccion)
        if res is None:
            continue

        ok, gh, ga, th, ta = res

        nuevo_estado = 'acierto' if ok else 'fallo'
        try:
            with get_conn() as conn:
                cur = conn.cursor()
                cur.execute("""
                    UPDATE predicciones
                    SET estado = %s, resultado_real = %s, verificado_en = %s, notificado = 1
                    WHERE id = %s
                """, (nuevo_estado, f"{gh}-{ga}", datetime.now().isoformat(), pred_id))
        except Exception as e:
            log(f"❌ Error actualizando pred {pred_id}: {e}")
            continue

        # Notificar al usuario
        emoji = "🎉" if ok else "😔"
        estado_txt = "ACERTASTE" if ok else "FALLASTE"
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=(
                    f"{emoji} *{estado_txt}*\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"🏆 *{escape_md(local)} vs {escape_md(visitante)}*\n"
                    f"📊 Resultado: *{gh}-{ga}*\n"
                    f"🎯 Tu apuesta: *{mercado} → {seleccion}*\n"
                    f"💰 Cuota: *{cuota}*"
                ),
                parse_mode="Markdown")
        except Exception as e:
            log(f"⚠️ No se pudo notificar a {user_id}: {e}")

        procesadas += 1
        await asyncio.sleep(0.5)

    if procesadas:
        log(f"✅ Job verificación: {procesadas} predicciones procesadas")
    else:
        log("✅ Job verificación: nada que procesar")


# ============================================================================
# API
# ============================================================================
def _get(endpoint, params=None, ttl=3600):
    key = endpoint + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    cached = cache_get(key, ttl)
    if cached is not None:
        log(f"💾 HIT {key[:60]}")
        return cached
    log(f"🌐 MISS {key[:60]}")

    global _last_call
    delta = time.time() - _last_call
    if delta < 6:
        time.sleep(6 - delta)

    try:
        r = requests.get(f"{BASE}/{endpoint}", headers=HEADERS, params=params, timeout=20)
    except requests.RequestException as e:
        raise Exception(f"Error red: {e}")
    _last_call = time.time()

    if r.status_code == 429:
        raise Exception("Rate limit (10 req/min).")
    if r.status_code == 403:
        raise Exception("API key inválida.")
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
        log(f"⚠️ {e}")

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
        return jornada[:limite], f"jornada {proxima}"
    futuros.sort(key=lambda x: x['utcDate'])
    return futuros[:limite], "próximos"


def _get_match(match_id):
    try:
        data = _get(f"matches/{match_id}", ttl=TTL_FIXTURES)
        if isinstance(data, dict) and 'homeTeam' in data:
            return data
        if isinstance(data, dict) and data.get('matches'):
            return data['matches'][0]
        return None
    except Exception as e:
        log(f"⚠️ _get_match: {e}")
        return None


def obtener_matches_equipo(team_id, cid, limite=20):
    key = f"teams/{team_id}/matches?competitions={cid}&status=FINISHED&limit={limite}"
    cached = cache_get(key, TTL_TEAM_MATCHES)
    if cached is not None:
        return cached.get('matches', []) if isinstance(cached, dict) else cached

    global _last_call
    delta = time.time() - _last_call
    if delta < 6:
        time.sleep(6 - delta)

    try:
        r = requests.get(
            f"{BASE}/teams/{team_id}/matches",
            headers=HEADERS,
            params={"competitions": cid, "status": "FINISHED", "limit": limite},
            timeout=20)
    except requests.RequestException as e:
        raise Exception(f"Error red stats: {e}")
    _last_call = time.time()

    if r.status_code == 429:
        raise Exception("Rate limit stats.")
    if r.status_code != 200:
        raise Exception(f"API stats {r.status_code}")

    data = r.json()
    cache_set(key, data)
    return data.get('matches', [])


def obtener_standings(cid):
    key = f"competitions/{cid}/standings"
    cached = cache_get(key, TTL_STANDINGS)
    if cached is not None:
        return cached
    return _get(f"competitions/{cid}/standings", ttl=TTL_STANDINGS)


# ============================================================================
# STATS + SIMULADOR
# ============================================================================
def stats_desde_matches(matches, team_id, condicion):
    gf = gc = partidos = w = d = l = 0
    tarjetas = 0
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

        score = m.get('score', {}).get('fullTime', {}) or {}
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
        am = sum(1 for b in bookings
                 if b.get('team', {}).get('id') == team_id
                 and b.get('card') in ('YELLOW_CARD', 'RED_CARD', 'YELLOW_RED_CARD'))
        tarjetas += am
        if am > 0:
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
        'tarjetas_media': tarjetas / partidos,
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
        log(f"⚠️ matches team={team_id}: {e}")
        matches = []

    stats = stats_desde_matches(matches, team_id, condicion)
    if (not stats or stats['partidos'] < 3) and matches:
        stats_all = stats_desde_matches(matches, team_id, 'all')
        if stats_all:
            stats = stats_all
    if not stats or stats['partidos'] < 3:
        try:
            standings = obtener_standings(cid)
            stats_st = stats_desde_standings(standings, team_id)
            if stats_st:
                stats = stats_st
        except Exception as e:
            log(f"⚠️ standings: {e}")
    return stats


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
            'over_45_tarjetas': float(np.mean(tarjetas_total > 4.5)) * 100,
        }


# ============================================================================
# PNG
# ============================================================================
def _trunc(s, n=14):
    return s if len(s) <= n else s[:n-1] + "…"


def generar_png(info, prob, pred_id, mercado=None, seleccion=None, cuota=None,
                prob_sel=None):
    fig = Figure(figsize=(10, 15), facecolor='#0f1923')
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 10); ax.set_ylim(0, 15); ax.axis('off')

    # HEADER
    ax.add_patch(Rectangle((0, 14), 10, 1, facecolor='#1a2332'))
    ax.text(5, 14.65, 'PREDICCIÓN PREMIUM', color='#f1c40f', fontsize=22,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 14.15, info['liga_nombre'], color='#7f8c8d', fontsize=12,
            ha='center', va='center')

    # EQUIPOS
    ax.text(2.5, 13.0, _trunc(info['home'], 15), color='#3498db', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 13.0, 'VS', color='#e74c3c', fontsize=15,
            ha='center', va='center', fontweight='bold')
    ax.text(7.5, 13.0, _trunc(info['away'], 15), color='#e74c3c', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 12.3, info['fecha'], color='#7f8c8d', fontsize=10,
            ha='center', va='center')

    # TU APUESTA (si hay selección)
    if mercado and seleccion and cuota:
        cfg = MERCADOS.get(mercado, {})
        op_label = seleccion
        for op_key, op_txt, _ in cfg.get('opciones', []):
            if op_key == seleccion:
                op_label = op_txt
                break
        ax.add_patch(FancyBboxPatch((0.5, 10.8), 9, 1.2,
                                     boxstyle="round,pad=0.05",
                                     facecolor='#2c3e50',
                                     edgecolor='#f1c40f', linewidth=2.5))
        ax.text(5, 11.65, '🎯 TU APUESTA', color='#f1c40f', fontsize=12,
                ha='center', va='center', fontweight='bold')
        ax.text(5, 11.25, f'{op_label}', color='white', fontsize=14,
                ha='center', va='center', fontweight='bold')
        ax.text(5, 10.95, f'Cuota {cuota}  ·  {prob_sel:.0f}% prob.',
                color='#bdc3c7', fontsize=11, ha='center', va='center')

    # 1X2
    y0 = 9.8 if (mercado and seleccion) else 11.4
    ax.text(5, y0, 'PROBABILIDADES 1X2', color='white', fontsize=13,
            ha='center', va='center', fontweight='bold')
    y = y0 - 0.8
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

    # GOLES
    y -= 0.2
    ax.text(5, y, 'GOLES ESPERADOS', color='white', fontsize=13,
            ha='center', va='center', fontweight='bold')
    y -= 0.7
    for label, val in [
        ('xG Local', prob['xg_local']),
        ('xG Visitante', prob['xg_visitante']),
        ('Total', prob['goles_total_medio']),
    ]:
        ax.text(1.5, y, label, color='#bdc3c7', fontsize=10, ha='left', va='center')
        ax.text(8.5, y, f'{val:.2f}', color='#ecf0f1', fontsize=11,
                ha='right', va='center', fontweight='bold')
        y -= 0.4

    # MERCADOS
    y -= 0.2
    ax.text(5, y, 'MERCADOS', color='white', fontsize=13,
            ha='center', va='center', fontweight='bold')
    y -= 0.65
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
        y -= 0.38

    # TARJETAS
    y -= 0.2
    ax.text(5, y, '🟨 TARJETAS', color='#f1c40f', fontsize=12,
            ha='center', va='center', fontweight='bold')
    y -= 0.55
    ax.text(1.3, y, 'Media Local', color='#bdc3c7', fontsize=10, ha='left', va='center')
    ax.text(8.5, y, f"{prob['tarjetas_local_medio']:.1f}", color='#ecf0f1',
            fontsize=10, ha='right', va='center', fontweight='bold')
    y -= 0.35
    ax.text(1.3, y, 'Media Visitante', color='#bdc3c7', fontsize=10, ha='left', va='center')
    ax.text(8.5, y, f"{prob['tarjetas_visitante_medio']:.1f}", color='#ecf0f1',
            fontsize=10, ha='right', va='center', fontweight='bold')
    y -= 0.35
    ax.text(1.3, y, 'Total esperado', color='#f1c40f', fontsize=10, ha='left', va='center')
    ax.text(8.5, y, f"{prob['tarjetas_total_medio']:.1f}", color='#f1c40f',
            fontsize=11, ha='right', va='center', fontweight='bold')

    # FOOTER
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
# STATE
# ============================================================================
STATE = {}


def st(uid):
    if uid not in STATE:
        STATE[uid] = {}
    return STATE[uid]


# ============================================================================
# MIDDLEWARE
# ============================================================================
async def auth_middleware(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        raise ApplicationHandlerStop

    en_test = modo_test_activo()

    if ADMIN_ID and user.id == ADMIN_ID and not en_test:
        return

    if ADMIN_ID and user.id == ADMIN_ID and en_test:
        if update.message and update.message.text and update.message.text.startswith("/"):
            cmd = update.message.text.split()[0].lower().split("@")[0]
            if cmd in COMANDOS_ADMIN:
                return
        if update.message and update.message.photo:
            return

    if update.message and update.message.photo:
        return

    if update.message and update.message.text and update.message.text.startswith("/"):
        cmd = update.message.text.split()[0].lower().split("@")[0]
        if cmd in COMANDOS_LIBRES:
            return

    if update.callback_query and update.callback_query.data:
        for pref in CALLBACKS_LIBRES:
            if update.callback_query.data.startswith(pref):
                return

    try:
        estado = estado_suscripcion(user.id)
    except Exception as e:
        log(f"⚠️ {e}")
        estado = "no_autorizado"

    if estado == "activo":
        return

    es_grupo = update.effective_chat and update.effective_chat.type in ("group", "supergroup")

    if update.callback_query:
        try:
            await update.callback_query.answer("💎 Necesitas premium. /premium",
                                                show_alert=True)
        except Exception:
            pass
        raise ApplicationHandlerStop

    if es_grupo:
        raise ApplicationHandlerStop

    await _enviar_pantalla_premium(update.message, user, estado)
    raise ApplicationHandlerStop


async def _enviar_pantalla_premium(message, user, estado):
    if estado == "expirado":
        encabezado = "⚠️ *Tu suscripción expiró*"
    else:
        encabezado = "💎 *Contenido Premium*"

    texto = (
        f"{encabezado}\n━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🏆 *ANALIZADOR DE APUESTAS PRO*\n\n"
        f"🎲 20,000 simulaciones Montecarlo\n"
        f"📊 Cuotas tipo casa de apuestas\n"
        f"⚽ Goles · 🟨 Tarjetas · 🥅 BTTS\n"
        f"✅ Verificación automática de resultados\n"
        f"🖼️ Análisis profesional por partido\n\n"
        f"💎 *Suscripción:* {PRECIO_CUP} CUP / {DIAS_SUSCRIPCION} días\n\n"
        f"👉 Pulsa para ver datos de pago."
    )
    kb = [[InlineKeyboardButton("💎 Hacerme Premium", callback_data="premium:info")]]
    if estado == "expirado":
        kb.insert(0, [InlineKeyboardButton("🔄 Renovar", callback_data="premium:info")])
    try:
        await message.reply_text(texto, parse_mode="Markdown",
                                  reply_markup=InlineKeyboardMarkup(kb))
    except Exception as e:
        log(f"⚠️ {e}")


# ============================================================================
# HANDLERS: START/MENÚ
# ============================================================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    estado = estado_suscripcion(user.id)

    if estado not in ("admin", "activo"):
        await _enviar_pantalla_premium(update.message, user, estado)
        return

    badge = "👑 *ADMIN*" if estado == "admin" else f"💎 *Premium* · ⏳ {texto_tiempo_restante(user.id)}"
    modo = ""
    if ADMIN_ID and user.id == ADMIN_ID and modo_test_activo():
        modo = "\n🧪 *MODO TEST*"

    texto = (
        f"🏆 *ANALIZADOR DE APUESTAS PRO*\n"
        f"{badge}{modo}\n━━━━━━━━━━━━━━━━━━━━\n"
        f"Elige una opción:"
    )
    kb = [
        [InlineKeyboardButton("⚽ Apostar partido", callback_data="menu:predecir")],
        [InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds"),
         InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen")],
        [InlineKeyboardButton("💎 Suscripción", callback_data="premium:mipremium"),
         InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
    ]
    await update.message.reply_text(texto, parse_mode="Markdown",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def menu_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":", 1)[1]

    if accion == "main":
        user = q.from_user
        estado = estado_suscripcion(user.id)
        if estado not in ("admin", "activo"):
            await _enviar_pantalla_premium(q.message, user, estado)
            return
        badge = "👑 *ADMIN*" if estado == "admin" else f"💎 *Premium* · ⏳ {texto_tiempo_restante(user.id)}"
        modo = ""
        if ADMIN_ID and user.id == ADMIN_ID and modo_test_activo():
            modo = "\n🧪 *MODO TEST*"
        texto = f"🏆 *ANALIZADOR DE APUESTAS PRO*\n{badge}{modo}\n━━━━━━━━━━━━━━━━━━━━"
        kb = [
            [InlineKeyboardButton("⚽ Apostar partido", callback_data="menu:predecir")],
            [InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds"),
             InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen")],
            [InlineKeyboardButton("💎 Suscripción", callback_data="premium:mipremium"),
             InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
        ]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "predecir":
        kb = [[InlineKeyboardButton(n, callback_data=f"liga:{cid}")]
              for cid, n in COMPETICIONES.items()]
        kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")])
        await q.edit_message_text("🏆 *Elige torneo*", parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "ayuda":
        texto = (
            "ℹ️ *AYUDA*\n━━━━━━━━━━━━━━━━━━━━\n\n"
            "🔮 *Flujo:*\n"
            "  1. Elige torneo → partido\n"
            "  2. Selecciona un mercado (1X2, Goles, BTTS…)\n"
            "  3. Pulsa la opción → apuesta guardada\n"
            "  4. Al terminar el partido, el bot te avisa\n\n"
            "📋 *Comandos:*\n"
            "  /start — Menú\n"
            "  /mispredicciones — Tus apuestas\n"
            "  /resumen — Historial\n"
            "  /premium — Suscripción\n"
            "  /mipremium — Tu estado\n\n"
            "👑 *Admin:*\n"
            "  /statsgeneral — Estadísticas globales\n"
            "  /verificar — Forzar verificación\n"
            "  /modotest — Modo prueba\n"
            "  /dbinfo — Estado DB\n"
            "  /adduser /removeuser /listusers\n"
            "  /pendientes /aprobar /rechazar"
        )
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")]]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "resumen":
        await mostrar_resumen(q); return
    if accion == "mispreds":
        await mostrar_mispreds(q); return


# ============================================================================
# PREMIUM
# ============================================================================
async def premium_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":", 1)[1]

    if accion == "info":
        texto = (
            f"💎 *SUSCRIPCIÓN PREMIUM*\n━━━━━━━━━━━━━━━━━━━━\n\n"
            f"💵 *Precio:* {PRECIO_CUP} CUP\n"
            f"📅 *Duración:* {DIAS_SUSCRIPCION} días\n\n"
            f"📲 *Datos de pago:*\n"
            f"  💳 Tarjeta: `{TARJETA}`\n"
            f"  🔢 Confirmación: `{NUM_VERIFICACION}`\n"
            f"  💰 Importe: *{PRECIO_CUP} CUP*\n\n"
            f"Envía la captura del comprobante al bot."
        )
        kb = [
            [InlineKeyboardButton("📸 Enviar captura", callback_data="premium:enviar")],
            [InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")],
        ]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "enviar":
        texto = "📸 *Envía la captura ahora*\n\nAdjunta la foto del comprobante."
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="premium:info")]]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "mipremium":
        user = q.from_user
        estado = estado_suscripcion(user.id)
        if estado == "admin":
            texto = "👑 *Admin*"
        elif estado == "activo":
            fecha = obtener_premium_hasta(user.id)
            texto = (f"💎 *Activa*\n📅 Vence: *{fecha.strftime('%d/%m/%Y %H:%M')}*\n"
                     f"⏳ Quedan: *{texto_tiempo_restante(user.id)}*")
        elif estado == "expirado":
            fecha = obtener_premium_hasta(user.id)
            texto = f"⚠️ *Expirada*\n📅 {fecha.strftime('%d/%m/%Y') if fecha else '?'}"
        else:
            texto = "💎 Sin suscripción."
        kb = [
            [InlineKeyboardButton("💎 Renovar", callback_data="premium:info")],
            [InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")],
        ]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb))


async def cmd_premium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = (
        f"💎 *SUSCRIPCIÓN PREMIUM*\n\n"
        f"💵 {PRECIO_CUP} CUP / {DIAS_SUSCRIPCION} días\n\n"
        f"💳 `{TARJETA}`\n🔢 `{NUM_VERIFICACION}`\n\n"
        f"Envía la captura al bot."
    )
    kb = [[InlineKeyboardButton("📸 Enviar captura", callback_data="premium:enviar")]]
    await update.message.reply_text(texto, parse_mode="Markdown",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def cmd_mipremium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    estado = estado_suscripcion(user.id)
    if estado == "admin":
        texto = "👑 *Admin*"
    elif estado == "activo":
        fecha = obtener_premium_hasta(user.id)
        texto = f"💎 *Activa*\n📅 {fecha.strftime('%d/%m/%Y %H:%M')}\n⏳ {texto_tiempo_restante(user.id)}"
    elif estado == "expirado":
        texto = "⚠️ *Expirada*\nUsa /premium"
    else:
        texto = "💎 Sin suscripción."
    await update.message.reply_text(texto, parse_mode="Markdown")


# ============================================================================
# FOTO + PAGOS
# ============================================================================
async def foto_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    estado = estado_suscripcion(user.id)
    if estado == "admin":
        return
    if estado == "activo":
        await update.message.reply_text("💎 Ya eres premium.")
        return

    foto = update.message.photo[-1]
    pago_id = registrar_pago(user.id, user.username, foto.file_id, PRECIO_CUP)

    await update.message.reply_text(
        f"✅ *Captura recibida*\n🆔 Pago #{pago_id}\n💵 {PRECIO_CUP} CUP\n⏳ Pendiente",
        parse_mode="Markdown")

    if GRUPO_ADMIN_ID:
        try:
            un = escape_md(user.username or user.first_name)
            caption = (
                f"🆕 *PAGO #{pago_id}*\n"
                f"👤 @{un}\n🆔 `{user.id}`\n💵 {PRECIO_CUP} CUP\n"
                f"📅 {datetime.now().strftime('%d/%m/%Y %H:%M')}"
            )
            kb = [[
                InlineKeyboardButton("✅ Aprobar", callback_data=f"pago:ok:{pago_id}"),
                InlineKeyboardButton("❌ Rechazar", callback_data=f"pago:ko:{pago_id}"),
            ]]
            await context.bot.send_photo(
                chat_id=GRUPO_ADMIN_ID, photo=foto.file_id,
                caption=caption, parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(kb))
        except Exception as e:
            log(f"⚠️ {e}")


async def pago_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q.from_user.id != ADMIN_ID:
        await q.answer("⛔ Solo admin", show_alert=True)
        return
    await q.answer()

    parts = q.data.split(":")
    if len(parts) != 3:
        return
    accion, pago_id = parts[1], int(parts[2])

    if accion == "ok":
        res = aprobar_pago(pago_id, q.from_user.id)
        if not res:
            await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n⚠️ Ya procesado.",
                                          parse_mode="Markdown")
            return
        uid, fecha = res
        try:
            await q.edit_message_caption(
                caption=(q.message.caption or "") + f"\n\n✅ APROBADO · vence {fecha.strftime('%d/%m/%Y')}",
                parse_mode="Markdown")
        except Exception:
            pass
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=f"🎉 *¡PAGO APROBADO!*\n💎 Premium activo\n📅 {fecha.strftime('%d/%m/%Y %H:%M')}\n\nEscribe /start.",
                parse_mode="Markdown")
        except Exception as e:
            log(f"⚠️ {e}")
        if GRUPO_ID:
            try:
                await context.bot.send_message(
                    chat_id=GRUPO_ID,
                    text=f"💎 *Nueva suscripción*\n📅 Vence: *{fecha.strftime('%d/%m/%Y %H:%M')}*",
                    parse_mode="Markdown")
            except Exception:
                pass
    elif accion == "ko":
        pago = get_pago(pago_id)
        uid = pago[1] if pago else None
        if not rechazar_pago(pago_id, q.from_user.id, "Rechazado"):
            await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n⚠️ Ya procesado.",
                                          parse_mode="Markdown")
            return
        try:
            await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n❌ RECHAZADO",
                                          parse_mode="Markdown")
        except Exception:
            pass
        if uid:
            try:
                await context.bot.send_message(chat_id=uid,
                    text="❌ *Pago rechazado*\nUsa /premium para reintentar.",
                    parse_mode="Markdown")
            except Exception:
                pass


# ============================================================================
# ADMIN
# ============================================================================
async def cmd_adduser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("Uso: `/adduser <id> [días]`", parse_mode="Markdown")
        return
    try:
        target = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ ID inválido.")
        return
    dias = DIAS_SUSCRIPCION
    if len(context.args) > 1:
        try:
            dias = int(context.args[1])
        except ValueError:
            pass
    nueva = agregar_o_extender_usuario(target, dias, update.effective_user.id)
    await update.message.reply_text(
        f"✅ `{target}`\n📅 {nueva.strftime('%d/%m/%Y %H:%M')}\n⏳ {dias}d",
        parse_mode="Markdown")
    try:
        await context.bot.send_message(
            chat_id=target,
            text=f"🎉 *Premium activo*\n📅 {nueva.strftime('%d/%m/%Y %H:%M')}\n\n/start",
            parse_mode="Markdown")
    except Exception:
        pass


async def cmd_removeuser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or not context.args:
        return
    try:
        target = int(context.args[0])
    except ValueError:
        return
    if target == ADMIN_ID:
        await update.message.reply_text("⛔ No puedes eliminarte.")
        return
    if quitar_usuario(target):
        await update.message.reply_text(f"✅ `{target}` eliminado.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ No existía.")


async def cmd_listusers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    rows = listar_usuarios()
    if not rows:
        await update.message.reply_text("Sin usuarios.")
        return
    txt = f"👥 *{len(rows)} usuarios:*\n\n"
    for uid, un, nom, ph, _ in rows:
        marca = "👑" if uid == ADMIN_ID else "👤"
        if ph:
            try:
                f = datetime.fromisoformat(ph)
                est = "✅" if f > datetime.now() else "❌"
                exp = f.strftime('%d/%m/%y')
            except Exception:
                est, exp = "?", "?"
        else:
            est, exp = "❌", "?"
        txt += f"{marca} `{uid}` {est} {exp}\n"
        if len(txt) > 3500:
            await update.message.reply_text(txt, parse_mode="Markdown")
            txt = ""
    if txt:
        await update.message.reply_text(txt, parse_mode="Markdown")


async def cmd_pendientes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    rows = listar_pagos_pendientes()
    if not rows:
        await update.message.reply_text("✅ Sin pendientes.")
        return
    txt = f"⏳ *{len(rows)} pendientes:*\n\n"
    for pid, uid, un, monto, cr in rows:
        txt += f"• *#{pid}* @{escape_md(un or '?')} (`{uid}`) {monto} CUP\n  `/aprobar {pid}`\n\n"
    await update.message.reply_text(txt, parse_mode="Markdown")


async def cmd_aprobar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or not context.args:
        return
    try:
        pid = int(context.args[0])
    except ValueError:
        return
    res = aprobar_pago(pid, update.effective_user.id)
    if not res:
        await update.message.reply_text("⚠️ No encontrado.")
        return
    uid, fecha = res
    await update.message.reply_text(f"✅ `{uid}`\n📅 {fecha.strftime('%d/%m/%Y')}",
                                     parse_mode="Markdown")
    try:
        await context.bot.send_message(chat_id=uid,
            text=f"🎉 *PAGO APROBADO*\n📅 {fecha.strftime('%d/%m/%Y %H:%M')}\n\n/start",
            parse_mode="Markdown")
    except Exception:
        pass


async def cmd_rechazar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID or not context.args:
        return
    try:
        pid = int(context.args[0])
    except ValueError:
        return
    pago = get_pago(pid)
    uid = pago[1] if pago else None
    if not rechazar_pago(pid, update.effective_user.id, "Rechazado"):
        await update.message.reply_text("⚠️ Ya procesado.")
        return
    await update.message.reply_text(f"✅ #{pid} rechazado.")
    if uid:
        try:
            await context.bot.send_message(chat_id=uid,
                text="❌ *Pago rechazado*\nUsa /premium para reintentar.",
                parse_mode="Markdown")
        except Exception:
            pass


async def cmd_modotest(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    actual = "on" if modo_test_activo() else "off"
    texto = (
        f"🧪 *MODO TEST*\n\nEstado: *{'ACTIVADO' if actual == 'on' else 'DESACTIVADO'}*\n\n"
        f"Cuando está activado, eres tratado como usuario común en el flujo "
        f"del bot. Los comandos de admin siguen funcionando."
    )
    kb = [[InlineKeyboardButton(
        f"{'🔴 Desactivar' if actual == 'on' else '🟢 Activar'} modo test",
        callback_data="modotest:toggle")]]
    await update.message.reply_text(texto, parse_mode="Markdown",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def modotest_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q.from_user.id != ADMIN_ID:
        await q.answer("⛔ Solo admin", show_alert=True)
        return
    await q.answer()
    nuevo = toggle_modo_test()
    _invalidar_auth(ADMIN_ID)
    if nuevo == "on":
        await q.edit_message_text("🧪 *Modo TEST activado*\n\n/start para probar como usuario.",
                                    parse_mode="Markdown")
    else:
        await q.edit_message_text("✅ *Modo TEST desactivado*\n\nVuelves a ser admin.",
                                    parse_mode="Markdown")


async def cmd_dbinfo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM usuarios_autorizados")
            u = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM predicciones")
            p = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM pagos WHERE estado='pendiente'")
            pend = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM cache")
            c = cur.fetchone()[0]
        modo = "🟢 ON" if modo_test_activo() else "🔴 OFF"
        await update.message.reply_text(
            f"💾 *DB*\n👥 {u} · 📊 {p}\n⏳ {pend} pagos pend · 💾 {c} cache\n🧪 {modo}",
            parse_mode="Markdown")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


# ============================================================================
# STATSGENERAL (NUEVO)
# ============================================================================
async def cmd_statsgeneral(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            # Globales
            cur.execute("""
                SELECT 
                    COUNT(*) FILTER (WHERE estado = 'acierto'),
                    COUNT(*) FILTER (WHERE estado = 'fallo'),
                    COUNT(*) FILTER (WHERE estado = 'pendiente'),
                    COUNT(*) FILTER (WHERE estado IN ('acierto', 'fallo'))
                FROM predicciones
            """)
            aciertos, fallos, pend, total = cur.fetchone() or (0, 0, 0, 0)

            # Top usuarios
            cur.execute("""
                SELECT user_id, username,
                       COUNT(*) FILTER (WHERE estado = 'acierto') AS ok,
                       COUNT(*) FILTER (WHERE estado = 'fallo') AS ko
                FROM predicciones
                WHERE estado IN ('acierto', 'fallo')
                GROUP BY user_id, username
                ORDER BY ok DESC
                LIMIT 10
            """)
            top_users = cur.fetchall()

            # Por mercado
            cur.execute("""
                SELECT mercado,
                       COUNT(*) FILTER (WHERE estado = 'acierto') AS ok,
                       COUNT(*) FILTER (WHERE estado = 'fallo') AS ko
                FROM predicciones
                WHERE estado IN ('acierto', 'fallo') AND mercado IS NOT NULL
                GROUP BY mercado
                ORDER BY (ok + ko) DESC
            """)
            por_mercado = cur.fetchall()
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")
        return

    pct = (aciertos / total * 100) if total else 0
    texto = (
        f"📊 *ESTADÍSTICAS GENERALES*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Aciertos: *{aciertos}*\n"
        f"❌ Fallos: *{fallos}*\n"
        f"⏳ Pendientes: *{pend}*\n"
        f"📈 Efectividad global: *{pct:.1f}%*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    if por_mercado:
        texto += "📋 *Por mercado:*\n"
        for m, ok, ko in por_mercado:
            t = ok + ko
            p = (ok / t * 100) if t else 0
            texto += f"  • {m}: {ok}✅ / {ko}❌ ({p:.0f}%)\n"
        texto += "\n"

    if top_users:
        texto += "🏆 *Top usuarios:*\n"
        for i, (uid, un, ok, ko) in enumerate(top_users, 1):
            t = ok + ko
            p = (ok / t * 100) if t else 0
            un_esc = escape_md(un or f"user_{uid}")
            texto += f"  {i}. @{un_esc}: {ok}✅/{ko}❌ ({p:.0f}%)\n"

    if len(texto) > 4000:
        texto = texto[:3950] + "…"

    await update.message.reply_text(texto, parse_mode="Markdown")


async def cmd_verificar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Fuerza la verificación ahora mismo."""
    if update.effective_user.id != ADMIN_ID:
        return
    await update.message.reply_text("🔍 Ejecutando verificación manual...")
    try:
        await job_verificar_predicciones(context)
        await update.message.reply_text("✅ Verificación completada. Mira los logs.")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


# ============================================================================
# LIGA → MATCH → MERCADOS → SELECCIÓN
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
        await q.edit_message_text(f"❌ {e}", reply_markup=InlineKeyboardMarkup(kb))
        return

    if not partidos:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")]]
        await q.edit_message_text(f"Sin partidos ({origen}).",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    kb = []
    for m in partidos:
        h = m['homeTeam'].get('name') or m['homeTeam'].get('shortName', '?')
        a = m['awayTeam'].get('name') or m['awayTeam'].get('shortName', '?')
        fecha = m['utcDate'][:16].replace("T", " ")
        estado = m.get('status', '')
        suf = ""
        if estado in ('IN_PLAY', 'PAUSED'): suf = " 🔴"
        elif estado == 'FINISHED': suf = " ✅"
        elif estado in ('SCHEDULED', 'TIMED'): suf = " ⏳"
        kb.append([InlineKeyboardButton(f"{h} vs {a}\n{fecha}{suf}",
                                         callback_data=f"match:{m['id']}")])
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")])
    await q.edit_message_text(f"⚽ *{origen}* — {COMPETICIONES[cid]}",
                                parse_mode="Markdown",
                                reply_markup=InlineKeyboardMarkup(kb))


async def match_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    match_id = int(q.data.split(":")[1])
    cid = st(q.from_user.id).get("liga")

    await q.edit_message_text("⏳ Analizando partido (~10s)...")
    try:
        match = await asyncio.to_thread(_get_match, match_id)
        if not match:
            raise Exception("Partido no encontrado")
    except Exception as e:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")]]
        await q.edit_message_text(f"❌ {e}", reply_markup=InlineKeyboardMarkup(kb))
        return

    info = {
        "match_id": match_id,
        "home_id": match['homeTeam']['id'],
        "away_id": match['awayTeam']['id'],
        "home": match['homeTeam'].get('name') or match['homeTeam'].get('shortName', '?'),
        "away": match['awayTeam'].get('name') or match['awayTeam'].get('shortName', '?'),
        "fecha": match['utcDate'][:16].replace("T", " "),
        "fecha_iso": match['utcDate'],
        "liga": cid,
        "liga_nombre": COMPETICIONES.get(cid, "?"),
        "status": match.get('status', ''),
    }
    st(q.from_user.id)["info"] = info

    # Calcular predicción en background
    try:
        prob = await asyncio.to_thread(_predecir, info)
    except Exception as e:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")]]
        await q.edit_message_text(
            f"❌ *No se pudo analizar*\n\n`{e}`",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
        return

    st(q.from_user.id)["prob"] = prob

    # Si el partido ya terminó, no permitir apostar
    if info['status'] == 'FINISHED':
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")]]
        await q.edit_message_text(
            f"⚠️ *Este partido ya terminó.*\nNo se puede apostar.",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
        return

    # Menú de mercados
    kb = []
    for mkey, mcfg in MERCADOS.items():
        # Botón resumen de cada mercado
        kb.append([InlineKeyboardButton(
            mcfg['titulo'], callback_data=f"mkt:{mkey}")])
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")])

    await q.edit_message_text(
        f"🏆 *{escape_md(info['home'])} vs {escape_md(info['away'])}*\n"
        f"📅 {info['fecha']}  ·  {info['liga_nombre']}\n\n"
        f"💰 *Selecciona tu apuesta:*\n"
        f"(cuotas calculadas con 20,000 simulaciones)",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb))


async def mkt_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Usuario elige un mercado → submenú con opciones y cuotas."""
    q = update.callback_query
    await q.answer()
    mkey = q.data.split(":")[1]
    info = st(q.from_user.id).get("info")
    prob = st(q.from_user.id).get("prob")
    if not info or not prob:
        await q.edit_message_text("❌ Sesión expirada. /start")
        return

    cfg = MERCADOS.get(mkey)
    if not cfg:
        return

    kb = []
    for op_key, op_txt, fn in cfg['opciones']:
        p = fn(prob)
        cuota = prob_a_cuota(p)
        kb.append([InlineKeyboardButton(
            f"{op_txt}  @  {cuota:.2f}  ({p:.0f}%)",
            callback_data=f"sel:{mkey}:{op_key}")])
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data=f"match:{info['match_id']}")])

    await q.edit_message_text(
        f"🏆 *{escape_md(info['home'])} vs {escape_md(info['away'])}*\n\n"
        f"📊 *{cfg['titulo']}*\n\n"
        f"Selecciona una opción:",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb))


async def sel_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Usuario selecciona opción concreta → guarda apuesta + PNG."""
    q = update.callback_query
    await q.answer("✅ Apuesta registrada")

    parts = q.data.split(":")
    if len(parts) != 3:
        return
    mkey, skey = parts[1], parts[2]

    info = st(q.from_user.id).get("info")
    prob = st(q.from_user.id).get("prob")
    if not info or not prob:
        await q.edit_message_text("❌ Sesión expirada. /start")
        return

    cfg = MERCADOS.get(mkey)
    if not cfg:
        return

    # Calcular probabilidad y cuota de la selección
    p_sel = prob_de_seleccion(mkey, skey, prob)
    cuota = prob_a_cuota(p_sel)

    # Guardar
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
        "prob_over15": prob['over_15'],
        "prob_over25": prob['over_25'],
        "prob_over35": prob['over_35'],
        "prob_ambos": prob['ambos_marcan'],
        "xg_local": prob['xg_local'],
        "xg_visitante": prob['xg_visitante'],
        "goles_total": prob['goles_total_medio'],
        "tarjetas_total": prob['tarjetas_total_medio'],
        "over45_tarjetas": prob['over_45_tarjetas'],
        "mercado": mkey,
        "seleccion": skey,
        "cuota": cuota,
        "prob_seleccion": p_sel,
    })

    # PNG
    try:
        png = await asyncio.to_thread(generar_png, info, prob, pred_id,
                                       mkey, skey, cuota, p_sel)
    except Exception as e:
        await q.edit_message_text(f"⚠️ #{pred_id} guardada pero PNG falló: {e}")
        return

    # Label amigable
    op_label = skey
    for k, t, _ in cfg['opciones']:
        if k == skey:
            op_label = t
            break

    texto = (
        f"🎯 *Apuesta registrada*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🏆 *{escape_md(info['home'])} vs {escape_md(info['away'])}*\n"
        f"📅 {info['fecha']}\n\n"
        f"📊 *{cfg['titulo']}*\n"
        f"👉 {op_label}\n"
        f"💰 Cuota: *{cuota}*\n"
        f"📈 Probabilidad: *{p_sel:.1f}%*\n\n"
        f"🆔 Apuesta #{pred_id}\n\n"
        f"_Cuando termine el partido te aviso automáticamente._"
    )

    kb = [
        [InlineKeyboardButton("⚽ Otra apuesta", callback_data="menu:predecir"),
         InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]

    await context.bot.send_photo(
        chat_id=q.from_user.id, photo=png, caption=texto,
        parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
    try:
        await q.delete_message()
    except Exception:
        pass

    # Grupo público (solo si está configurado)
    if GRUPO_ID:
        try:
            png.seek(0)
            un = escape_md(q.from_user.username or q.from_user.first_name or "usuario")
            await context.bot.send_photo(
                chat_id=GRUPO_ID, photo=png,
                caption=(f"🆕 *Nueva apuesta*\n👤 @{un}\n\n"
                         f"🏆 {escape_md(info['home'])} vs {escape_md(info['away'])}\n"
                         f"📊 {cfg['titulo']} → {op_label}\n"
                         f"💰 Cuota: *{cuota}*"),
                parse_mode="Markdown")
        except Exception as e:
            log(f"⚠️ Grupo: {e}")


def _predecir(info):
    cid = info['liga']
    sl = obtener_stats_equipo(info['home_id'], cid, 'home')
    if not sl:
        raise Exception(f"Sin stats de {info['home']}")
    sv = obtener_stats_equipo(info['away_id'], cid, 'away')
    if not sv:
        raise Exception(f"Sin stats de {info['away']}")
    sim = SimuladorMontecarlo(20000)
    return sim.ejecutar(sl, sv)


# ============================================================================
# MISPREDS / RESUMEN
# ============================================================================
async def mostrar_mispreds(q):
    rows = predicciones_user(q.from_user.id, 10)
    if not rows:
        kb = [[InlineKeyboardButton("⚽ Apostar", callback_data="menu:predecir")],
              [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]
        await q.edit_message_text("📋 *Sin apuestas aún.*", parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    txt = "📋 *Tus últimas apuestas:*\n━━━━━━━━━━━━━━━━━━━━\n"
    for r in rows:
        pid, local, away, fecha, mkey, skey, cuota, psel, estado, liga_nombre = r
        emoji = {"pendiente": "⏳", "acierto": "✅", "fallo": "❌"}.get(estado, "❓")
        cfg = MERCADOS.get(mkey, {})
        op_label = skey
        for k, t, _ in cfg.get('opciones', []):
            if k == skey:
                op_label = t
                break
        txt += (f"\n{emoji} *#{pid}* — {escape_md(local)} vs {escape_md(away)}\n"
                f"     {cfg.get('corto', mkey)}: {op_label} @ {cuota}\n"
                f"     {fecha} · {liga_nombre}\n")
    kb = [
        [InlineKeyboardButton("⚽ Nueva", callback_data="menu:predecir"),
         InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await q.edit_message_text(txt, parse_mode="Markdown",
                               reply_markup=InlineKeyboardMarkup(kb))


async def mostrar_resumen(q):
    a, f, p = resumen_user(q.from_user.id)
    total = a + f
    pct = (a / total * 100) if total else 0
    txt = (f"📈 *TU RESUMEN*\n━━━━━━━━━━━━━━━━━━━━\n"
           f"✅ Aciertos: *{a}*\n❌ Fallos: *{f}*\n⏳ Pendientes: *{p}*\n"
           f"━━━━━━━━━━━━━━━━━━━━\n"
           f"🎯 Efectividad: *{pct:.1f}%* ({total})")
    kb = [
        [InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds")],
        [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await q.edit_message_text(txt, parse_mode="Markdown",
                               reply_markup=InlineKeyboardMarkup(kb))


async def cmd_mispreds(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = predicciones_user(update.effective_user.id, 10)
    if not rows:
        await update.message.reply_text("📋 Sin apuestas. /start")
        return
    txt = "📋 *Tus últimas apuestas:*\n━━━━━━━━━━━━━━━━━━━━\n"
    for r in rows:
        pid, local, away, fecha, mkey, skey, cuota, psel, estado, liga_nombre = r
        emoji = {"pendiente": "⏳", "acierto": "✅", "fallo": "❌"}.get(estado, "❓")
        cfg = MERCADOS.get(mkey, {})
        op_label = skey
        for k, t, _ in cfg.get('opciones', []):
            if k == skey:
                op_label = t
                break
        txt += f"\n{emoji} *#{pid}* {escape_md(local)} vs {escape_md(away)}\n  {op_label} @ {cuota}\n"
    await update.message.reply_text(txt, parse_mode="Markdown")


async def cmd_resumen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    a, f, p = resumen_user(update.effective_user.id)
    total = a + f
    pct = (a / total * 100) if total else 0
    await update.message.reply_text(
        f"📈 *Resumen*\n✅ {a} · ❌ {f} · ⏳ {p}\n🎯 {pct:.1f}%",
        parse_mode="Markdown")


# ============================================================================
# OTROS COMANDOS
# ============================================================================
async def cmd_ligas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = [[InlineKeyboardButton(n, callback_data=f"liga:{cid}")]
          for cid, n in COMPETICIONES.items()]
    kb.append([InlineKeyboardButton("🏠 Menú", callback_data="menu:main")])
    await update.message.reply_text("🏆 *Elige torneo*", parse_mode="Markdown",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def cmd_ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ *COMANDOS*\n"
        "/start /menu — Menú\n/ligas — Torneos\n"
        "/mispredicciones — Apuestas\n/resumen — Historial\n"
        "/premium — Pagar\n/mipremium — Tu estado\n/whoami — Tu ID\n\n"
        "👑 *Admin:* /statsgeneral /verificar /modotest /dbinfo /adduser /aprobar /pendientes",
        parse_mode="Markdown")


async def cmd_about(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🏆 *ANALIZADOR DE APUESTAS PRO*\n\n"
        "📊 Montecarlo 20,000 sims\n"
        "💰 Cuotas tipo casa de apuestas\n"
        "✅ Verificación automática\n"
        "🌐 Football-Data.org\n\n"
        f"💵 {PRECIO_CUP} CUP / {DIAS_SUSCRIPCION} días",
        parse_mode="Markdown")


async def cmd_whoami(update: Update, context: ContextTypes.DEFAULT_TYPE):
    import html as _html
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
    modo = ""
    if ADMIN_ID and u.id == ADMIN_ID and modo_test_activo():
        modo = "\n🧪 Modo test: ACTIVADO"
    username = _html.escape(u.username or "sin username")
    await update.message.reply_text(
        f"👤 <b>Tu información</b>\n\n"
        f"🆔 ID: <code>{u.id}</code>\n"
        f"📛 @{username}\n"
        f"🔑 Estado: {info}{modo}",
        parse_mode="HTML")


# ============================================================================
# MAIN
# ============================================================================
def main():
    if not TELEGRAM_TOKEN:
        log("❌ Falta TELEGRAM_TOKEN"); return
    if not FD_KEY:
        log("❌ Falta FOOTBALL_DATA_KEY"); return
    if not DATABASE_URL:
        log("❌ Falta DATABASE_URL"); return

    init_pool()
    init_db()
    init_usuarios_autorizados()

    log(f"👑 Admin: {ADMIN_ID}")
    log(f"💵 {PRECIO_CUP} CUP / {DIAS_SUSCRIPCION}d")
    log(f"💰 Margen casa: {MARGEN_CASA*100:.0f}%")
    log(f"🔍 Verificación cada {VERIFICAR_INTERVALO_MIN} min")

    app = Application.builder().token(TELEGRAM_TOKEN).build()

    # Middleware
    app.add_handler(MessageHandler(filters.ALL, auth_middleware), group=-1)
    app.add_handler(CallbackQueryHandler(auth_middleware), group=-1)

    # Públicos
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("menu", cmd_start))
    app.add_handler(CommandHandler("ligas", cmd_ligas))
    app.add_handler(CommandHandler("mispredicciones", cmd_mispreds))
    app.add_handler(CommandHandler("resumen", cmd_resumen))
    app.add_handler(CommandHandler("premium", cmd_premium))
    app.add_handler(CommandHandler("mipremium", cmd_mipremium))
    app.add_handler(CommandHandler("whoami", cmd_whoami))
    app.add_handler(CommandHandler("ayuda", cmd_ayuda))
    app.add_handler(CommandHandler("about", cmd_about))

    # Admin
    app.add_handler(CommandHandler("adduser", cmd_adduser))
    app.add_handler(CommandHandler("removeuser", cmd_removeuser))
    app.add_handler(CommandHandler("listusers", cmd_listusers))
    app.add_handler(CommandHandler("pendientes", cmd_pendientes))
    app.add_handler(CommandHandler("aprobar", cmd_aprobar))
    app.add_handler(CommandHandler("rechazar", cmd_rechazar))
    app.add_handler(CommandHandler("modotest", cmd_modotest))
    app.add_handler(CommandHandler("dbinfo", cmd_dbinfo))
    app.add_handler(CommandHandler("statsgeneral", cmd_statsgeneral))
    app.add_handler(CommandHandler("verificar", cmd_verificar))

    # Foto
    app.add_handler(MessageHandler(filters.PHOTO, foto_handler))

    # Callbacks
    app.add_handler(CallbackQueryHandler(menu_cb, pattern="^menu:"))
    app.add_handler(CallbackQueryHandler(premium_cb, pattern="^premium:"))
    app.add_handler(CallbackQueryHandler(pago_cb, pattern="^pago:"))
    app.add_handler(CallbackQueryHandler(modotest_cb, pattern="^modotest:"))
    app.add_handler(CallbackQueryHandler(liga_cb, pattern="^liga:"))
    app.add_handler(CallbackQueryHandler(match_cb, pattern="^match:"))
    app.add_handler(CallbackQueryHandler(mkt_cb, pattern="^mkt:"))
    app.add_handler(CallbackQueryHandler(sel_cb, pattern="^sel:"))

    # Job de verificación
    if app.job_queue:
        app.job_queue.run_repeating(
            job_verificar_predicciones,
            interval=VERIFICAR_INTERVALO_MIN * 60,
            first=30)
        log(f"⏰ Job verificación cada {VERIFICAR_INTERVALO_MIN} min")
    else:
        log("⚠️ job_queue no disponible. Instala python-telegram-bot[job-queue]")

    log("🤖 Bot corriendo...")
    app.run_polling()


if __name__ == "__main__":
    main()
