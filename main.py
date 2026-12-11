#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🏆 ANALIZADOR DE APUESTAS PRO — Con Términos y Condiciones iniciales
"""

import os
import asyncio
import time
import json
import threading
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

MARGEN_CASA = 0.07
CUOTA_MIN = 1.01
CUOTA_MAX = 100.0
VERIFICAR_INTERVALO_MIN = 15
HORAS_MARGEN_VERIFICACION = 2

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
    "/terminos", "/aceptar",
)
COMANDOS_ADMIN = (
    "/adduser", "/removeuser", "/listusers", "/pendientes",
    "/aprobar", "/rechazar", "/modotest", "/dbinfo", "/resetpagos",
    "/statsgeneral", "/verificar", "/limpiar_premium",
)
CALLBACKS_LIBRES = ("premium:", "tyc:")
CALLBACKS_ADMIN = ("modotest:", "limpiar:", "pago:")

_last_call = 0.0
_pool = None


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


def esc(t):
    if t is None:
        return ""
    return str(t).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def code(t):
    return f"<code>{t}</code>"


# ============================================================================
# TÉRMINOS Y CONDICIONES
# ============================================================================
TEXTO_TERMINOS = (
    "📜 <b>TÉRMINOS Y CONDICIONES</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "Bienvenido a <b>Analizador de Apuestas PRO</b>. "
    "Antes de continuar, lee y acepta lo siguiente:\n\n"
    "🎯 <b>1. Naturaleza del servicio</b>\n"
    "Somos una herramienta de análisis estadístico avanzado que "
    "usa simulaciones Montecarlo (20,000 por partido), estadísticas "
    "históricas y modelos matemáticos complejos para generar "
    "probabilidades aproximadas de resultados deportivos.\n\n"
    "⚠️ <b>2. Ningún sistema es infalible</b>\n"
    "Ningún modelo predictivo, por complejo que sea, es 100% viable "
    "ni garantiza aciertos. Nuestro sistema busca <b>acercarse a la "
    "realidad</b> basándose en datos, pero el deporte siempre tiene "
    "un componente de azar impredecible. No prometemos ganancias, "
    "ni aseguramos resultados. Úsalo como una herramienta de "
    "información, no como una garantía de éxito.\n\n"
    "💰 <b>3. No nos comprometemos con tus apuestas</b>\n"
    "No somos una casa de apuestas. <b>No participamos en tus "
    "apuestas</b>, no recibimos comisiones por tus ganancias ni "
    "asumimos pérdidas. Lo que hagas con la información que te "
    "brindamos es tu decisión y responsabilidad absoluta. Cobramos "
    "exclusivamente por el acceso al servicio de análisis "
    "estadístico, no por aciertos ni resultados.\n\n"
    "🎲 <b>4. Juega con conciencia</b>\n"
    "Las apuestas deportivas implican riesgo económico real. "
    "Recomendamos jugar con responsabilidad, solo lo que puedas "
    "permitirte perder, y nunca persiguiendo pérdidas. Si sientes "
    "que el juego afecta tu vida personal, familiar o financiera, "
    "busca ayuda profesional. Este bot no está diseñado para "
    "fomentar el juego compulsivo.\n\n"
    "📊 <b>5. Cuotas aproximadas</b>\n"
    "Las cuotas mostradas son <b>cálculos aproximados</b> del bot "
    "basados en probabilidades internas. No son cuotas oficiales de "
    "ninguna casa de apuestas. Pueden variar significativamente según "
    "la casa donde juegues, el mercado específico, el momento de la "
    "apuesta y otros factores externos. Son <b>Full Match</b> "
    "(partido completo, 90 minutos).\n\n"
    "🔒 <b>6. Responsabilidad del usuario</b>\n"
    "Al aceptar estos términos, declaras que:\n"
    "  • Eres mayor de edad en tu jurisdicción\n"
    "  • Asumes total responsabilidad por tus decisiones de apuesta\n"
    "  • No culparás al bot o a sus desarrolladores por pérdidas\n"
    "  • Usarás la herramienta de forma consciente y responsable\n"
    "  • Verificarás las cuotas en tu casa antes de apostar\n\n"
    "⚖️ <b>7. Limitación de responsabilidad</b>\n"
    "En la máxima medida permitida por la ley, no nos hacemos "
    "responsables de ningún daño directo, indirecto, incidental "
    "o consecuente derivado del uso de este bot, incluyendo "
    "pérdidas económicas por apuestas, decisiones tomadas basadas "
    "en nuestros análisis, o errores técnicos del sistema.\n\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "✅ Si estás de acuerdo con todo lo anterior, pulsa el botón "
    "para continuar."
)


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
        'opciones': [
            ('OVER', '⬆️ Over 1.5', lambda p: p['over_15']),
            ('UNDER', '⬇️ Under 1.5', lambda p: 100 - p['over_15']),
        ],
    },
    'GOLES_25': {
        'titulo': '⚽ Goles: Over/Under 2.5',
        'corto': 'O/U 2.5',
        'opciones': [
            ('OVER', '⬆️ Over 2.5', lambda p: p['over_25']),
            ('UNDER', '⬇️ Under 2.5', lambda p: 100 - p['over_25']),
        ],
    },
    'GOLES_35': {
        'titulo': '⚽ Goles: Over/Under 3.5',
        'corto': 'O/U 3.5',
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
}


def prob_a_cuota(prob_pct):
    if prob_pct is None or prob_pct <= 0:
        return CUOTA_MAX
    if prob_pct >= 99:
        prob_pct = 99
    cuota = (100.0 / prob_pct) * (1 - MARGEN_CASA)
    return round(max(CUOTA_MIN, min(CUOTA_MAX, cuota)), 2)


def prob_de_seleccion(mercado, seleccion, prob):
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


def verificar_seleccion(mercado, seleccion, sh, sa):
    total = sh + sa
    if mercado == '1X2':
        if seleccion == 'LOCAL': return sh > sa
        if seleccion == 'EMPATE': return sh == sa
        if seleccion == 'VISITANTE': return sh < sa
    if mercado == 'DOBLE':
        if seleccion == '1X': return sh >= sa
        if seleccion == '12': return sh != sa
        if seleccion == 'X2': return sh <= sa
    if mercado == 'GOLES_15':
        return (total > 1.5) if seleccion == 'OVER' else (total < 1.5)
    if mercado == 'GOLES_25':
        return (total > 2.5) if seleccion == 'OVER' else (total < 2.5)
    if mercado == 'GOLES_35':
        return (total > 3.5) if seleccion == 'OVER' else (total < 3.5)
    if mercado == 'BTTS':
        ambos = sh > 0 and sa > 0
        return ambos if seleccion == 'SI' else (not ambos)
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
# INIT DB
# ============================================================================
def init_db():
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
        CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, data TEXT, ts DOUBLE PRECISION);
        CREATE TABLE IF NOT EXISTS usuarios_autorizados (
            user_id BIGINT PRIMARY KEY, username TEXT, nombre TEXT,
            premium_hasta TEXT, added_by BIGINT, added_at TEXT);
        CREATE TABLE IF NOT EXISTS pagos (
            id SERIAL PRIMARY KEY, user_id BIGINT NOT NULL, username TEXT,
            foto_file_id TEXT, monto REAL, estado TEXT DEFAULT 'pendiente',
            creado_en TEXT, aprobado_por BIGINT, aprobado_en TEXT, nota TEXT);
        CREATE TABLE IF NOT EXISTS admin_config (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS usuarios_aceptaron_terminos (
            user_id BIGINT PRIMARY KEY, username TEXT, aceptado_en TEXT);
        CREATE TABLE IF NOT EXISTS predicciones (
            id SERIAL PRIMARY KEY, user_id BIGINT NOT NULL, username TEXT,
            match_id INTEGER, liga TEXT, liga_nombre TEXT, local TEXT, visitante TEXT, fecha TEXT,
            prob_local REAL, prob_empate REAL, prob_visitante REAL,
            prob_over15 REAL, prob_over25 REAL, prob_over35 REAL, prob_ambos REAL,
            xg_local REAL, xg_visitante REAL, goles_total REAL,
            mercado TEXT, seleccion TEXT, cuota REAL, prob_seleccion REAL,
            estado TEXT DEFAULT 'pendiente', resultado_real TEXT, verificado_en TEXT,
            notificado INTEGER DEFAULT 0, creada_en TEXT,
            marcada_por BIGINT, marcada_en TEXT);
        """)
    for sql in [
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS prob_over15 REAL",
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS prob_over25 REAL",
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS prob_over35 REAL",
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS mercado TEXT",
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS seleccion TEXT",
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS cuota REAL",
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS prob_seleccion REAL",
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS resultado_real TEXT",
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS verificado_en TEXT",
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS notificado INTEGER DEFAULT 0",
    ]:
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
            log("🔧 Sembrando ALLOWED_USERS (expirados)")
            ahora = datetime.now()
            exp = ahora.isoformat()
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
            cur.execute("""
                INSERT INTO usuarios_autorizados
                (user_id, premium_hasta, added_by, added_at)
                VALUES (%s, NULL, 0, %s)
                ON CONFLICT (user_id) DO NOTHING
            """, (ADMIN_ID, ahora.isoformat()))
        cur.execute("SELECT COUNT(*) FROM usuarios_autorizados")
        log(f"👥 Usuarios: {cur.fetchone()[0]}")


# ============================================================================
# TÉRMINOS ACEPTADOS
# ============================================================================
_TYC_CACHE = {}
_TYC_LOCK = threading.Lock()


def ha_aceptado_terminos(user_id):
    """True si el usuario ya aceptó los T&C."""
    # Admin no necesita aceptar (ya los conoce)
    if ADMIN_ID and user_id == ADMIN_ID:
        return True
    with _TYC_LOCK:
        if user_id in _TYC_CACHE:
            return _TYC_CACHE[user_id]
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM usuarios_aceptaron_terminos WHERE user_id = %s",
                    (user_id,))
        row = cur.fetchone()
    aceptado = row is not None
    with _TYC_LOCK:
        _TYC_CACHE[user_id] = aceptado
    return aceptado


def registrar_aceptacion_terminos(user_id, username):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO usuarios_aceptaron_terminos (user_id, username, aceptado_en)
            VALUES (%s, %s, %s)
            ON CONFLICT (user_id) DO UPDATE
            SET aceptado_en = EXCLUDED.aceptado_en, username = EXCLUDED.username
        """, (user_id, username, datetime.now().isoformat()))
    with _TYC_LOCK:
        _TYC_CACHE[user_id] = True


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
    if ADMIN_ID and user_id == ADMIN_ID:
        if modo_test_activo():
            return "expirado"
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
            """, (user_id, username, nombre, nueva.isoformat(), added_by, ahora.isoformat()))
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
        cur.execute("SELECT user_id FROM pagos WHERE id = %s AND estado = 'pendiente'", (pago_id,))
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
                prob_ambos, xg_local, xg_visitante, goles_total,
                mercado, seleccion, cuota, prob_seleccion, creada_en, estado
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                      %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pendiente')
            RETURNING id
        """, (
            p['user_id'], p.get('username'), p['match_id'], p['liga'], p['liga_nombre'],
            p['local'], p['visitante'], p['fecha'],
            p['prob_local'], p['prob_empate'], p['prob_visitante'],
            p.get('prob_over15'), p.get('prob_over25'), p.get('prob_over35'),
            p['prob_ambos'], p['xg_local'], p['xg_visitante'], p['goles_total'],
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


# ============================================================================
# VERIFICACIÓN AUTOMÁTICA
# ============================================================================
def verificar_prediccion(pred_id, match_id, mercado, seleccion):
    try:
        match = _get_match(match_id)
        if not match:
            return None
        if match.get('status', '') != 'FINISHED':
            return None
        score = match.get('score', {}).get('fullTime', {}) or {}
        gh = score.get('home')
        ga = score.get('away')
        if gh is None or ga is None:
            return None
        ok = verificar_seleccion(mercado, seleccion, gh, ga)
        return (ok, gh, ga)
    except Exception as e:
        log(f"⚠️ verificar_prediccion {pred_id}: {e}")
        return None


async def job_verificar_predicciones(context: ContextTypes.DEFAULT_TYPE):
    log("🔍 Job verificación iniciado")
    limite_tiempo = datetime.now() - timedelta(hours=HORAS_MARGEN_VERIFICACION)
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT id, user_id, match_id, mercado, seleccion, cuota,
                       local, visitante, fecha
                FROM predicciones
                WHERE estado = 'pendiente' AND notificado = 0 AND mercado IS NOT NULL
                ORDER BY id ASC LIMIT 100
            """)
            rows = cur.fetchall()
    except Exception as e:
        log(f"❌ Error leyendo pendientes: {e}")
        return

    procesadas = 0
    for pred_id, user_id, match_id, mercado, seleccion, cuota, local, visitante, fecha in rows:
        try:
            fecha_dt = datetime.fromisoformat(fecha.replace(" ", "T"))
            if fecha_dt > limite_tiempo:
                continue
        except Exception:
            pass

        res = await asyncio.to_thread(verificar_prediccion, pred_id, match_id, mercado, seleccion)
        if res is None:
            continue
        ok, gh, ga = res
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

        emoji = "🎉" if ok else "😔"
        estado_txt = "ACERTASTE" if ok else "FALLASTE"
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=(
                    f"{emoji} <b>{estado_txt}</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"🏆 <b>{esc(local)} vs {esc(visitante)}</b>\n"
                    f"📊 Resultado: <b>{gh}-{ga}</b>\n"
                    f"🎯 Tu apuesta: <b>{mercado} → {seleccion}</b>\n"
                    f"💰 Cuota: <b>{cuota}</b>"
                ),
                parse_mode="HTML")
        except Exception as e:
            log(f"⚠️ No notif a {user_id}: {e}")
        procesadas += 1
        await asyncio.sleep(0.5)

    log(f"✅ Job verificación: {procesadas} procesadas" if procesadas else "✅ Job: nada")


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
    }


def stats_desde_standings(standings, team_id):
    for tabla in standings.get('standings', []):
        if tabla.get('type') != 'TOTAL':
            continue
        for row in tabla.get('table', []):
            if row['team']['id'] == team_id:
                pg = row.get('playedGames', 1) or 1
                return {
                    'partidos': pg, 'victorias': row.get('won', 0),
                    'empates': row.get('draw', 0), 'derrotas': row.get('lost', 0),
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
        }


# ============================================================================
# PNG
# ============================================================================
def _trunc(s, n=14):
    return s if len(s) <= n else s[:n-1] + "…"


def generar_png_analisis(info, prob):
    fig = Figure(figsize=(10, 13), facecolor='#0f1923')
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 10); ax.set_ylim(0, 13); ax.axis('off')

    ax.add_patch(Rectangle((0, 12), 10, 1, facecolor='#1a2332'))
    ax.text(5, 12.65, 'ANÁLISIS PREMIUM', color='#f1c40f', fontsize=22,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 12.15, info['liga_nombre'], color='#7f8c8d', fontsize=12,
            ha='center', va='center')

    ax.text(2.5, 11.0, _trunc(info['home'], 15), color='#3498db', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 11.0, 'VS', color='#e74c3c', fontsize=15,
            ha='center', va='center', fontweight='bold')
    ax.text(7.5, 11.0, _trunc(info['away'], 15), color='#e74c3c', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 10.3, info['fecha'], color='#7f8c8d', fontsize=10,
            ha='center', va='center')

    ax.text(5, 9.4, 'PROBABILIDADES 1X2', color='white', fontsize=14,
            ha='center', va='center', fontweight='bold')
    y = 8.6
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

    ax.add_patch(FancyBboxPatch((1, 6.2), 8, 0.9,
                                 boxstyle="round,pad=0.05",
                                 facecolor='#1a2332', edgecolor=pc, linewidth=2.5))
    ax.text(5, 6.65, f'{pt}  ({maxp:.1f}%)', color=pc, fontsize=15,
            ha='center', va='center', fontweight='bold')

    ax.text(5, 5.5, 'GOLES ESPERADOS', color='white', fontsize=14,
            ha='center', va='center', fontweight='bold')
    y = 4.8
    for label, val in [
        ('xG Local', prob['xg_local']),
        ('xG Visitante', prob['xg_visitante']),
        ('Total', prob['goles_total_medio']),
    ]:
        ax.text(1.5, y, label, color='#bdc3c7', fontsize=11, ha='left', va='center')
        ax.text(8.5, y, f'{val:.2f}', color='#ecf0f1', fontsize=12,
                ha='right', va='center', fontweight='bold')
        y -= 0.45

    ax.text(5, 3.1, 'MERCADOS DISPONIBLES', color='white', fontsize=13,
            ha='center', va='center', fontweight='bold')
    y = 2.5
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
        y -= 0.42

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

    ax.text(0.3, 0.08, f'Partido #{info["match_id"]}', color='#7f8c8d', fontsize=9,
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
# T&C HANDLER (nuevo)
# ============================================================================
async def enviar_terminos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra los T&C con botón de aceptar."""
    kb = [[InlineKeyboardButton("✅ Aceptar y continuar", callback_data="tyc:aceptar")]]
    if update.message:
        await update.message.reply_text(
            TEXTO_TERMINOS, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb))
    else:
        q = update.callback_query
        await q.edit_message_text(
            TEXTO_TERMINOS, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb))


async def tyc_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Maneja el botón de aceptar términos."""
    q = update.callback_query
    user = q.from_user

    if not q.data.startswith("tyc:aceptar"):
        await q.answer()
        return

    try:
        registrar_aceptacion_terminos(user.id, user.username)
    except Exception as e:
        log(f"⚠️ Error registrando aceptación: {e}")
        await q.answer("Error guardando. Intenta de nuevo.", show_alert=True)
        return

    await q.answer("✅ Términos aceptados")

    # Redirigir al menú o pantalla premium según estado
    estado = estado_suscripcion(user.id)

    if estado in ("admin", "activo"):
        if estado == "admin":
            badge = "👑 <b>ADMIN</b>"
        else:
            badge = f"💎 <b>Premium</b> · ⏳ {texto_tiempo_restante(user.id)}"
        modo = ""
        if ADMIN_ID and user.id == ADMIN_ID and modo_test_activo():
            modo = "\n🧪 <b>MODO TEST</b> — /modotest off para salir"
        texto = (
            f"✅ <b>Términos aceptados</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🏆 <b>ANALIZADOR DE APUESTAS PRO</b>\n"
            f"{badge}{modo}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Elige una opción:"
        )
        kb = [
            [InlineKeyboardButton("⚽ Analizar partido", callback_data="menu:predecir")],
            [InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds"),
             InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen")],
            [InlineKeyboardButton("💎 Suscripción", callback_data="premium:mipremium"),
             InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
        ]
        await q.edit_message_text(texto, parse_mode="HTML",
                                    reply_markup=InlineKeyboardMarkup(kb))
    else:
        # No premium → pantalla premium
        await _enviar_pantalla_premium(q.message, user, estado)


async def cmd_terminos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ver T&C en cualquier momento."""
    await enviar_terminos(update, context)


# ============================================================================
# MIDDLEWARE
# ============================================================================
async def auth_middleware(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        raise ApplicationHandlerStop

    # 1. TÉRMINOS PRIMERO (excepto para admin)
    try:
        if not ha_aceptado_terminos(user.id):
            # Comando /aceptar → registrar directamente
            if update.message and update.message.text and update.message.text.startswith("/aceptar"):
                registrar_aceptacion_terminos(user.id, user.username)
                await update.message.reply_text(
                    "✅ <b>Términos aceptados</b>\n\nEscribe /start para continuar.",
                    parse_mode="HTML")
                raise ApplicationHandlerStop

            # Callback tyc:aceptar → handler lo procesa (no lo bloqueamos)
            if update.callback_query and update.callback_query.data:
                if update.callback_query.data.startswith("tyc:"):
                    return

            # Cualquier otra cosa → mostrar términos
            if update.callback_query:
                await update.callback_query.answer(
                    "Debes aceptar los términos primero", show_alert=True)
                raise ApplicationHandlerStop

            # En privado → mostrar T&C
            if update.effective_chat and update.effective_chat.type == "private":
                await enviar_terminos(update, context)
                raise ApplicationHandlerStop

            # En grupo → silencio
            raise ApplicationHandlerStop
    except ApplicationHandlerStop:
        raise
    except Exception as e:
        log(f"⚠️ Error T&C middleware: {e}")

    # 2. RESTO del middleware (igual que antes)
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
        if update.callback_query and update.callback_query.data:
            for pref in CALLBACKS_ADMIN:
                if update.callback_query.data.startswith(pref):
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
            await update.callback_query.answer("💎 Necesitas premium. /premium", show_alert=True)
        except Exception:
            pass
        raise ApplicationHandlerStop

    if es_grupo:
        raise ApplicationHandlerStop

    await _enviar_pantalla_premium(update.message, user, estado)
    raise ApplicationHandlerStop


async def _enviar_pantalla_premium(message, user, estado):
    encabezado = "⚠️ <b>Tu suscripción expiró</b>" if estado == "expirado" else "💎 <b>Contenido Premium</b>"
    texto = (
        f"{encabezado}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🏆 <b>ANALIZADOR DE APUESTAS PRO</b>\n\n"
        f"🎲 20,000 simulaciones Montecarlo\n"
        f"📊 Cuotas tipo casa de apuestas\n"
        f"⚽ Goles · 🥅 BTTS\n"
        f"✅ Verificación automática de resultados\n"
        f"🖼️ Análisis profesional por partido\n\n"
        f"💎 <b>Suscripción:</b> {PRECIO_CUP} CUP / {DIAS_SUSCRIPCION} días\n\n"
        f"👉 Pulsa el botón para ver los datos de pago."
    )
    kb = [[InlineKeyboardButton("💎 Hacerme Premium", callback_data="premium:info")]]
    if estado == "expirado":
        kb.insert(0, [InlineKeyboardButton("🔄 Renovar", callback_data="premium:info")])
    try:
        await message.reply_text(texto, parse_mode="HTML",
                                  reply_markup=InlineKeyboardMarkup(kb))
    except Exception as e:
        log(f"⚠️ pantalla premium: {e}")


# ============================================================================
# HANDLERS
# ============================================================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    estado = estado_suscripcion(user.id)
    if estado not in ("admin", "activo"):
        await _enviar_pantalla_premium(update.message, user, estado)
        return
    if estado == "admin":
        badge = "👑 <b>ADMIN</b>"
    else:
        badge = f"💎 <b>Premium</b> · ⏳ {texto_tiempo_restante(user.id)}"
    modo = ""
    if ADMIN_ID and user.id == ADMIN_ID and modo_test_activo():
        modo = "\n🧪 <b>MODO TEST</b> — /modotest off para salir"
    texto = (
        f"🏆 <b>ANALIZADOR DE APUESTAS PRO</b>\n"
        f"{badge}{modo}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Elige una opción:"
    )
    kb = [
        [InlineKeyboardButton("⚽ Analizar partido", callback_data="menu:predecir")],
        [InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds"),
         InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen")],
        [InlineKeyboardButton("💎 Suscripción", callback_data="premium:mipremium"),
         InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
    ]
    await update.message.reply_text(texto, parse_mode="HTML",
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
        if estado == "admin":
            badge = "👑 <b>ADMIN</b>"
        else:
            badge = f"💎 <b>Premium</b> · ⏳ {texto_tiempo_restante(user.id)}"
        modo = ""
        if ADMIN_ID and user.id == ADMIN_ID and modo_test_activo():
            modo = "\n🧪 <b>MODO TEST</b> — /modotest off para salir"
        texto = f"🏆 <b>ANALIZADOR DE APUESTAS PRO</b>\n{badge}{modo}\n━━━━━━━━━━━━━━━━━━━━"
        kb = [
            [InlineKeyboardButton("⚽ Analizar partido", callback_data="menu:predecir")],
            [InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds"),
             InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen")],
            [InlineKeyboardButton("💎 Suscripción", callback_data="premium:mipremium"),
             InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
        ]
        await q.edit_message_text(texto, parse_mode="HTML",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "predecir":
        kb = [[InlineKeyboardButton(n, callback_data=f"liga:{cid}")]
              for cid, n in COMPETICIONES.items()]
        kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")])
        await q.edit_message_text("🏆 <b>Elige torneo</b>", parse_mode="HTML",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "ayuda":
        texto = (
            "ℹ️ <b>AYUDA</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n\n"
            "🔮 <b>Flujo:</b>\n"
            "  1. Elige torneo → partido\n"
            "  2. El bot genera el análisis (PNG)\n"
            "  3. Si registras la apuesta que hiciste en tu casa, "
            "el bot la verifica al terminar el partido\n\n"
            "⚠️ <b>Importante:</b>\n"
            "  • Cuotas son de Full Match (90 min)\n"
            "  • Son aproximadas, pueden variar según tu casa\n"
            "  • <b>No somos una casa de apuestas</b>\n"
            "  • Juega con conciencia y responsabilidad\n\n"
            "📋 <b>Comandos:</b>\n"
            "  /start — Menú\n"
            "  /mispredicciones — Tus apuestas\n"
            "  /resumen — Historial\n"
            "  /premium — Suscripción\n"
            "  /mipremium — Tu estado\n"
            "  /terminos — Ver T&C\n\n"
            "👑 <b>Admin:</b>\n"
            "  /statsgeneral /verificar /limpiar_premium /modotest /dbinfo"
        )
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")]]
        await q.edit_message_text(texto, parse_mode="HTML",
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
            f"💎 <b>SUSCRIPCIÓN PREMIUM</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"💵 <b>Precio:</b> {PRECIO_CUP} CUP\n"
            f"📅 <b>Duración:</b> {DIAS_SUSCRIPCION} días\n\n"
            f"📲 <b>Datos de pago:</b>\n"
            f"  💳 Tarjeta: {code(esc(TARJETA))}\n"
            f"  🔢 Confirmación: {code(esc(NUM_VERIFICACION))}\n"
            f"  💰 Importe: <b>{PRECIO_CUP} CUP</b>\n\n"
            f"Envía la captura del comprobante al bot."
        )
        kb = [
            [InlineKeyboardButton("📸 Enviar captura", callback_data="premium:enviar")],
            [InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")],
        ]
        await q.edit_message_text(texto, parse_mode="HTML",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "enviar":
        texto = "📸 <b>Envía la captura ahora</b>\n\nAdjunta la foto del comprobante."
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="premium:info")]]
        await q.edit_message_text(texto, parse_mode="HTML",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "mipremium":
        user = q.from_user
        estado = estado_suscripcion(user.id)
        if estado == "admin":
            texto = "👑 <b>Admin</b>"
        elif estado == "activo":
            fecha = obtener_premium_hasta(user.id)
            texto = (f"💎 <b>Activa</b>\n"
                     f"📅 Vence: <b>{fecha.strftime('%d/%m/%Y %H:%M')}</b>\n"
                     f"⏳ Quedan: <b>{texto_tiempo_restante(user.id)}</b>")
        elif estado == "expirado":
            fecha = obtener_premium_hasta(user.id)
            texto = f"⚠️ <b>Expirada</b>\n📅 {fecha.strftime('%d/%m/%Y') if fecha else '?'}"
        else:
            texto = "💎 Sin suscripción."
        kb = [
            [InlineKeyboardButton("💎 Renovar", callback_data="premium:info")],
            [InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")],
        ]
        await q.edit_message_text(texto, parse_mode="HTML",
                                   reply_markup=InlineKeyboardMarkup(kb))


async def cmd_premium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = (
        f"💎 <b>SUSCRIPCIÓN PREMIUM</b>\n\n"
        f"💵 {PRECIO_CUP} CUP / {DIAS_SUSCRIPCION} días\n\n"
        f"💳 {code(esc(TARJETA))}\n"
        f"🔢 {code(esc(NUM_VERIFICACION))}\n\n"
        f"Envía la captura al bot."
    )
    kb = [[InlineKeyboardButton("📸 Enviar captura", callback_data="premium:enviar")]]
    await update.message.reply_text(texto, parse_mode="HTML",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def cmd_mipremium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    estado = estado_suscripcion(user.id)
    if estado == "admin":
        texto = "👑 <b>Admin</b>"
    elif estado == "activo":
        fecha = obtener_premium_hasta(user.id)
        texto = f"💎 <b>Activa</b>\n📅 {fecha.strftime('%d/%m/%Y %H:%M')}\n⏳ {texto_tiempo_restante(user.id)}"
    elif estado == "expirado":
        texto = "⚠️ <b>Expirada</b>\nUsa /premium"
    else:
        texto = "💎 Sin suscripción."
    await update.message.reply_text(texto, parse_mode="HTML")


# ============================================================================
# FOTO / PAGOS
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
        f"✅ <b>Captura recibida</b>\n🆔 Pago #{pago_id}\n💵 {PRECIO_CUP} CUP\n⏳ Pendiente",
        parse_mode="HTML")
    if GRUPO_ADMIN_ID:
        try:
            un = esc(user.username or user.first_name or "usuario")
            caption = (
                f"🆕 <b>PAGO #{pago_id}</b>\n"
                f"👤 @{un}\n"
                f"🆔 {code(user.id)}\n"
                f"💵 {PRECIO_CUP} CUP\n"
                f"📅 {datetime.now().strftime('%d/%m/%Y %H:%M')}"
            )
            kb = [[
                InlineKeyboardButton("✅ Aprobar", callback_data=f"pago:ok:{pago_id}"),
                InlineKeyboardButton("❌ Rechazar", callback_data=f"pago:ko:{pago_id}"),
            ]]
            await context.bot.send_photo(
                chat_id=GRUPO_ADMIN_ID, photo=foto.file_id,
                caption=caption, parse_mode="HTML",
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
                                          parse_mode="HTML")
            return
        uid, fecha = res
        try:
            await q.edit_message_caption(
                caption=(q.message.caption or "") + f"\n\n✅ <b>APROBADO</b> · vence {fecha.strftime('%d/%m/%Y')}",
                parse_mode="HTML")
        except Exception:
            pass
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=(f"🎉 <b>¡PAGO APROBADO!</b>\n"
                      f"💎 Premium activo\n"
                      f"📅 {fecha.strftime('%d/%m/%Y %H:%M')}\n\n"
                      f"Escribe /start."),
                parse_mode="HTML")
        except Exception as e:
            log(f"⚠️ {e}")
        if GRUPO_ID:
            try:
                await context.bot.send_message(
                    chat_id=GRUPO_ID,
                    text=f"💎 <b>Nueva suscripción</b>\n📅 Vence: <b>{fecha.strftime('%d/%m/%Y %H:%M')}</b>",
                    parse_mode="HTML")
            except Exception:
                pass
    elif accion == "ko":
        pago = get_pago(pago_id)
        uid = pago[1] if pago else None
        if not rechazar_pago(pago_id, q.from_user.id, "Rechazado"):
            await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n⚠️ Ya procesado.",
                                          parse_mode="HTML")
            return
        try:
            await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n❌ <b>RECHAZADO</b>",
                                          parse_mode="HTML")
        except Exception:
            pass
        if uid:
            try:
                await context.bot.send_message(
                    chat_id=uid,
                    text="❌ <b>Pago rechazado</b>\nUsa /premium para reintentar.",
                    parse_mode="HTML")
            except Exception:
                pass


# ============================================================================
# ADMIN
# ============================================================================
async def cmd_adduser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("Uso: <code>/adduser &lt;id&gt; [días]</code>",
                                         parse_mode="HTML")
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
        f"✅ {code(target)}\n📅 <b>{nueva.strftime('%d/%m/%Y %H:%M')}</b>\n⏳ {dias}d",
        parse_mode="HTML")
    try:
        await context.bot.send_message(
            chat_id=target,
            text=(f"🎉 <b>Premium activo</b>\n"
                  f"📅 {nueva.strftime('%d/%m/%Y %H:%M')}\n\n"
                  f"/start"),
            parse_mode="HTML")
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
        await update.message.reply_text(f"✅ {code(target)} eliminado.", parse_mode="HTML")
    else:
        await update.message.reply_text("⚠️ No existía.")


async def cmd_listusers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    rows = listar_usuarios()
    if not rows:
        await update.message.reply_text("Sin usuarios.")
        return
    txt = f"👥 <b>{len(rows)} usuarios:</b>\n\n"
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
        txt += f"{marca} {code(uid)} {est} {exp}\n"
        if len(txt) > 3500:
            await update.message.reply_text(txt, parse_mode="HTML")
            txt = ""
    if txt:
        await update.message.reply_text(txt, parse_mode="HTML")


async def cmd_pendientes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    rows = listar_pagos_pendientes()
    if not rows:
        await update.message.reply_text("✅ Sin pendientes.")
        return
    txt = f"⏳ <b>{len(rows)} pendientes:</b>\n\n"
    for pid, uid, un, monto, cr in rows:
        txt += f"• <b>#{pid}</b> @{esc(un or '?')} ({code(uid)}) {monto} CUP\n  /aprobar {pid}\n\n"
    await update.message.reply_text(txt, parse_mode="HTML")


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
    await update.message.reply_text(f"✅ {code(uid)}\n📅 {fecha.strftime('%d/%m/%Y')}",
                                     parse_mode="HTML")
    try:
        await context.bot.send_message(
            chat_id=uid,
            text=f"🎉 <b>PAGO APROBADO</b>\n📅 {fecha.strftime('%d/%m/%Y %H:%M')}\n\n/start",
            parse_mode="HTML")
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
            await context.bot.send_message(
                chat_id=uid,
                text="❌ <b>Pago rechazado</b>\nUsa /premium para reintentar.",
                parse_mode="HTML")
        except Exception:
            pass


async def cmd_modotest(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    if context.args:
        arg = context.args[0].lower()
        if arg in ("off", "0", "no", "false"):
            set_admin_config("modo_test", "off")
            _invalidar_auth(ADMIN_ID)
            await update.message.reply_text(
                "✅ <b>Modo test DESACTIVADO</b>\n\n"
                "Vuelves a ser admin. Usa /start.",
                parse_mode="HTML")
            return
        if arg in ("on", "1", "si", "sí", "true"):
            set_admin_config("modo_test", "on")
            _invalidar_auth(ADMIN_ID)
            await update.message.reply_text(
                "🧪 <b>Modo test ACTIVADO</b>\n\n"
                "Usa /start para ver la pantalla premium como usuario común.\n"
                "Para salir: /modotest off",
                parse_mode="HTML")
            return

    actual = "on" if modo_test_activo() else "off"
    texto = (
        f"🧪 <b>MODO TEST</b>\n\n"
        f"Estado: <b>{'ACTIVADO' if actual == 'on' else 'DESACTIVADO'}</b>\n\n"
        f"Cuando está activado, eres tratado como un usuario común SIN suscripción. "
        f"Los comandos de admin siguen funcionando.\n\n"
        f"💡 <b>Escapes rápidos:</b>\n"
        f"  <code>/modotest off</code> — salir del modo test\n"
        f"  <code>/modotest on</code> — entrar al modo test\n\n"
        f"O usa el botón:"
    )
    kb = [[InlineKeyboardButton(
        f"{'🔴 Desactivar' if actual == 'on' else '🟢 Activar'} modo test",
        callback_data="modotest:toggle")]]
    await update.message.reply_text(texto, parse_mode="HTML",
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
        await q.edit_message_text(
            "🧪 <b>Modo TEST activado</b>\n\n"
            "/start para probar como usuario.\n"
            "Para salir: /modotest off",
            parse_mode="HTML")
    else:
        await q.edit_message_text(
            "✅ <b>Modo TEST desactivado</b>\n\n"
            "Vuelves a ser admin.",
            parse_mode="HTML")


async def cmd_dbinfo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM usuarios_autorizados"); u = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM predicciones"); p = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM pagos WHERE estado='pendiente'"); pend = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM cache"); c = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM usuarios_aceptaron_terminos"); tyc = cur.fetchone()[0]
        modo = "🟢 ON" if modo_test_activo() else "🔴 OFF"
        await update.message.reply_text(
            f"💾 <b>DB</b>\n"
            f"👥 {u} · 📊 {p}\n"
            f"⏳ {pend} pend · 💾 {c} cache\n"
            f"📜 {tyc} T&C aceptados\n"
            f"🧪 {modo}",
            parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ {esc(str(e))}", parse_mode="HTML")


async def cmd_statsgeneral(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT 
                    COUNT(*) FILTER (WHERE estado = 'acierto'),
                    COUNT(*) FILTER (WHERE estado = 'fallo'),
                    COUNT(*) FILTER (WHERE estado = 'pendiente'),
                    COUNT(*) FILTER (WHERE estado IN ('acierto', 'fallo'))
                FROM predicciones
            """)
            aciertos, fallos, pend, total = cur.fetchone() or (0, 0, 0, 0)
            cur.execute("""
                SELECT user_id, username,
                       COUNT(*) FILTER (WHERE estado = 'acierto') AS ok,
                       COUNT(*) FILTER (WHERE estado = 'fallo') AS ko
                FROM predicciones
                WHERE estado IN ('acierto', 'fallo')
                GROUP BY user_id, username
                ORDER BY ok DESC LIMIT 10
            """)
            top_users = cur.fetchall()
            cur.execute("""
                SELECT mercado,
                       COUNT(*) FILTER (WHERE estado = 'acierto') AS ok,
                       COUNT(*) FILTER (WHERE estado = 'fallo') AS ko
                FROM predicciones
                WHERE estado IN ('acierto', 'fallo') AND mercado IS NOT NULL
                GROUP BY mercado ORDER BY (ok + ko) DESC
            """)
            por_mercado = cur.fetchall()
    except Exception as e:
        await update.message.reply_text(f"❌ {esc(str(e))}", parse_mode="HTML")
        return

    pct = (aciertos / total * 100) if total else 0
    txt = (
        f"📊 <b>ESTADÍSTICAS GENERALES</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Aciertos: <b>{aciertos}</b>\n"
        f"❌ Fallos: <b>{fallos}</b>\n"
        f"⏳ Pendientes: <b>{pend}</b>\n"
        f"📈 Efectividad: <b>{pct:.1f}%</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
    )
    if por_mercado:
        txt += "📋 <b>Por mercado:</b>\n"
        for m, ok, ko in por_mercado:
            t = ok + ko
            p = (ok / t * 100) if t else 0
            txt += f"  • {esc(m)}: {ok}✅ / {ko}❌ ({p:.0f}%)\n"
        txt += "\n"
    if top_users:
        txt += "🏆 <b>Top usuarios:</b>\n"
        for i, (uid, un, ok, ko) in enumerate(top_users, 1):
            t = ok + ko
            p = (ok / t * 100) if t else 0
            un_esc = esc(un or f"user_{uid}")
            txt += f"  {i}. @{un_esc}: {ok}✅/{ko}❌ ({p:.0f}%)\n"
    if len(txt) > 4000:
        txt = txt[:3950] + "…"
    await update.message.reply_text(txt, parse_mode="HTML")


async def cmd_verificar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    await update.message.reply_text("🔍 Ejecutando verificación manual...")
    try:
        await job_verificar_predicciones(context)
        await update.message.reply_text("✅ Verificación completada.")
    except Exception as e:
        await update.message.reply_text(f"❌ {esc(str(e))}", parse_mode="HTML")


async def cmd_limpiar_premium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    limite = datetime.now() + timedelta(days=365)
    anomalos = []
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT user_id, username, premium_hasta
                FROM usuarios_autorizados
                WHERE premium_hasta IS NOT NULL AND user_id != %s
            """, (ADMIN_ID,))
            for uid, un, ph in cur.fetchall():
                try:
                    f = datetime.fromisoformat(ph)
                    if f > limite:
                        dias = (f - datetime.now()).days
                        anomalos.append((uid, un, dias))
                except Exception:
                    pass
    except Exception as e:
        await update.message.reply_text(f"❌ {esc(str(e))}", parse_mode="HTML")
        return

    if not anomalos:
        await update.message.reply_text(
            "✅ <b>No hay usuarios con premium anormal.</b>",
            parse_mode="HTML")
        return

    txt = f"⚠️ <b>{len(anomalos)} usuarios con premium &gt;365 días:</b>\n\n"
    for uid, un, dias in anomalos[:20]:
        txt += f"• {code(uid)} @{esc(un or '?')} — <b>{dias} días</b>\n"
    if len(anomalos) > 20:
        txt += f"\n<i>...y {len(anomalos) - 20} más</i>\n"
    txt += "\n¿Resetearlos todos a <b>expirados</b>?"

    kb = [[
        InlineKeyboardButton("✅ Sí, resetear todos", callback_data="limpiar:confirmar"),
        InlineKeyboardButton("❌ Cancelar", callback_data="limpiar:cancelar"),
    ]]
    await update.message.reply_text(txt, parse_mode="HTML",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def limpiar_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q.from_user.id != ADMIN_ID:
        await q.answer("⛔ Solo admin", show_alert=True)
        return
    await q.answer()
    if q.data.endswith(":cancelar"):
        await q.edit_message_text("❌ Cancelado.")
        return
    limite = datetime.now() + timedelta(days=365)
    ahora = datetime.now().isoformat()
    reseteados = 0
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT user_id, premium_hasta FROM usuarios_autorizados
                WHERE premium_hasta IS NOT NULL AND user_id != %s
            """, (ADMIN_ID,))
            to_reset = []
            for uid, ph in cur.fetchall():
                try:
                    if datetime.fromisoformat(ph) > limite:
                        to_reset.append(uid)
                except Exception:
                    pass
            for uid in to_reset:
                cur.execute("""
                    UPDATE usuarios_autorizados SET premium_hasta = %s
                    WHERE user_id = %s
                """, (ahora, uid))
                reseteados += 1
    except Exception as e:
        await q.edit_message_text(f"❌ {esc(str(e))}", parse_mode="HTML")
        return
    _invalidar_auth()
    await q.edit_message_text(
        f"✅ <b>{reseteados} usuarios reseteados a expirados</b>",
        parse_mode="HTML")


# ============================================================================
# LIGA → MATCH → ANÁLISIS → REGISTRAR APUESTA
# ============================================================================
async def liga_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cid = q.data.split(":")[1]
    st(q.from_user.id)["liga"] = cid
    await q.edit_message_text(f"⏳ Buscando partidos de {esc(COMPETICIONES[cid])}...",
                                parse_mode="HTML")
    try:
        partidos, origen = await asyncio.to_thread(get_partidos_por_jornada, cid, 10)
    except Exception as e:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")]]
        await q.edit_message_text(f"❌ {esc(str(e))}", parse_mode="HTML",
                                    reply_markup=InlineKeyboardMarkup(kb))
        return
    if not partidos:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")]]
        await q.edit_message_text(f"Sin partidos ({esc(origen)}).",
                                    parse_mode="HTML",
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
    await q.edit_message_text(f"⚽ <b>{esc(origen)}</b> — {esc(COMPETICIONES[cid])}",
                                parse_mode="HTML",
                                reply_markup=InlineKeyboardMarkup(kb))


async def match_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    match_id = int(q.data.split(":")[1])
    cid = st(q.from_user.id).get("liga")

    await q.edit_message_text("⏳ Analizando partido (~10s)...", parse_mode="HTML")

    try:
        match = await asyncio.to_thread(_get_match, match_id)
        if not match:
            raise Exception("Partido no encontrado")
    except Exception as e:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")]]
        await q.edit_message_text(f"❌ {esc(str(e))}", parse_mode="HTML",
                                    reply_markup=InlineKeyboardMarkup(kb))
        return

    info = {
        "match_id": match_id,
        "home_id": match['homeTeam']['id'],
        "away_id": match['awayTeam']['id'],
        "home": match['homeTeam'].get('name') or match['homeTeam'].get('shortName', '?'),
        "away": match['awayTeam'].get('name') or match['awayTeam'].get('shortName', '?'),
        "fecha": match['utcDate'][:16].replace("T", " "),
        "liga": cid,
        "liga_nombre": COMPETICIONES.get(cid, "?"),
        "status": match.get('status', ''),
    }
    st(q.from_user.id)["info"] = info

    try:
        prob = await asyncio.to_thread(_predecir, info)
    except Exception as e:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")]]
        await q.edit_message_text(
            f"❌ <b>No se pudo analizar</b>\n\n{code(esc(str(e)))}",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
        return
    st(q.from_user.id)["prob"] = prob

    if info['status'] == 'FINISHED':
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")]]
        await q.edit_message_text(
            "⚠️ <b>Este partido ya terminó.</b>\nNo se puede analizar para apostar.",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
        return

    try:
        png = await asyncio.to_thread(generar_png_analisis, info, prob)
    except Exception as e:
        await q.edit_message_text(
            f"⚠️ Análisis generado pero PNG falló: {esc(str(e))}",
            parse_mode="HTML")
        return

    maxp = max(prob['1'], prob['X'], prob['2'])
    if maxp == prob['1']:
        pred = f"🏠 {info['home']}"
    elif maxp == prob['2']:
        pred = f"✈️ {info['away']}"
    else:
        pred = "🤝 Empate"
    conf = "ALTA" if maxp > 50 else ("MEDIA" if maxp > 40 else "BAJA")

    texto = (
        f"🏆 <b>{esc(info['home'])} vs {esc(info['away'])}</b>\n"
        f"📅 {esc(info['fecha'])} · {esc(info['liga_nombre'])}\n\n"
        f"🔮 <b>Predicción:</b> {esc(pred)} ({maxp:.1f}%)\n"
        f"🎯 <b>Confianza:</b> {conf}\n\n"
        f"⚽ Goles esperados: <b>{prob['goles_total_medio']:.2f}</b>\n"
        f"📈 Over 2.5: {prob['over_25']:.0f}%  ·  🤝 Ambos marcan: {prob['ambos_marcan']:.0f}%\n\n"
        f"💡 ¿Realizaste una apuesta en tu casa de apuestas?\n"
        f"Regístrala y te aviso cuando termine el partido."
    )

    kb = [
        [InlineKeyboardButton("💰 Registrar mi apuesta", callback_data="reg:apuesta")],
        [InlineKeyboardButton("⚽ Otro partido", callback_data="menu:predecir"),
         InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]

    await context.bot.send_photo(
        chat_id=q.from_user.id, photo=png, caption=texto,
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

    try:
        await q.delete_message()
    except Exception:
        pass


async def registrar_apuesta_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    info = st(q.from_user.id).get("info")
    prob = st(q.from_user.id).get("prob")
    if not info or not prob:
        await q.edit_message_caption(
            caption="❌ Sesión expirada. Usa /start",
            parse_mode="HTML")
        return

    texto = (
        f"💰 <b>Registrar apuesta</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🏆 <b>{esc(info['home'])} vs {esc(info['away'])}</b>\n\n"
        f"⚠️ <b>Importante — lee antes de continuar:</b>\n\n"
        f"• Las cuotas que verás son un <b>cálculo aproximado</b> "
        f"del bot basado en probabilidades Montecarlo.\n\n"
        f"• Son cuotas de <b>Full Match (partido completo, 90 minutos)</b>.\n\n"
        f"• <b>No son cuotas oficiales</b> de ninguna casa de apuestas. "
        f"Pueden variar según la casa donde juegues.\n\n"
        f"• Al registrar tu apuesta, el bot la verificará automáticamente "
        f"cuando termine el partido.\n\n"
        f"• <b>No somos una casa de apuestas.</b> Juega con conciencia.\n\n"
        f"👉 <b>Elige el mercado en el que apostaste:</b>"
    )

    kb = []
    for mkey, mcfg in MERCADOS.items():
        kb.append([InlineKeyboardButton(mcfg['titulo'], callback_data=f"mkt:{mkey}")])
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")])

    try:
        await q.edit_message_caption(
            caption=texto, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb))
    except Exception:
        await context.bot.send_message(
            chat_id=q.from_user.id, text=texto, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb))


async def mkt_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    mkey = q.data.split(":")[1]
    info = st(q.from_user.id).get("info")
    prob = st(q.from_user.id).get("prob")
    if not info or not prob:
        await q.edit_message_caption(
            caption="❌ Sesión expirada. Usa /start",
            parse_mode="HTML")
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
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="reg:apuesta")])

    texto = (
        f"📊 <b>{esc(cfg['titulo'])}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🏆 {esc(info['home'])} vs {esc(info['away'])}\n\n"
        f"<i>Cuotas aproximadas · Full Match (90 min)\n"
        f"Pueden variar según tu casa de apuestas</i>\n\n"
        f"<b>Selecciona la opción que jugaste:</b>"
    )

    try:
        await q.edit_message_caption(
            caption=texto, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb))
    except Exception:
        await context.bot.send_message(
            chat_id=q.from_user.id, text=texto, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb))


async def sel_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer("✅ Apuesta registrada")
    parts = q.data.split(":")
    if len(parts) != 3:
        return
    mkey, skey = parts[1], parts[2]
    info = st(q.from_user.id).get("info")
    prob = st(q.from_user.id).get("prob")
    if not info or not prob:
        await q.edit_message_caption(
            caption="❌ Sesión expirada. Usa /start", parse_mode="HTML")
        return
    cfg = MERCADOS.get(mkey)
    if not cfg:
        return

    p_sel = prob_de_seleccion(mkey, skey, prob)
    cuota = prob_a_cuota(p_sel)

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
        "mercado": mkey,
        "seleccion": skey,
        "cuota": cuota,
        "prob_seleccion": p_sel,
    })

    op_label = skey
    for k, t, _ in cfg['opciones']:
        if k == skey:
            op_label = t
            break

    texto = (
        f"✅ <b>Apuesta registrada</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🏆 <b>{esc(info['home'])} vs {esc(info['away'])}</b>\n"
        f"📅 {esc(info['fecha'])}\n\n"
        f"📊 <b>{esc(cfg['titulo'])}</b>\n"
        f"👉 {esc(op_label)}\n"
        f"💰 Cuota (aprox.): <b>{cuota}</b>\n"
        f"📈 Probabilidad: <b>{p_sel:.1f}%</b>\n\n"
        f"🆔 Apuesta #{pred_id}\n\n"
        f"<i>⚠️ Cuota aproximada · Full Match (90 min)\n"
        f"Puede variar según tu casa.</i>\n\n"
        f"Te aviso automáticamente cuando termine el partido."
    )

    kb = [
        [InlineKeyboardButton("⚽ Otra apuesta", callback_data="menu:predecir"),
         InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]

    try:
        await q.edit_message_caption(
            caption=texto, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb))
    except Exception:
        await context.bot.send_message(
            chat_id=q.from_user.id, text=texto, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb))

    if GRUPO_ID:
        try:
            un = esc(q.from_user.username or q.from_user.first_name or "usuario")
            await context.bot.send_message(
                chat_id=GRUPO_ID,
                text=(f"🆕 <b>Nueva apuesta registrada</b>\n"
                      f"👤 @{un}\n\n"
                      f"🏆 {esc(info['home'])} vs {esc(info['away'])}\n"
                      f"📊 {esc(cfg['titulo'])} → {esc(op_label)}\n"
                      f"💰 Cuota (aprox.): <b>{cuota}</b>"),
                parse_mode="HTML")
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
        kb = [[InlineKeyboardButton("⚽ Analizar", callback_data="menu:predecir")],
              [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]
        await q.edit_message_text("📋 <b>Sin apuestas registradas aún.</b>",
                                    parse_mode="HTML",
                                    reply_markup=InlineKeyboardMarkup(kb))
        return
    txt = "📋 <b>Tus últimas apuestas:</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for r in rows:
        pid, local, away, fecha, mkey, skey, cuota, psel, estado, liga_nombre = r
        emoji = {"pendiente": "⏳", "acierto": "✅", "fallo": "❌"}.get(estado, "❓")
        cfg = MERCADOS.get(mkey, {})
        op_label = skey
        for k, t, _ in cfg.get('opciones', []):
            if k == skey:
                op_label = t
                break
        txt += (f"\n{emoji} <b>#{pid}</b> — {esc(local)} vs {esc(away)}\n"
                f"     {esc(cfg.get('corto', mkey))}: {esc(op_label)} @ {cuota}\n"
                f"     {esc(fecha)} · {esc(liga_nombre)}\n")
    kb = [
        [InlineKeyboardButton("⚽ Nueva", callback_data="menu:predecir"),
         InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await q.edit_message_text(txt, parse_mode="HTML",
                               reply_markup=InlineKeyboardMarkup(kb))


async def mostrar_resumen(q):
    a, f, p = resumen_user(q.from_user.id)
    total = a + f
    pct = (a / total * 100) if total else 0
    txt = (
        f"📈 <b>TU RESUMEN</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"✅ Aciertos: <b>{a}</b>\n"
        f"❌ Fallos: <b>{f}</b>\n"
        f"⏳ Pendientes: <b>{p}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Efectividad: <b>{pct:.1f}%</b> ({total})"
    )
    kb = [
        [InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds")],
        [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await q.edit_message_text(txt, parse_mode="HTML",
                               reply_markup=InlineKeyboardMarkup(kb))


async def cmd_mispreds(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = predicciones_user(update.effective_user.id, 10)
    if not rows:
        await update.message.reply_text("📋 Sin apuestas. /start")
        return
    txt = "📋 <b>Tus últimas apuestas:</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for r in rows:
        pid, local, away, fecha, mkey, skey, cuota, psel, estado, liga_nombre = r
        emoji = {"pendiente": "⏳", "acierto": "✅", "fallo": "❌"}.get(estado, "❓")
        cfg = MERCADOS.get(mkey, {})
        op_label = skey
        for k, t, _ in cfg.get('opciones', []):
            if k == skey:
                op_label = t
                break
        txt += f"\n{emoji} <b>#{pid}</b> {esc(local)} vs {esc(away)}\n  {esc(op_label)} @ {cuota}\n"
    await update.message.reply_text(txt, parse_mode="HTML")


async def cmd_resumen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    a, f, p = resumen_user(update.effective_user.id)
    total = a + f
    pct = (a / total * 100) if total else 0
    await update.message.reply_text(
        f"📈 <b>Resumen</b>\n✅ {a} · ❌ {f} · ⏳ {p}\n🎯 {pct:.1f}%",
        parse_mode="HTML")


# ============================================================================
# OTROS
# ============================================================================
async def cmd_ligas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = [[InlineKeyboardButton(n, callback_data=f"liga:{cid}")]
          for cid, n in COMPETICIONES.items()]
    kb.append([InlineKeyboardButton("🏠 Menú", callback_data="menu:main")])
    await update.message.reply_text("🏆 <b>Elige torneo</b>", parse_mode="HTML",
                                     reply_markup=InlineKeyboardMarkup(kb))


async def cmd_ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ <b>COMANDOS</b>\n"
        "/start /menu — Menú\n"
        "/ligas — Torneos\n"
        "/mispredicciones — Apuestas\n"
        "/resumen — Historial\n"
        "/premium — Pagar\n"
        "/mipremium — Tu estado\n"
        "/whoami — Tu ID\n"
        "/terminos — Términos y condiciones\n\n"
        "👑 <b>Admin:</b> /statsgeneral /verificar /limpiar_premium /modotest /dbinfo\n"
        "🧪 <b>Modo test:</b> /modotest on | /modotest off",
        parse_mode="HTML")


async def cmd_about(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🏆 <b>ANALIZADOR DE APUESTAS PRO</b>\n\n"
        "📊 Montecarlo 20,000 sims\n"
        "💰 Cuotas aproximadas tipo casa\n"
        "✅ Verificación automática\n"
        "🌐 Football-Data.org\n\n"
        f"💵 {PRECIO_CUP} CUP / {DIAS_SUSCRIPCION} días\n\n"
        "⚠️ No somos una casa de apuestas. Juega con conciencia.",
        parse_mode="HTML")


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
    modo = ""
    if ADMIN_ID and u.id == ADMIN_ID and modo_test_activo():
        modo = "\n🧪 Modo test: ACTIVADO"
    tyc = "✅ Aceptados" if ha_aceptado_terminos(u.id) else "❌ Pendientes"
    username = esc(u.username or "sin username")
    await update.message.reply_text(
        f"👤 <b>Tu información</b>\n\n"
        f"🆔 ID: {code(u.id)}\n"
        f"📛 @{username}\n"
        f"🔑 Estado: {info}{modo}\n"
        f"📜 Términos: {tyc}",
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
    log(f"📜 Términos y Condiciones activados")

    app = Application.builder().token(TELEGRAM_TOKEN).build()

    app.add_handler(MessageHandler(filters.ALL, auth_middleware), group=-1)
    app.add_handler(CallbackQueryHandler(auth_middleware), group=-1)

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("menu", cmd_start))
    app.add_handler(CommandHandler("terminos", cmd_terminos))
    app.add_handler(CommandHandler("ligas", cmd_ligas))
    app.add_handler(CommandHandler("mispredicciones", cmd_mispreds))
    app.add_handler(CommandHandler("resumen", cmd_resumen))
    app.add_handler(CommandHandler("premium", cmd_premium))
    app.add_handler(CommandHandler("mipremium", cmd_mipremium))
    app.add_handler(CommandHandler("whoami", cmd_whoami))
    app.add_handler(CommandHandler("ayuda", cmd_ayuda))
    app.add_handler(CommandHandler("about", cmd_about))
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
    app.add_handler(CommandHandler("limpiar_premium", cmd_limpiar_premium))

    app.add_handler(MessageHandler(filters.PHOTO, foto_handler))

    app.add_handler(CallbackQueryHandler(tyc_cb, pattern="^tyc:"))
    app.add_handler(CallbackQueryHandler(menu_cb, pattern="^menu:"))
    app.add_handler(CallbackQueryHandler(premium_cb, pattern="^premium:"))
    app.add_handler(CallbackQueryHandler(pago_cb, pattern="^pago:"))
    app.add_handler(CallbackQueryHandler(modotest_cb, pattern="^modotest:"))
    app.add_handler(CallbackQueryHandler(limpiar_cb, pattern="^limpiar:"))
    app.add_handler(CallbackQueryHandler(liga_cb, pattern="^liga:"))
    app.add_handler(CallbackQueryHandler(match_cb, pattern="^match:"))
    app.add_handler(CallbackQueryHandler(registrar_apuesta_cb, pattern="^reg:apuesta$"))
    app.add_handler(CallbackQueryHandler(mkt_cb, pattern="^mkt:"))
    app.add_handler(CallbackQueryHandler(sel_cb, pattern="^sel:"))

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
