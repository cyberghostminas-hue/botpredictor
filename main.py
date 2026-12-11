#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🏆 MaxStats — Tu analista de confianza
"""

import os, asyncio, time, json, math, threading
from io import BytesIO
from datetime import datetime, date, timedelta
from contextlib import contextmanager
import numpy as np
import requests
import psycopg2
from psycopg2 import pool
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler,
                            MessageHandler, ContextTypes, ApplicationHandlerStop, filters)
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
CUOTA_MIN, CUOTA_MAX = 1.01, 100.0
RHO_DC = -0.13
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
    "2003": "🇳🇱 Eredivisie",
    "2017": "🇵🇹 Primeira Liga",
    "2016": "🏴 Championship",
    "2013": "🇧🇷 Série A",
    "2001": "🏆 Champions League",
    "2146": "🏆 Europa League",
    "2133": "🏆 Conference League",
    "2018": "🇦🇷 Primera División",
    "2152": "🇺🇸 MLS",
    "2000": "🌍 FIFA World Cup",
}

TTL_FIXTURES = 1800
TTL_TEAM_MATCHES = 7200
TTL_STANDINGS = 7200
TTL_H2H = 86400
TTL_ESTADO_PARTIDO = 30

COMANDOS_LIBRES = ("/start", "/premium", "/mipremium", "/pagar",
                    "/ayuda", "/about", "/whoami", "/menu", "/terminos", "/aceptar",
                    "/misapuestas")
COMANDOS_ADMIN = ("/adduser", "/removeuser", "/listusers", "/pendientes",
                   "/aprobar", "/rechazar", "/modotest", "/dbinfo", "/resetpagos",
                   "/statsgeneral", "/verificar", "/limpiar_premium")
CALLBACKS_LIBRES = ("premium:", "tyc:")
CALLBACKS_ADMIN = ("modotest:", "limpiar:", "pago:")

_last_call = 0.0
_pool = None

def log(msg): print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")
def esc(t):
    if t is None: return ""
    return str(t).replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
def code(t): return f"<code>{t}</code>"

def poisson_pmf(k, lam):
    if lam <= 0: return 1.0 if k == 0 else 0.0
    return math.exp(-lam) * (lam ** k) / math.factorial(k)

# ============================================================================
# AJUSTE DE HORA: -4h
# ============================================================================
def ajustar_fecha_mostrar(utc_iso):
    try:
        s = utc_iso.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        dt_ajustado = dt - timedelta(hours=4)
        return dt_ajustado.strftime("%d/%m %H:%M")
    except Exception:
        try: return utc_iso[:16].replace("T", " ")
        except: return "?"

def ajustar_fecha_iso(utc_iso):
    try:
        s = utc_iso.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        dt_ajustado = dt - timedelta(hours=4)
        return dt_ajustado.strftime("%H:%M")
    except Exception:
        try: return utc_iso[11:16]
        except: return "?"

# ============================================================================
# TÉRMINOS
# ============================================================================
TEXTO_TERMINOS = (
    "👋 Hola, soy <b>Max</b>, tu analista de confianza en <b>MaxStats</b>.\n\n"
    "Antes de empezar a trabajar juntos, necesito que leas y aceptes lo siguiente. "
    "Es importante que sepas cómo trabajo y qué puedes esperar de mí:\n\n"
    "📊 <b>1. Cómo trabajo</b>\n"
    "Soy un analista estadístico. Proceso datos históricos, forma reciente, "
    "posición en tabla, H2H, splits local/visitante y goles al medio tiempo "
    "con un modelo Dixon-Coles. Mi trabajo es darte probabilidades lo más "
    "cercanas posible a la realidad.\n\n"
    "⚠️ <b>2. No soy infalible</b>\n"
    "Ningún sistema, por complejo que sea, garantiza aciertos. Yo busco "
    "<b>acercarme a la realidad</b>, pero el deporte tiene azar. No te prometo "
    "ganancias, no te aseguro resultados. Soy una herramienta, no una bola de cristal.\n\n"
    "💰 <b>3. No me comprometo con tus apuestas</b>\n"
    "Yo no soy una casa de apuestas. <b>No participo</b> en tus apuestas, no "
    "cobro comisiones por ganancias ni asumo pérdidas. Tú decides qué hacer "
    "con mi análisis. Yo solo cobro por el acceso a mi trabajo.\n\n"
    "🎲 <b>4. Juega con conciencia</b>\n"
    "Las apuestas implican riesgo real. Apuesta solo lo que puedas permitirte "
    "perder. Si el juego afecta tu vida, busca ayuda profesional. Yo estoy "
    "aquí para ayudarte a analizar, no para fomentar el juego compulsivo.\n\n"
    "📈 <b>5. Cuotas aproximadas</b>\n"
    "Las cuotas que te doy son <b>cálculos aproximados</b> de mi modelo. No son "
    "oficiales de ninguna casa. Pueden variar según la casa, el mercado y el "
    "momento. Son Full Match (90 minutos).\n\n"
    "🔒 <b>6. Tu responsabilidad</b>\n"
    "Al aceptar, me confirmas que eres mayor de edad, que asumes total "
    "responsabilidad por tus decisiones y que verificarás las cuotas en tu "
    "casa antes de apostar.\n\n"
    "⚖️ <b>7. Mi limitación</b>\n"
    "No me hago responsable por pérdidas económicas, decisiones tomadas "
    "basadas en mi análisis, ni errores técnicos del sistema.\n\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "✅ Si estás de acuerdo, pulsa el botón y empecemos a trabajar juntos."
)

# ============================================================================
# MERCADOS
# ============================================================================
MERCADOS = {
    '1X2': {'titulo': '⚽ Resultado final (1X2)', 'corto': '1X2',
        'opciones': [('LOCAL','🏠 Local',lambda m:m['1']), ('EMPATE','🤝 Empate',lambda m:m['X']), ('VISITANTE','✈️ Visitante',lambda m:m['2'])]},
    '1X2_HT': {'titulo': '⏱ 1X2 Medio Tiempo', 'corto': '1X2 HT',
        'opciones': [('LOCAL','🏠 Local HT',lambda m:m['ht_1']), ('EMPATE','🤝 Empate HT',lambda m:m['ht_X']), ('VISITANTE','✈️ Visitante HT',lambda m:m['ht_2'])]},
    'DOBLE': {'titulo': '🔀 Doble oportunidad', 'corto': 'Doble',
        'opciones': [('1X','1X',lambda m:m['1']+m['X']), ('12','12',lambda m:m['1']+m['2']), ('X2','X2',lambda m:m['X']+m['2'])]},
    'BTTS': {'titulo': '🥅 Ambos equipos marcan', 'corto': 'BTTS',
        'opciones': [('SI','✅ Sí',lambda m:m['ambos_marcan']), ('NO','❌ No',lambda m:100-m['ambos_marcan'])]},
    'GOLES_05': {'titulo': '⚽ Goles FT: Over/Under 0.5', 'corto': 'O/U 0.5',
        'opciones': [('OVER','⬆️ Over 0.5',lambda m:m['over_05']), ('UNDER','⬇️ Under 0.5',lambda m:m['under_05'])]},
    'GOLES_15': {'titulo': '⚽ Goles FT: Over/Under 1.5', 'corto': 'O/U 1.5',
        'opciones': [('OVER','⬆️ Over 1.5',lambda m:m['over_15']), ('UNDER','⬇️ Under 1.5',lambda m:m['under_15'])]},
    'GOLES_25': {'titulo': '⚽ Goles FT: Over/Under 2.5', 'corto': 'O/U 2.5',
        'opciones': [('OVER','⬆️ Over 2.5',lambda m:m['over_25']), ('UNDER','⬇️ Under 2.5',lambda m:m['under_25'])]},
    'GOLES_35': {'titulo': '⚽ Goles FT: Over/Under 3.5', 'corto': 'O/U 3.5',
        'opciones': [('OVER','⬆️ Over 3.5',lambda m:m['over_35']), ('UNDER','⬇️ Under 3.5',lambda m:m['under_35'])]},
    'GOLES_HT_05': {'titulo': '⏰ Goles HT: Over/Under 0.5', 'corto': 'O/U HT 0.5',
        'opciones': [('OVER','⬆️ Over 0.5 HT',lambda m:m['ht_over_05']), ('UNDER','⬇️ Under 0.5 HT',lambda m:m['ht_under_05'])]},
    'GOLES_HT_15': {'titulo': '⏰ Goles HT: Over/Under 1.5', 'corto': 'O/U HT 1.5',
        'opciones': [('OVER','⬆️ Over 1.5 HT',lambda m:m['ht_over_15']), ('UNDER','⬇️ Under 1.5 HT',lambda m:m['ht_under_15'])]},
    'WIN_NIL': {'titulo': '🚫 Ganador a cero', 'corto': 'Win Nil',
        'opciones': [('LOCAL','🏠 Local a cero',lambda m:m['win_nil_local']), ('VISITANTE','✈️ Visitante a cero',lambda m:m['win_nil_visitante'])]},
    'DNB': {'titulo': '💰 Draw No Bet', 'corto': 'DNB',
        'opciones': [('LOCAL','🏠 Local',lambda m:m['dnb_local']), ('VISITANTE','✈️ Visitante',lambda m:m['dnb_visitante'])]},
    'AH_L_M1': {'titulo': '⚖️ Hándicap Local -1', 'corto': 'AH L-1',
        'opciones': [('SI','Local gana por 2+',lambda m:m['ah_l_menos1']), ('NO','No',lambda m:100-m['ah_l_menos1'])]},
    'AH_V_M1': {'titulo': '⚖️ Hándicap Visitante -1', 'corto': 'AH V-1',
        'opciones': [('SI','Visitante gana por 2+',lambda m:m['ah_v_menos1']), ('NO','No',lambda m:100-m['ah_v_menos1'])]},
    'HTFT': {'titulo': '🔄 HT/FT (Mitad/Final)', 'corto': 'HT/FT',
        'opciones': [
            ('0-0','Local/Local',lambda m:m['htft'].get('0-0',0)),
            ('0-1','Local/Empate',lambda m:m['htft'].get('0-1',0)),
            ('0-2','Local/Visitante',lambda m:m['htft'].get('0-2',0)),
            ('1-0','Empate/Local',lambda m:m['htft'].get('1-0',0)),
            ('1-1','Empate/Empate',lambda m:m['htft'].get('1-1',0)),
            ('1-2','Empate/Visitante',lambda m:m['htft'].get('1-2',0)),
            ('2-0','Visitante/Local',lambda m:m['htft'].get('2-0',0)),
            ('2-1','Visitante/Empate',lambda m:m['htft'].get('2-1',0)),
            ('2-2','Visitante/Visitante',lambda m:m['htft'].get('2-2',0)),
        ]},
}

def prob_a_cuota(p):
    if p is None or p <= 0: return CUOTA_MAX
    if p >= 99: p = 99
    c = (100.0 / p) * (1 - MARGEN_CASA)
    return round(max(CUOTA_MIN, min(CUOTA_MAX, c)), 2)

def prob_de_seleccion(mkey, skey, m):
    cfg = MERCADOS.get(mkey)
    if not cfg: return 0.0
    for k, _, fn in cfg['opciones']:
        if k == skey:
            try: return float(fn(m))
            except Exception: return 0.0
    return 0.0

def verificar_seleccion(mercado, seleccion, ft_h, ft_a, ht_h, ht_a):
    ft_t = ft_h + ft_a; ht_t = ht_h + ht_a
    if mercado == '1X2':
        return (ft_h > ft_a) if seleccion=='LOCAL' else ((ft_h == ft_a) if seleccion=='EMPATE' else (ft_h < ft_a))
    if mercado == '1X2_HT':
        return (ht_h > ht_a) if seleccion=='LOCAL' else ((ht_h == ht_a) if seleccion=='EMPATE' else (ht_h < ht_a))
    if mercado == 'DOBLE':
        if seleccion == '1X': return ft_h >= ft_a
        if seleccion == '12': return ft_h != ft_a
        return ft_h <= ft_a
    if mercado == 'BTTS':
        ambos = ft_h > 0 and ft_a > 0
        return ambos if seleccion == 'SI' else (not ambos)
    if mercado == 'GOLES_05': return (ft_t > 0.5) if seleccion=='OVER' else (ft_t < 0.5)
    if mercado == 'GOLES_15': return (ft_t > 1.5) if seleccion=='OVER' else (ft_t < 1.5)
    if mercado == 'GOLES_25': return (ft_t > 2.5) if seleccion=='OVER' else (ft_t < 2.5)
    if mercado == 'GOLES_35': return (ft_t > 3.5) if seleccion=='OVER' else (ft_t < 3.5)
    if mercado == 'GOLES_HT_05': return (ht_t > 0.5) if seleccion=='OVER' else (ht_t < 0.5)
    if mercado == 'GOLES_HT_15': return (ht_t > 1.5) if seleccion=='OVER' else (ht_t < 1.5)
    if mercado == 'WIN_NIL':
        return (ft_h > 0 and ft_a == 0) if seleccion=='LOCAL' else (ft_a > 0 and ft_h == 0)
    if mercado == 'DNB':
        return (ft_h > ft_a) if seleccion=='LOCAL' else (ft_a > ft_h)
    if mercado == 'AH_L_M1': return ft_h - ft_a >= 2
    if mercado == 'AH_V_M1': return ft_a - ft_h >= 2
    if mercado == 'HTFT':
        hr = 0 if ht_h > ht_a else (1 if ht_h == ht_a else 2)
        fr = 0 if ft_h > ft_a else (1 if ft_h == ft_a else 2)
        return f'{hr}-{fr}' == seleccion
    return None

# ============================================================================
# POOL + DB
# ============================================================================
def init_pool():
    global _pool
    if not DATABASE_URL: raise Exception("❌ Falta DATABASE_URL")
    _pool = pool.SimpleConnectionPool(1, 10, dsn=DATABASE_URL)
    log("🔌 Pool Postgres listo")

@contextmanager
def get_conn():
    conn = _pool.getconn()
    try:
        yield conn; conn.commit()
    except Exception:
        conn.rollback(); raise
    finally:
        _pool.putconn(conn)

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
        "ALTER TABLE predicciones ADD COLUMN IF NOT EXISTS match_id INTEGER",
    ]:
        try:
            with get_conn() as c2: c2.cursor().execute(sql)
        except Exception as e: log(f"⚠️ Migración: {e}")
    log("✅ Tablas verificadas")

def init_usuarios_autorizados():
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM usuarios_autorizados")
        if cur.fetchone()[0] == 0 and ALLOWED_USERS_ENV:
            ahora = datetime.now(); exp = ahora.isoformat()
            for s in ALLOWED_USERS_ENV.split(","):
                s = s.strip()
                if not s: continue
                try:
                    cur.execute("""INSERT INTO usuarios_autorizados
                        (user_id, premium_hasta, added_by, added_at) VALUES (%s,%s,0,%s)
                        ON CONFLICT (user_id) DO NOTHING""",
                        (int(s), exp, ahora.isoformat()))
                except ValueError: pass
        if ADMIN_ID:
            ahora = datetime.now()
            cur.execute("""INSERT INTO usuarios_autorizados
                (user_id, premium_hasta, added_by, added_at) VALUES (%s,NULL,0,%s)
                ON CONFLICT (user_id) DO NOTHING""", (ADMIN_ID, ahora.isoformat()))

# ============================================================================
# TÉRMINOS ACEPTADOS
# ============================================================================
_TYC_CACHE, _TYC_LOCK = {}, threading.Lock()

def ha_aceptado_terminos(user_id):
    if ADMIN_ID and user_id == ADMIN_ID: return True
    with _TYC_LOCK:
        if user_id in _TYC_CACHE: return _TYC_CACHE[user_id]
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM usuarios_aceptaron_terminos WHERE user_id = %s", (user_id,))
        ok = cur.fetchone() is not None
    with _TYC_LOCK: _TYC_CACHE[user_id] = ok
    return ok

def registrar_aceptacion_terminos(user_id, username):
    with get_conn() as conn:
        conn.cursor().execute("""INSERT INTO usuarios_aceptaron_terminos
            (user_id, username, aceptado_en) VALUES (%s,%s,%s)
            ON CONFLICT (user_id) DO UPDATE SET aceptado_en = EXCLUDED.aceptado_en""",
            (user_id, username, datetime.now().isoformat()))
    with _TYC_LOCK: _TYC_CACHE[user_id] = True

# ============================================================================
# CONFIG + SUSCRIPCIÓN
# ============================================================================
def get_admin_config(key, default=None):
    with get_conn() as conn:
        cur = conn.cursor(); cur.execute("SELECT value FROM admin_config WHERE key=%s", (key,))
        row = cur.fetchone()
    return row[0] if row else default

def set_admin_config(key, value):
    with get_conn() as conn:
        conn.cursor().execute("""INSERT INTO admin_config (key,value) VALUES (%s,%s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""", (key, value))

def modo_test_activo(): return get_admin_config("modo_test", "off") == "on"

def toggle_modo_test():
    a = get_admin_config("modo_test", "off")
    n = "off" if a == "on" else "on"
    set_admin_config("modo_test", n); return n

_AUTH_CACHE, _AUTH_CACHE_TTL, _AUTH_LOCK = {}, 30, threading.Lock()

def _invalidar_auth(user_id=None):
    with _AUTH_LOCK:
        if user_id is None: _AUTH_CACHE.clear()
        else: _AUTH_CACHE.pop(user_id, None)

def estado_suscripcion(user_id):
    if ADMIN_ID and user_id == ADMIN_ID:
        return "expirado" if modo_test_activo() else "admin"
    now = time.time()
    with _AUTH_LOCK:
        c = _AUTH_CACHE.get(user_id)
        if c and now < c[1]: return c[0]
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT premium_hasta FROM usuarios_autorizados WHERE user_id=%s", (user_id,))
        row = cur.fetchone()
    if not row: e = "no_autorizado"
    elif not row[0]: e = "expirado"
    else:
        try: e = "activo" if datetime.fromisoformat(row[0]) > datetime.now() else "expirado"
        except: e = "expirado"
    with _AUTH_LOCK: _AUTH_CACHE[user_id] = (e, now + _AUTH_CACHE_TTL)
    return e

def obtener_premium_hasta(user_id):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT premium_hasta FROM usuarios_autorizados WHERE user_id=%s", (user_id,))
        row = cur.fetchone()
    if not row or not row[0]: return None
    try: return datetime.fromisoformat(row[0])
    except: return None

def texto_tiempo_restante(user_id):
    f = obtener_premium_hasta(user_id)
    if not f: return "sin suscripción"
    d = f - datetime.now()
    if d.total_seconds() <= 0: return "expirado"
    dias, h_rest = d.days, d.seconds // 3600
    mins = (d.seconds % 3600) // 60
    return f"{dias}d {h_rest}h" if dias > 0 else (f"{h_rest}h {mins}min" if h_rest > 0 else f"{mins}min")

def agregar_o_extender_usuario(user_id, dias, added_by, username=None, nombre=None):
    ahora = datetime.now()
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT premium_hasta FROM usuarios_autorizados WHERE user_id=%s", (user_id,))
        ex = cur.fetchone()
        base = ahora
        if ex and ex[0]:
            try: base = max(ahora, datetime.fromisoformat(ex[0]))
            except: base = ahora
        nueva = base + timedelta(days=dias)
        if ex:
            cur.execute("""UPDATE usuarios_autorizados SET premium_hasta=%s,
                username=COALESCE(%s,username) WHERE user_id=%s""",
                (nueva.isoformat(), username, user_id))
        else:
            cur.execute("""INSERT INTO usuarios_autorizados
                (user_id, username, nombre, premium_hasta, added_by, added_at)
                VALUES (%s,%s,%s,%s,%s,%s)""",
                (user_id, username, nombre, nueva.isoformat(), added_by, ahora.isoformat()))
    _invalidar_auth(user_id); return nueva

def quitar_usuario(user_id):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM usuarios_autorizados WHERE user_id=%s", (user_id,))
        f = cur.rowcount
    _invalidar_auth(user_id); return f > 0

def listar_usuarios():
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT user_id, username, nombre, premium_hasta, added_at
            FROM usuarios_autorizados ORDER BY added_at DESC""")
        return cur.fetchall()

# ============================================================================
# PAGOS
# ============================================================================
def registrar_pago(uid, un, fid, monto):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""INSERT INTO pagos (user_id,username,foto_file_id,monto,estado,creado_en)
            VALUES (%s,%s,%s,%s,'pendiente',%s) RETURNING id""",
            (uid, un, fid, monto, datetime.now().isoformat()))
        return cur.fetchone()[0]

def get_pago(pid):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id,user_id,username,foto_file_id,monto,estado,creado_en FROM pagos WHERE id=%s", (pid,))
        return cur.fetchone()

def aprobar_pago(pid, admin_id):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM pagos WHERE id=%s AND estado='pendiente'", (pid,))
        p = cur.fetchone()
        if not p: return None
        uid = p[0]
        cur.execute("""UPDATE pagos SET estado='aprobado', aprobado_por=%s, aprobado_en=%s
            WHERE id=%s""", (admin_id, datetime.now().isoformat(), pid))
    return uid, agregar_o_extender_usuario(uid, DIAS_SUSCRIPCION, admin_id)

def rechazar_pago(pid, admin_id, nota=""):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""UPDATE pagos SET estado='rechazado', aprobado_por=%s,
            aprobado_en=%s, nota=%s WHERE id=%s AND estado='pendiente'""",
            (admin_id, datetime.now().isoformat(), nota, pid))
        return cur.rowcount > 0

def listar_pagos_pendientes():
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT id,user_id,username,monto,creado_en FROM pagos
            WHERE estado='pendiente' ORDER BY creado_en ASC""")
        return cur.fetchall()

# ============================================================================
# CACHE + PREDICCIONES
# ============================================================================
def cache_get(key, ttl):
    with get_conn() as conn:
        cur = conn.cursor(); cur.execute("SELECT data,ts FROM cache WHERE key=%s", (key,))
        row = cur.fetchone()
    if not row: return None
    if time.time() - row[1] > ttl: return None
    return json.loads(row[0])

def cache_set(key, data):
    with get_conn() as conn:
        conn.cursor().execute("""INSERT INTO cache (key,data,ts) VALUES (%s,%s,%s)
            ON CONFLICT (key) DO UPDATE SET data=EXCLUDED.data, ts=EXCLUDED.ts""",
            (key, json.dumps(data), time.time()))

def guardar_prediccion(p):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""INSERT INTO predicciones (user_id,username,match_id,liga,liga_nombre,
            local,visitante,fecha,prob_local,prob_empate,prob_visitante,prob_over15,prob_over25,
            prob_over35,prob_ambos,xg_local,xg_visitante,goles_total,mercado,seleccion,cuota,
            prob_seleccion,creada_en,estado) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
            %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'pendiente') RETURNING id""",
            (p['user_id'], p.get('username'), p['match_id'], p['liga'], p['liga_nombre'],
             p['local'], p['visitante'], p['fecha'], p['prob_local'], p['prob_empate'],
             p['prob_visitante'], p.get('prob_over15'), p.get('prob_over25'),
             p.get('prob_over35'), p['prob_ambos'], p['xg_local'], p['xg_visitante'],
             p['goles_total'], p['mercado'], p['seleccion'], p['cuota'],
             p['prob_seleccion'], datetime.now().isoformat()))
        return cur.fetchone()[0]

def predicciones_user(user_id, limite=10):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT id,local,visitante,fecha,mercado,seleccion,cuota,
            prob_seleccion,estado,liga_nombre,match_id FROM predicciones WHERE user_id=%s
            ORDER BY id DESC LIMIT %s""", (user_id, limite))
        return cur.fetchall()

def resumen_user(user_id):
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT estado, COUNT(*) FROM predicciones
            WHERE user_id=%s AND estado IN ('acierto','fallo') GROUP BY estado""", (user_id,))
        r = dict(cur.fetchall())
        cur.execute("SELECT COUNT(*) FROM predicciones WHERE user_id=%s AND estado='pendiente'", (user_id,))
        pend = cur.fetchone()[0]
    return r.get('acierto',0), r.get('fallo',0), pend

# ============================================================================
# ESTADO DE PARTIDO EN VIVO
# ============================================================================
def obtener_estado_partido(match_id):
    """
    Devuelve dict con estado actual del partido.
    Cachea 30s para no spamear la API.
    """
    key = f"estado_partido_{match_id}"
    cached = cache_get(key, TTL_ESTADO_PARTIDO)
    if cached is not None:
        return cached
    
    try:
        m = _get_match(match_id)
        if not m:
            return None
        
        status = m.get('status', 'SCHEDULED')
        ft = m.get('score', {}).get('fullTime', {}) or {}
        ht = m.get('score', {}).get('halfTime', {}) or {}
        fh = ft.get('home')
        fa = ft.get('away')
        hh = ht.get('home', 0) or 0
        ha = ht.get('away', 0) or 0
        
        minuto = None
        if status in ('IN_PLAY', 'PAUSED'):
            try:
                utc_str = m.get('utcDate', '')
                if utc_str:
                    dt_utc = datetime.fromisoformat(utc_str.replace("Z", "+00:00"))
                    ahora = datetime.now(dt_utc.tzinfo)
                    diff = (ahora - dt_utc).total_seconds() / 60
                    if status == 'PAUSED':
                        minuto = 45
                    else:
                        minuto = min(int(diff), 90)
                        if minuto < 0:
                            minuto = 0
            except:
                minuto = None
        
        result = {
            'status': status,
            'fh': fh,
            'fa': fa,
            'hh': hh,
            'ha': ha,
            'minuto': minuto,
            'utcDate': m.get('utcDate', ''),
        }
        cache_set(key, result)
        return result
    except Exception as e:
        log(f"⚠️ estado partido {match_id}: {e}")
        return None


def formatear_estado_apuesta(estado_partido, fecha_guardada):
    """
    Devuelve un string con el estado visual de la apuesta.
    """
    if not estado_partido:
        return "⏳ Esperando info del partido"
    
    status = estado_partido['status']
    fh = estado_partido['fh']
    fa = estado_partido['fa']
    
    if status == 'FINISHED':
        if fh is not None and fa is not None:
            return f"✅ Finalizado · {fh}-{fa}"
        return "✅ Finalizado"
    
    if status in ('IN_PLAY', 'PAUSED'):
        minuto = estado_partido.get('minuto')
        min_txt = f" {minuto}'" if minuto else ""
        if fh is not None and fa is not None:
            if status == 'PAUSED':
                return f"⏸ Descanso · {fh}-{fa}{min_txt}"
            return f"🔴 EN VIVO · {fh}-{fa}{min_txt}"
        return f"🔴 EN VIVO{min_txt}"
    
    if status == 'SUSPENDED':
        return "⚠️ Suspendido"
    
    if status == 'POSTPONED':
        return "📅 Aplazado"
    
    if status == 'CANCELLED':
        return "❌ Cancelado"
    
    try:
        dt = datetime.fromisoformat(estado_partido['utcDate'].replace("Z", "+00:00"))
        dt_ajustada = dt - timedelta(hours=4)
        ahora = datetime.now()
        delta = dt_ajustada - ahora
        
        if delta.total_seconds() < 0:
            return f"⏳ No ha comenzado · {dt_ajustada.strftime('%H:%M')}"
        elif delta.total_seconds() < 3600:
            mins = int(delta.total_seconds() / 60)
            return f"⏳ No ha comenzado · en {mins}min"
        elif delta.days == 0:
            return f"⏳ No ha comenzado · hoy {dt_ajustada.strftime('%H:%M')}"
        elif delta.days == 1:
            return f"⏳ No ha comenzado · mañana {dt_ajustada.strftime('%H:%M')}"
        else:
            return f"⏳ No ha comenzado · {dt_ajustada.strftime('%d/%m %H:%M')}"
    except:
        return f"⏳ No ha comenzado · {fecha_guardada}"

# ============================================================================
# VERIFICACIÓN AUTOMÁTICA
# ============================================================================
def verificar_prediccion(pid, mid, merc, sel):
    try:
        m = _get_match(mid)
        if not m or m.get('status') != 'FINISHED': return None
        ft = m.get('score', {}).get('fullTime', {}) or {}
        ht = m.get('score', {}).get('halfTime', {}) or {}
        ft_h, ft_a = ft.get('home'), ft.get('away')
        if ft_h is None or ft_a is None: return None
        ht_h = ht.get('home', 0) or 0
        ht_a = ht.get('away', 0) or 0
        ok = verificar_seleccion(merc, sel, ft_h, ft_a, ht_h, ht_a)
        return (ok, ft_h, ft_a, ht_h, ht_a)
    except Exception as e:
        log(f"⚠️ verificar {pid}: {e}"); return None

async def job_verificar_predicciones(context):
    log("🔍 Job verificación")
    limite_t = datetime.now() - timedelta(hours=HORAS_MARGEN_VERIFICACION)
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""SELECT id,user_id,match_id,mercado,seleccion,cuota,local,visitante,fecha
                FROM predicciones WHERE estado='pendiente' AND notificado=0 AND mercado IS NOT NULL
                ORDER BY id ASC LIMIT 100""")
            rows = cur.fetchall()
    except Exception as e:
        log(f"❌ {e}"); return
    proc = 0
    for pid, uid, mid, merc, sel, cuota, loc, vis, fecha in rows:
        try:
            fd = datetime.fromisoformat(fecha.replace(" ", "T"))
            if fd > limite_t: continue
        except: pass
        res = await asyncio.to_thread(verificar_prediccion, pid, mid, merc, sel)
        if res is None: continue
        ok, ft_h, ft_a, ht_h, ht_a = res
        ne = 'acierto' if ok else 'fallo'
        try:
            with get_conn() as conn:
                conn.cursor().execute("""UPDATE predicciones SET estado=%s, resultado_real=%s,
                    verificado_en=%s, notificado=1 WHERE id=%s""",
                    (ne, f"{ft_h}-{ft_a} (HT {ht_h}-{ht_a})", datetime.now().isoformat(), pid))
        except Exception as e: log(f"❌ {e}"); continue
        emoji = "🎉" if ok else "😔"
        estado_txt = "ACERTASTE" if ok else "FALLASTE"
        try:
            await context.bot.send_message(chat_id=uid,
                text=(f"{emoji} <b>{estado_txt}</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                      f"🏆 <b>{esc(loc)} vs {esc(vis)}</b>\n"
                      f"📊 FT: <b>{ft_h}-{ft_a}</b> · HT: <b>{ht_h}-{ht_a}</b>\n"
                      f"🎯 {merc} → {sel}\n💰 Cuota: <b>{cuota}</b>"),
                parse_mode="HTML")
        except: pass
        proc += 1; await asyncio.sleep(0.5)
    log(f"✅ Job: {proc} procesadas")

# ============================================================================
# API
# ============================================================================
def _get(endpoint, params=None, ttl=3600):
    key = endpoint + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    c = cache_get(key, ttl)
    if c is not None: return c
    global _last_call
    d = time.time() - _last_call
    if d < 6: time.sleep(6 - d)
    try:
        r = requests.get(f"{BASE}/{endpoint}", headers=HEADERS, params=params, timeout=20)
    except requests.RequestException as e: raise Exception(f"Red: {e}")
    _last_call = time.time()
    if r.status_code == 429: raise Exception("Rate limit")
    if r.status_code != 200: raise Exception(f"API {r.status_code}")
    data = r.json(); cache_set(key, data); return data

def get_partidos_por_jornada(cid, limite=10):
    hoy = date.today().isoformat()
    try:
        h = _get(f"competitions/{cid}/matches", {"dateFrom": hoy, "dateTo": hoy}, ttl=TTL_FIXTURES)
        ph = h.get('matches', [])
        if ph:
            ph.sort(key=lambda x: x['utcDate']); return ph[:limite], "hoy"
    except: pass
    hasta = (date.today() + timedelta(days=90)).isoformat()
    f = _get(f"competitions/{cid}/matches", {"dateFrom": hoy, "dateTo": hasta}, ttl=TTL_FIXTURES)
    todos = f.get('matches', [])
    futuros = [m for m in todos if m.get('status') in ('SCHEDULED', 'TIMED')]
    if not futuros: return [], "sin partidos"
    mds = [m.get('matchday') for m in futuros if m.get('matchday') is not None]
    if mds:
        p = min(mds); j = [m for m in futuros if m.get('matchday') == p]
        j.sort(key=lambda x: x['utcDate']); return j[:limite], f"jornada {p}"
    futuros.sort(key=lambda x: x['utcDate']); return futuros[:limite], "próximos"

def _get_match(mid):
    try:
        d = _get(f"matches/{mid}", ttl=TTL_FIXTURES)
        if isinstance(d, dict) and 'homeTeam' in d: return d
        if isinstance(d, dict) and d.get('matches'): return d['matches'][0]
        return None
    except: return None

def obtener_matches_equipo(tid, cid, limite=20):
    key = f"teams/{tid}/matches?cid={cid}&limit={limite}"
    c = cache_get(key, TTL_TEAM_MATCHES)
    if c is not None: return c.get('matches', []) if isinstance(c, dict) else c
    global _last_call
    d = time.time() - _last_call
    if d < 6: time.sleep(6 - d)
    try:
        r = requests.get(f"{BASE}/teams/{tid}/matches", headers=HEADERS,
            params={"competitions": cid, "status": "FINISHED", "limit": limite}, timeout=20)
    except requests.RequestException as e: raise Exception(f"Red: {e}")
    _last_call = time.time()
    if r.status_code != 200: raise Exception(f"API {r.status_code}")
    data = r.json(); cache_set(key, data); return data.get('matches', [])

def obtener_standings(cid):
    key = f"standings/{cid}"
    c = cache_get(key, TTL_STANDINGS)
    if c is not None: return c
    return _get(f"competitions/{cid}/standings", ttl=TTL_STANDINGS)

def obtener_h2h(ta, tb, cid, limite=10):
    key = f"h2h/{ta}-{tb}-{cid}"
    c = cache_get(key, TTL_H2H)
    if c is not None: return c
    try: ms = obtener_matches_equipo(ta, cid, limite=50)
    except: ms = []
    h2h = [m for m in ms if tb in (m['homeTeam']['id'], m['awayTeam']['id'])][:limite]
    if not h2h:
        cache_set(key, None); return None
    wa = wb = dr = 0
    for m in h2h:
        ft = m.get('score', {}).get('fullTime', {}) or {}
        fh, fa = ft.get('home', 0) or 0, ft.get('away', 0) or 0
        es_a_local = m['homeTeam']['id'] == ta
        if fh == fa: dr += 1
        elif (es_a_local and fh > fa) or (not es_a_local and fa > fh): wa += 1
        else: wb += 1
    t = len(h2h)
    res = {'partidos': t, 'wins_a': wa, 'wins_b': wb, 'draws': dr,
           'win_rate_a': wa/t, 'win_rate_b': wb/t, 'draw_rate': dr/t}
    cache_set(key, res); return res

# ============================================================================
# STATS
# ============================================================================
def stats_desde_matches(matches, tid, cond):
    ms = [m for m in matches if m.get('status') == 'FINISHED'
          and tid in (m['homeTeam']['id'], m['awayTeam']['id'])]
    ms.sort(key=lambda x: x.get('utcDate', ''), reverse=True)
    if cond == 'home': ms = [m for m in ms if m['homeTeam']['id'] == tid]
    elif cond == 'away': ms = [m for m in ms if m['awayTeam']['id'] == tid]
    if not ms: return None
    tw = w_gf = w_gc = w_hgf = w_hgc = w_pts = 0
    for i, m in enumerate(ms):
        w = math.exp(-i / 5.0)
        tw += w
        ft = m.get('score', {}).get('fullTime', {}) or {}
        ht = m.get('score', {}).get('halfTime', {}) or {}
        fh = ft.get('home', 0) or 0; fa = ft.get('away', 0) or 0
        hh = ht.get('home', 0) or 0; ha = ht.get('away', 0) or 0
        es_local = m['homeTeam']['id'] == tid
        if es_local:
            w_gf += w * fh; w_gc += w * fa; w_hgf += w * hh; w_hgc += w * ha
            pts = 3 if fh > fa else (1 if fh == fa else 0)
        else:
            w_gf += w * fa; w_gc += w * fh; w_hgf += w * ha; w_hgc += w * hh
            pts = 3 if fa > fh else (1 if fa == fh else 0)
        w_pts += w * pts
    last5 = ms[:5]
    form_pts = 0
    for m in last5:
        ft = m.get('score', {}).get('fullTime', {}) or {}
        fh, fa = ft.get('home', 0) or 0, ft.get('away', 0) or 0
        es_local = m['homeTeam']['id'] == tid
        if es_local: form_pts += 3 if fh > fa else (1 if fh == fa else 0)
        else: form_pts += 3 if fa > fh else (1 if fa == fh else 0)
    return {
        'partidos': len(ms),
        'goles_favor': w_gf / tw if tw else 0,
        'goles_contra': w_gc / tw if tw else 0,
        'ht_goles_favor': w_hgf / tw if tw else 0,
        'ht_goles_contra': w_hgc / tw if tw else 0,
        'puntos_ponderados': w_pts / tw if tw else 0,
        'factor_forma': form_pts / 15.0 if last5 else 0.5,
    }

def stats_desde_standings(standings, tid):
    for t in standings.get('standings', []):
        if t.get('type') != 'TOTAL': continue
        total_teams = len(t.get('table', []))
        for r in t.get('table', []):
            if r['team']['id'] == tid:
                pg = r.get('playedGames', 1) or 1
                pos = r.get('position', 10)
                fp = 1.0 - (pos - 1) / max(total_teams - 1, 1)
                form_s = r.get('form', '') or ''
                form_pts = form_s.count('W')*3 + form_s.count('D')
                form_max = len(form_s.replace(',','')) * 3
                ff = form_pts / form_max if form_max > 0 else 0.5
                home = r.get('home', {}) or {}
                away = r.get('away', {}) or {}
                return {
                    'partidos': pg, 'posicion': pos, 'puntos': r.get('points', 0),
                    'factor_posicion': fp, 'factor_forma': ff,
                    'goles_favor': (r.get('goalsFor', 0) or 0) / pg,
                    'goles_contra': (r.get('goalsAgainst', 0) or 0) / pg,
                    'gf_local': (home.get('goalsFor', 0) or 0) / max(home.get('playedGames', 1), 1),
                    'gc_local': (home.get('goalsAgainst', 0) or 0) / max(home.get('playedGames', 1), 1),
                    'gf_visit': (away.get('goalsFor', 0) or 0) / max(away.get('playedGames', 1), 1),
                    'gc_visit': (away.get('goalsAgainst', 0) or 0) / max(away.get('playedGames', 1), 1),
                }
    return None

def obtener_stats_equipo(tid, cid, cond):
    try: ms = obtener_matches_equipo(tid, cid, limite=20)
    except: ms = []
    st = stats_desde_matches(ms, tid, cond)
    if (not st or st['partidos'] < 3) and ms:
        s_all = stats_desde_matches(ms, tid, 'all')
        if s_all: st = s_all
    if not st or st['partidos'] < 3:
        try:
            stand = obtener_standings(cid)
            s2 = stats_desde_standings(stand, tid)
            if s2: st = s2
        except: pass
    return st

# ============================================================================
# MONTECARLO DC
# ============================================================================
class SimuladorMontecarlo:
    def __init__(self, n=20000): self.n = n

    @staticmethod
    def _dc_matrix(lam_l, lam_v, rho=RHO_DC, maxg=8):
        pl = np.array([poisson_pmf(i, lam_l) for i in range(maxg+1)])
        pv = np.array([poisson_pmf(i, lam_v) for i in range(maxg+1)])
        P = np.outer(pl, pv)
        P[0,0] *= (1 - lam_l * lam_v * rho)
        P[0,1] *= (1 + lam_l * rho)
        P[1,0] *= (1 + lam_v * rho)
        P[1,1] *= (1 - rho)
        P = np.clip(P, 0, None)
        s = P.sum()
        return P / s if s > 0 else np.ones_like(P) / P.size

    def ejecutar(self, sl, sv, h2h=None, factor_localia=0.45):
        xg_l = sl['goles_favor'] * 0.58 + sv['goles_contra'] * 0.42 + 0.10
        xg_v = sv['goles_favor'] * 0.58 + sl['goles_contra'] * 0.42 + 0.10
        ff_l = sl.get('factor_forma', 0.5); ff_v = sv.get('factor_forma', 0.5)
        xg_l *= (0.75 + ff_l * 0.50); xg_v *= (0.75 + ff_v * 0.50)
        if 'factor_posicion' in sl: xg_l *= (0.88 + sl['factor_posicion'] * 0.24)
        if 'factor_posicion' in sv: xg_v *= (0.88 + sv['factor_posicion'] * 0.24)
        if 'gf_local' in sl and 'gf_visit' in sv:
            xg_l = (xg_l + sl['gf_local'] * 0.5) / 1.5
            xg_v = (xg_v + sv['gf_visit'] * 0.5) / 1.5
        if h2h:
            xg_l *= (0.88 + h2h.get('win_rate_a', 0.33) * 0.30)
            xg_v *= (0.88 + h2h.get('win_rate_b', 0.33) * 0.30)
        xg_l *= (1 + factor_localia * 0.10)
        xg_l = max(0.25, min(4.0, xg_l))
        xg_v = max(0.25, min(4.0, xg_v))
        ht_f_l = 0.42; ht_f_v = 0.42
        if sl.get('ht_goles_favor') and xg_l > 0:
            ht_f_l = max(0.30, min(0.55, sl['ht_goles_favor'] / max(sl['goles_favor'], 0.1)))
        if sv.get('ht_goles_favor') and xg_v > 0:
            ht_f_v = max(0.30, min(0.55, sv['ht_goles_favor'] / max(sv['goles_favor'], 0.1)))
        P = self._dc_matrix(xg_l, xg_v)
        flat = P.flatten()
        idx = np.random.choice(len(flat), size=self.n, p=flat)
        ft_l, ft_v = np.unravel_index(idx, P.shape)
        ht_l = np.random.binomial(ft_l, ht_f_l)
        ht_v = np.random.binomial(ft_v, ht_f_v)
        return self._calcular_mercados(ft_l, ft_v, ht_l, ht_v, xg_l, xg_v, ht_f_l, ht_f_v)

    def _calcular_mercados(self, ft_l, ft_v, ht_l, ht_v, xg_l, xg_v, ht_f_l, ht_f_v):
        n = self.n
        ft_t = ft_l + ft_v; ht_t = ht_l + ht_v
        def pct(arr): return float(np.mean(arr)) * 100
        merc = {
            '1': pct(ft_l > ft_v), 'X': pct(ft_l == ft_v), '2': pct(ft_l < ft_v),
            'ht_1': pct(ht_l > ht_v), 'ht_X': pct(ht_l == ht_v), 'ht_2': pct(ht_l < ht_v),
            'over_05': pct(ft_t > 0.5), 'under_05': pct(ft_t < 0.5),
            'over_15': pct(ft_t > 1.5), 'under_15': pct(ft_t < 1.5),
            'over_25': pct(ft_t > 2.5), 'under_25': pct(ft_t < 2.5),
            'over_35': pct(ft_t > 3.5), 'under_35': pct(ft_t < 3.5),
            'ht_over_05': pct(ht_t > 0.5), 'ht_under_05': pct(ht_t < 0.5),
            'ht_over_15': pct(ht_t > 1.5), 'ht_under_15': pct(ht_t < 1.5),
            'ambos_marcan': pct((ft_l > 0) & (ft_v > 0)),
            'win_nil_local': pct((ft_l > 0) & (ft_v == 0)),
            'win_nil_visitante': pct((ft_v > 0) & (ft_l == 0)),
            'dnb_local': pct(ft_l > ft_v) / max(pct(ft_l != ft_v) / 100, 0.001),
            'dnb_visitante': pct(ft_v > ft_l) / max(pct(ft_l != ft_v) / 100, 0.001),
            'ah_l_menos1': pct((ft_l - ft_v) >= 2),
            'ah_v_menos1': pct((ft_v - ft_l) >= 2),
            'xg_local': float(xg_l), 'xg_visitante': float(xg_v),
            'xg_total': float(xg_l + xg_v),
            'xg_local_ht': float(xg_l * ht_f_l), 'xg_visitante_ht': float(xg_v * ht_f_v),
            'goles_total_medio': float(np.mean(ft_t)),
            'goles_local_medio': float(np.mean(ft_l)),
            'goles_visitante_medio': float(np.mean(ft_v)),
            'ht_goles_medio': float(np.mean(ht_t)),
        }
        hr = np.where(ht_l > ht_v, 0, np.where(ht_l == ht_v, 1, 2))
        fr = np.where(ft_l > ft_v, 0, np.where(ft_l == ft_v, 1, 2))
        htft = {}
        for h in range(3):
            for f in range(3):
                htft[f'{h}-{f}'] = pct((hr == h) & (fr == f))
        merc['htft'] = htft
        uniq, counts = np.unique(np.stack([ft_l, ft_v], axis=1), axis=0, return_counts=True)
        scores = [(f'{int(u[0])}-{int(u[1])}', float(c) / n * 100) for u, c in zip(uniq, counts)]
        scores.sort(key=lambda x: -x[1])
        merc['correct_scores'] = scores[:8]
        return merc

# ============================================================================
# PNG
# ============================================================================
def _trunc(s, n=14): return s if len(s) <= n else s[:n-1] + "…"

def generar_png_analisis(info, m):
    fig = Figure(figsize=(10, 14), facecolor='#0f1923')
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 10); ax.set_ylim(0, 14); ax.axis('off')
    ax.add_patch(Rectangle((0, 13), 10, 1, facecolor='#1a2332'))
    ax.text(5, 13.65, 'MAXSTATS', color='#f1c40f', fontsize=22,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 13.15, f"Análisis de Max · {info['liga_nombre']}", color='#7f8c8d', fontsize=11,
            ha='center', va='center')
    ax.text(2.5, 12.0, _trunc(info['home'], 15), color='#3498db', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 12.0, 'VS', color='#e74c3c', fontsize=15, ha='center', va='center', fontweight='bold')
    ax.text(7.5, 12.0, _trunc(info['away'], 15), color='#e74c3c', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 11.3, info['fecha'], color='#7f8c8d', fontsize=10, ha='center', va='center')
    ax.text(5, 10.5, 'PROBABILIDADES 1X2', color='white', fontsize=13,
            ha='center', va='center', fontweight='bold')
    y = 9.75
    for label, val, col in [('Local', m['1'], '#2ecc71'), ('Empate', m['X'], '#f1c40f'),
                              ('Visitante', m['2'], '#e74c3c')]:
        ax.add_patch(Rectangle((1.8, y-0.15), 6, 0.3, facecolor='#2c3e50'))
        ax.add_patch(Rectangle((1.8, y-0.15), 6*(val/100), 0.3, facecolor=col))
        ax.text(1.6, y, label, color='white', fontsize=11, ha='right', va='center')
        ax.text(8.1, y, f'{val:.1f}%', color=col, fontsize=12, ha='left', va='center', fontweight='bold')
        y -= 0.55
    maxp = max(m['1'], m['X'], m['2'])
    pt = f'GANA {_trunc(info["home"],12)}' if maxp==m['1'] else (f'GANA {_trunc(info["away"],12)}' if maxp==m['2'] else 'EMPATE')
    pc = '#2ecc71' if maxp==m['1'] else ('#e74c3c' if maxp==m['2'] else '#f1c40f')
    ax.add_patch(FancyBboxPatch((1, 8.0), 8, 0.75, boxstyle="round,pad=0.05",
                                 facecolor='#1a2332', edgecolor=pc, linewidth=2.5))
    ax.text(5, 8.35, f'{pt}  ({maxp:.1f}%)', color=pc, fontsize=14,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 7.5, 'GOLES ESPERADOS', color='white', fontsize=12,
            ha='center', va='center', fontweight='bold')
    y = 7.0
    for lbl, val in [('xG Local', m['xg_local']), ('xG Visitante', m['xg_visitante']),
                      ('Total FT', m['xg_total']), ('HT Total', m['ht_goles_medio'])]:
        ax.text(1.5, y, lbl, color='#bdc3c7', fontsize=9, ha='left', va='center')
        ax.text(8.5, y, f'{val:.2f}', color='#ecf0f1', fontsize=10, ha='right', va='center', fontweight='bold')
        y -= 0.35
    extra_y = 5.35
    if info.get('home_stats') and info['home_stats'].get('factor_forma') is not None:
        ax.text(1.5, extra_y, f'Forma Local: {info["home_stats"]["factor_forma"]*100:.0f}% · Pos: {info["home_stats"].get("posicion","-")}',
                color='#3498db', fontsize=9, ha='left', va='center')
    if info.get('away_stats') and info['away_stats'].get('factor_forma') is not None:
        ax.text(1.5, extra_y - 0.3, f'Forma Visit: {info["away_stats"]["factor_forma"]*100:.0f}% · Pos: {info["away_stats"].get("posicion","-")}',
                color='#e74c3c', fontsize=9, ha='left', va='center')
    if info.get('h2h'):
        h = info['h2h']
        ax.text(1.5, extra_y - 0.6, f'H2H: {h["wins_a"]}L-{h["draws"]}E-{h["wins_b"]}V',
                color='#f1c40f', fontsize=9, ha='left', va='center')
    ax.text(5, 4.4, 'MERCADOS CLAVE', color='white', fontsize=12,
            ha='center', va='center', fontweight='bold')
    y = 3.9
    for lbl, val in [('Over 1.5', m['over_15']), ('Over 2.5', m['over_25']),
                      ('Over 3.5', m['over_35']), ('BTTS', m['ambos_marcan']),
                      ('HT Over 0.5', m['ht_over_05'])]:
        ax.text(1.3, y, lbl, color='#bdc3c7', fontsize=9, ha='left', va='center')
        ax.add_patch(Rectangle((4.8, y-0.09), 3.5, 0.18, facecolor='#2c3e50'))
        ax.add_patch(Rectangle((4.8, y-0.09), 3.5*(val/100), 0.18, facecolor='#3498db'))
        ax.text(8.5, y, f'{val:.1f}%', color='#3498db', fontsize=9, ha='right', va='center', fontweight='bold')
        y -= 0.35
    ax.text(5, 1.95, 'MARCADORES MÁS PROBABLES', color='white', fontsize=11,
            ha='center', va='center', fontweight='bold')
    y = 1.55
    for i, (score, p) in enumerate(m['correct_scores'][:4]):
        ax.text(3.0, y, score, color='#f1c40f', fontsize=10, ha='right', va='center', fontweight='bold')
        ax.text(4.0, y, f'{p:.1f}%', color='#bdc3c7', fontsize=9, ha='left', va='center')
        y -= 0.30
    if maxp > 50: conf, cc = 'ALTA', '#2ecc71'
    elif maxp > 40: conf, cc = 'MEDIA', '#f1c40f'
    else: conf, cc = 'BAJA', '#e67e22'
    ax.add_patch(FancyBboxPatch((3.5, 0.25), 3, 0.35, boxstyle="round,pad=0.05",
                                 facecolor=cc, edgecolor='none'))
    ax.text(5, 0.42, f'CONFIANZA {conf}', color='white', fontsize=10,
            ha='center', va='center', fontweight='bold')
    ax.text(0.3, 0.08, f'Partido #{info["match_id"]}', color='#7f8c8d', fontsize=8,
            ha='left', va='center')
    ax.text(9.7, 0.08, datetime.now().strftime('%d/%m/%Y %H:%M'),
            color='#7f8c8d', fontsize=8, ha='right', va='center')
    buf = BytesIO()
    fig.savefig(buf, format='png', dpi=100, facecolor='#0f1923', bbox_inches='tight', pad_inches=0.1)
    buf.seek(0); return buf

# ============================================================================
# STATE + MIDDLEWARE
# ============================================================================
STATE = {}
def st(uid):
    if uid not in STATE: STATE[uid] = {}
    return STATE[uid]

async def auth_middleware(update, context):
    user = update.effective_user
    if not user: raise ApplicationHandlerStop
    try:
        if not ha_aceptado_terminos(user.id):
            if update.message and update.message.text and update.message.text.startswith("/aceptar"):
                registrar_aceptacion_terminos(user.id, user.username)
                await update.message.reply_text(
                    "✅ <b>Perfecto.</b> Ya podemos empezar a trabajar juntos.\n\nEscribe /start cuando quieras.", parse_mode="HTML")
                raise ApplicationHandlerStop
            if update.callback_query and update.callback_query.data:
                if update.callback_query.data.startswith("tyc:"): return
            if update.callback_query:
                await update.callback_query.answer("Primero acepta los términos, es rápido", show_alert=True)
                raise ApplicationHandlerStop
            if update.effective_chat and update.effective_chat.type == "private":
                await enviar_terminos(update, context)
                raise ApplicationHandlerStop
            raise ApplicationHandlerStop
    except ApplicationHandlerStop: raise
    except Exception as e: log(f"⚠️ T&C: {e}")
    en_test = modo_test_activo()
    if ADMIN_ID and user.id == ADMIN_ID and not en_test: return
    if ADMIN_ID and user.id == ADMIN_ID and en_test:
        if update.message and update.message.text and update.message.text.startswith("/"):
            cmd = update.message.text.split()[0].lower().split("@")[0]
            if cmd in COMANDOS_ADMIN: return
        if update.message and update.message.photo: return
        if update.callback_query and update.callback_query.data:
            for p in CALLBACKS_ADMIN:
                if update.callback_query.data.startswith(p): return
    if update.message and update.message.photo: return
    if update.message and update.message.text and update.message.text.startswith("/"):
        cmd = update.message.text.split()[0].lower().split("@")[0]
        if cmd in COMANDOS_LIBRES: return
    if update.callback_query and update.callback_query.data:
        for p in CALLBACKS_LIBRES:
            if update.callback_query.data.startswith(p): return
    try: estado = estado_suscripcion(user.id)
    except: estado = "no_autorizado"
    if estado == "activo": return
    es_grupo = update.effective_chat and update.effective_chat.type in ("group", "supergroup")
    if update.callback_query:
        try: await update.callback_query.answer("💎 Necesitas ser premium. Usa /premium", show_alert=True)
        except: pass
        raise ApplicationHandlerStop
    if es_grupo: raise ApplicationHandlerStop
    await _enviar_pantalla_premium(update.message, user, estado)
    raise ApplicationHandlerStop

async def enviar_terminos(update, context):
    kb = [[InlineKeyboardButton("✅ Acepto y quiero empezar", callback_data="tyc:aceptar")]]
    if update.message:
        await update.message.reply_text(TEXTO_TERMINOS, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    else:
        await update.callback_query.edit_message_text(TEXTO_TERMINOS, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def _enviar_pantalla_premium(message, user, estado):
    enc = "⚠️ <b>Tu acceso Premium expiró</b>" if estado == "expirado" else "💎 <b>Acceso Premium de MaxStats</b>"
    texto = (f"{enc}\n━━━━━━━━━━━━━━━━━━━━\n\n"
             f"👋 Soy <b>Max</b>, tu analista de confianza.\n\n"
             f"Para trabajar contigo necesito acceso Premium:\n\n"
             f"📊 Análisis Dixon-Coles con factores\n"
             f"🎯 14 mercados: 1X2, HT, hándicap, correct score...\n"
             f"✅ Verificación automática\n"
             f"🖼️ Análisis visual por partido\n\n"
             f"💎 <b>{PRECIO_CUP} CUP</b> por <b>{DIAS_SUSCRIPCION} días</b> de trabajo conjunto")
    kb = [[InlineKeyboardButton("💎 Quiero Premium", callback_data="premium:info")]]
    if estado == "expirado":
        kb.insert(0, [InlineKeyboardButton("🔄 Renovar", callback_data="premium:info")])
    try: await message.reply_text(texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    except: pass

# ============================================================================
# HANDLERS
# ============================================================================
async def cmd_start(update, context):
    user = update.effective_user
    estado = estado_suscripcion(user.id)
    if estado not in ("admin", "activo"):
        await _enviar_pantalla_premium(update.message, user, estado); return
    badge = "👑 <b>ADMIN</b>" if estado == "admin" else f"💎 <b>Premium</b> · ⏳ {texto_tiempo_restante(user.id)}"
    modo = "\n🧪 <b>MODO TEST</b> — /modotest off" if (ADMIN_ID and user.id == ADMIN_ID and modo_test_activo()) else ""
    texto = (f"👋 Hola de nuevo. Soy <b>Max</b>.\n"
             f"{badge}{modo}\n"
             f"━━━━━━━━━━━━━━━━━━━━\n"
             f"Estoy listo para trabajar contigo. ¿Qué hacemos hoy?")
    kb = [
        [InlineKeyboardButton("⚽ Analizar partido", callback_data="menu:predecir"),
         InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds")],
        [InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen"),
         InlineKeyboardButton("💎 Suscripción", callback_data="premium:mipremium")],
        [InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
    ]
    await update.message.reply_text(texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def tyc_cb(update, context):
    q = update.callback_query; user = q.from_user
    if not q.data.startswith("tyc:aceptar"):
        await q.answer(); return
    try: registrar_aceptacion_terminos(user.id, user.username)
    except Exception as e:
        log(f"⚠️ {e}"); await q.answer("Error", show_alert=True); return
    await q.answer("✅ Aceptado")
    estado = estado_suscripcion(user.id)
    if estado in ("admin", "activo"):
        badge = "👑 <b>ADMIN</b>" if estado == "admin" else f"💎 <b>Premium</b> · ⏳ {texto_tiempo_restante(user.id)}"
        kb = [
            [InlineKeyboardButton("⚽ Analizar partido", callback_data="menu:predecir"),
             InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds")],
            [InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen"),
             InlineKeyboardButton("💎 Suscripción", callback_data="premium:mipremium")],
            [InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
        ]
        await q.edit_message_text(
            f"✅ <b>¡Perfecto!</b>\n\n👋 Soy <b>Max</b>, ya estamos listos.\n"
            f"{badge}\n━━━━━━━━━━━━━━━━━━━━\n¿Qué analizamos hoy?",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    else:
        await _enviar_pantalla_premium(q.message, user, estado)

async def cmd_terminos(update, context): await enviar_terminos(update, context)

async def menu_cb(update, context):
    q = update.callback_query; await q.answer()
    accion = q.data.split(":", 1)[1]
    if accion == "main":
        user = q.from_user; estado = estado_suscripcion(user.id)
        if estado not in ("admin", "activo"):
            await _enviar_pantalla_premium(q.message, user, estado); return
        badge = "👑 <b>ADMIN</b>" if estado == "admin" else f"💎 <b>Premium</b> · ⏳ {texto_tiempo_restante(user.id)}"
        modo = "\n🧪 <b>MODO TEST</b>" if (ADMIN_ID and user.id == ADMIN_ID and modo_test_activo()) else ""
        kb = [
            [InlineKeyboardButton("⚽ Analizar partido", callback_data="menu:predecir"),
             InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds")],
            [InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen"),
             InlineKeyboardButton("💎 Suscripción", callback_data="premium:mipremium")],
            [InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
        ]
        await q.edit_message_text(
            f"👋 Soy <b>Max</b>.\n{badge}{modo}\n━━━━━━━━━━━━━━━━━━━━\n¿Qué hacemos?",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb)); return
    if accion == "predecir":
        items = list(COMPETICIONES.items())
        kb = []
        for i in range(0, len(items), 2):
            row = [InlineKeyboardButton(n, callback_data=f"liga:{c}") for c, n in items[i:i+2]]
            kb.append(row)
        kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")])
        await q.edit_message_text("🏆 <b>¿Qué torneo analizamos?</b>\n\nElige uno y te muestro los partidos.",
                                    parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb)); return
    if accion == "ayuda":
        texto = (
            "ℹ️ <b>CÓMO TRABAJO</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
            "👋 Soy Max. Te explico mi flujo:\n\n"
            "🔮 <b>1.</b> Eliges torneo y partido\n"
            "📊 <b>2.</b> Analizo con modelo Dixon-Coles (forma, posición, H2H, HT)\n"
            "🖼️ <b>3.</b> Te genero un análisis visual\n"
            "💰 <b>4.</b> Si apostaste, registras la apuesta\n"
            "✅ <b>5.</b> Al terminar el partido te aviso si acertaste\n\n"
            "📊 <b>Mercados que analizo:</b>\n"
            "  • 1X2 FT y HT\n"
            "  • Doble oportunidad\n"
            "  • Goles O/U 0.5/1.5/2.5/3.5\n"
            "  • Goles HT O/U 0.5/1.5\n"
            "  • BTTS · Win to Nil\n"
            "  • Draw No Bet · Hándicap -1\n"
            "  • HT/FT (9 combos)\n"
            "  • Marcador exacto\n\n"
            "⚠️ <b>Importante:</b>\n"
            "  • Cuotas Full Match (90 min)\n"
            "  • Aproximadas, varían según casa\n"
            "  • <b>No soy casa de apuestas</b>\n"
            "  • Juega con conciencia\n\n"
            "👑 <b>Comandos admin:</b> /statsgeneral /verificar /limpiar_premium /modotest /dbinfo"
        )
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")]]
        await q.edit_message_text(texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb)); return
    if accion == "resumen": await mostrar_resumen(q); return
    if accion == "mispreds": await mostrar_mispreds(q); return

async def premium_cb(update, context):
    q = update.callback_query; await q.answer()
    a = q.data.split(":", 1)[1]
    if a == "info":
        t = (f"💎 <b>Hagamos equipo</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
             f"Soy Max. Para trabajar juntos necesito:\n\n"
             f"💵 <b>{PRECIO_CUP} CUP</b> por <b>{DIAS_SUSCRIPCION} días</b>\n\n"
             f"📲 <b>Datos de pago:</b>\n"
             f"  💳 Tarjeta: {code(esc(TARJETA))}\n"
             f"  🔢 Verificación: {code(esc(NUM_VERIFICACION))}\n\n"
             f"Envíame la captura del comprobante y activo tu acceso.")
        kb = [[InlineKeyboardButton("📸 Enviar captura", callback_data="premium:enviar")],
              [InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")]]
        await q.edit_message_text(t, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb)); return
    if a == "enviar":
        await q.edit_message_text(
            "📸 <b>Envíame la captura</b>\n\nAdjunta la foto del comprobante como imagen.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Volver", callback_data="premium:info")]])); return
    if a == "mipremium":
        user = q.from_user; estado = estado_suscripcion(user.id)
        if estado == "admin": t = "👑 <b>Eres admin</b>\n\nTienes acceso total."
        elif estado == "activo":
            f = obtener_premium_hasta(user.id)
            t = f"💎 <b>Tu acceso está activo</b>\n📅 Vence: {f.strftime('%d/%m/%Y %H:%M')}\n⏳ Te quedan: {texto_tiempo_restante(user.id)}"
        elif estado == "expirado": t = "⚠️ <b>Tu acceso expiró</b>\n\nUsa el botón para renovar."
        else: t = "💎 Sin acceso activo."
        kb = [[InlineKeyboardButton("💎 Renovar", callback_data="premium:info")],
              [InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")]]
        await q.edit_message_text(t, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def cmd_premium(update, context):
    t = (f"💎 <b>Hagamos equipo</b>\n\nSoy Max. <b>{PRECIO_CUP} CUP</b> / <b>{DIAS_SUSCRIPCION} días</b>\n\n"
         f"💳 {code(esc(TARJETA))}\n🔢 {code(esc(NUM_VERIFICACION))}\n\nEnvíame la captura del comprobante.")
    await update.message.reply_text(t, parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📸 Enviar captura", callback_data="premium:enviar")]]))

async def cmd_mipremium(update, context):
    user = update.effective_user; estado = estado_suscripcion(user.id)
    if estado == "admin": t = "👑 <b>Admin</b>"
    elif estado == "activo":
        f = obtener_premium_hasta(user.id)
        t = f"💎 <b>Activo</b>\n📅 {f.strftime('%d/%m/%Y %H:%M')}\n⏳ {texto_tiempo_restante(user.id)}"
    elif estado == "expirado": t = "⚠️ <b>Expirado</b>\nUsa /premium"
    else: t = "💎 Sin suscripción."
    await update.message.reply_text(t, parse_mode="HTML")

async def foto_handler(update, context):
    user = update.effective_user; estado = estado_suscripcion(user.id)
    if estado == "admin": return
    if estado == "activo":
        await update.message.reply_text("💎 Ya tienes acceso activo."); return
    foto = update.message.photo[-1]
    pid = registrar_pago(user.id, user.username, foto.file_id, PRECIO_CUP)
    await update.message.reply_text(f"✅ <b>Recibí tu comprobante</b>\n\n🆔 #{pid}\n⏳ Lo reviso y te aviso cuando esté listo.", parse_mode="HTML")
    if GRUPO_ADMIN_ID:
        try:
            un = esc(user.username or user.first_name or "usuario")
            cap = (f"🆕 <b>PAGO #{pid}</b>\n👤 @{un}\n🆔 {code(user.id)}\n"
                   f"💵 {PRECIO_CUP} CUP\n📅 {datetime.now().strftime('%d/%m/%Y %H:%M')}")
            kb = [[InlineKeyboardButton("✅ Aprobar", callback_data=f"pago:ok:{pid}"),
                   InlineKeyboardButton("❌ Rechazar", callback_data=f"pago:ko:{pid}")]]
            await context.bot.send_photo(chat_id=GRUPO_ADMIN_ID, photo=foto.file_id,
                                          caption=cap, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
        except: pass

async def pago_cb(update, context):
    q = update.callback_query
    if q.from_user.id != ADMIN_ID:
        await q.answer("⛔ Solo admin", show_alert=True); return
    await q.answer()
    parts = q.data.split(":")
    if len(parts) != 3: return
    a, pid = parts[1], int(parts[2])
    if a == "ok":
        res = aprobar_pago(pid, q.from_user.id)
        if not res:
            await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n⚠️ Ya procesado.", parse_mode="HTML"); return
        uid, fecha = res
        try:
            await q.edit_message_caption(caption=(q.message.caption or "") + f"\n\n✅ APROBADO · {fecha.strftime('%d/%m/%Y')}", parse_mode="HTML")
        except: pass
        try:
            await context.bot.send_message(chat_id=uid,
                text=f"🎉 <b>¡Ya somos equipo!</b>\n\n💎 Acceso activo hasta: {fecha.strftime('%d/%m/%Y %H:%M')}\n\nEscribe /start y empezamos.",
                parse_mode="HTML")
        except: pass
        if GRUPO_ID:
            try:
                await context.bot.send_message(chat_id=GRUPO_ID,
                    text=f"💎 <b>Nueva suscripción</b>\n📅 Activo hasta: <b>{fecha.strftime('%d/%m/%Y %H:%M')}</b>",
                    parse_mode="HTML")
            except: pass
    elif a == "ko":
        p = get_pago(pid); uid = p[1] if p else None
        if not rechazar_pago(pid, q.from_user.id, "Rechazado"):
            await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n⚠️ Ya procesado.", parse_mode="HTML"); return
        try:
            await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n❌ RECHAZADO", parse_mode="HTML")
        except: pass
        if uid:
            try:
                await context.bot.send_message(chat_id=uid, text="❌ <b>Comprobante rechazado</b>\n\nUsa /premium para intentarlo de nuevo.", parse_mode="HTML")
            except: pass

async def cmd_adduser(update, context):
    if update.effective_user.id != ADMIN_ID: return
    if not context.args:
        await update.message.reply_text("Uso: <code>/adduser &lt;id&gt; [días]</code>", parse_mode="HTML"); return
    try: tid = int(context.args[0])
    except: await update.message.reply_text("❌ ID"); return
    try: dias = int(context.args[1]) if len(context.args) > 1 else DIAS_SUSCRIPCION
    except: dias = DIAS_SUSCRIPCION
    n = agregar_o_extender_usuario(tid, dias, update.effective_user.id)
    await update.message.reply_text(f"✅ {code(tid)}\n📅 {n.strftime('%d/%m/%Y %H:%M')}", parse_mode="HTML")
    try:
        await context.bot.send_message(chat_id=tid,
            text=f"🎉 <b>Acceso activo</b>\n📅 {n.strftime('%d/%m/%Y %H:%M')}\n\n/start", parse_mode="HTML")
    except: pass

async def cmd_removeuser(update, context):
    if update.effective_user.id != ADMIN_ID or not context.args: return
    try: tid = int(context.args[0])
    except: return
    if tid == ADMIN_ID:
        await update.message.reply_text("⛔ No puedes eliminarte."); return
    if quitar_usuario(tid):
        await update.message.reply_text(f"✅ {code(tid)} eliminado.", parse_mode="HTML")
    else: await update.message.reply_text("⚠️ No existía.")

async def cmd_listusers(update, context):
    if update.effective_user.id != ADMIN_ID: return
    rows = listar_usuarios()
    if not rows: await update.message.reply_text("Sin usuarios."); return
    t = f"👥 <b>{len(rows)}</b>:\n\n"
    for uid, un, nom, ph, _ in rows:
        m = "👑" if uid == ADMIN_ID else "👤"
        if ph:
            try:
                f = datetime.fromisoformat(ph); e = "✅" if f > datetime.now() else "❌"; s = f.strftime('%d/%m/%y')
            except: e, s = "?", "?"
        else: e, s = "❌", "?"
        t += f"{m} {code(uid)} {e} {s}\n"
        if len(t) > 3500:
            await update.message.reply_text(t, parse_mode="HTML"); t = ""
    if t: await update.message.reply_text(t, parse_mode="HTML")

async def cmd_pendientes(update, context):
    if update.effective_user.id != ADMIN_ID: return
    rows = listar_pagos_pendientes()
    if not rows:
        await update.message.reply_text("✅ Sin pendientes."); return
    t = f"⏳ <b>{len(rows)}:</b>\n\n"
    for pid, uid, un, monto, cr in rows:
        t += f"• <b>#{pid}</b> @{esc(un or '?')} {monto} CUP\n  /aprobar {pid}\n\n"
    await update.message.reply_text(t, parse_mode="HTML")

async def cmd_aprobar(update, context):
    if update.effective_user.id != ADMIN_ID or not context.args: return
    try: pid = int(context.args[0])
    except: return
    res = aprobar_pago(pid, update.effective_user.id)
    if not res:
        await update.message.reply_text("⚠️ No encontrado."); return
    uid, fecha = res
    await update.message.reply_text(f"✅ {code(uid)}\n📅 {fecha.strftime('%d/%m/%Y')}", parse_mode="HTML")
    try:
        await context.bot.send_message(chat_id=uid, text=f"🎉 <b>¡Ya somos equipo!</b>\n\n📅 Activo hasta: {fecha.strftime('%d/%m/%Y %H:%M')}\n/start", parse_mode="HTML")
    except: pass

async def cmd_rechazar(update, context):
    if update.effective_user.id != ADMIN_ID or not context.args: return
    try: pid = int(context.args[0])
    except: return
    p = get_pago(pid); uid = p[1] if p else None
    if not rechazar_pago(pid, update.effective_user.id, "Rechazado"):
        await update.message.reply_text("⚠️ Ya procesado."); return
    await update.message.reply_text(f"✅ #{pid} rechazado.")
    if uid:
        try: await context.bot.send_message(chat_id=uid, text="❌ <b>Comprobante rechazado</b>\n/premium", parse_mode="HTML")
        except: pass

async def cmd_modotest(update, context):
    if update.effective_user.id != ADMIN_ID: return
    if context.args:
        arg = context.args[0].lower()
        if arg in ("off","0","no","false"):
            set_admin_config("modo_test","off"); _invalidar_auth(ADMIN_ID)
            await update.message.reply_text("✅ <b>Modo test OFF</b>\n\nVuelves a admin. /start", parse_mode="HTML"); return
        if arg in ("on","1","si","sí","true"):
            set_admin_config("modo_test","on"); _invalidar_auth(ADMIN_ID)
            await update.message.reply_text("🧪 <b>Modo test ON</b>\n\n/start para probar. Salir: /modotest off", parse_mode="HTML"); return
    a = "on" if modo_test_activo() else "off"
    t = (f"🧪 <b>MODO TEST</b>\n\nEstado: <b>{'ACTIVADO' if a == 'on' else 'DESACTIVADO'}</b>\n\n"
         f"Escapes:\n<code>/modotest off</code> — salir\n<code>/modotest on</code> — entrar")
    kb = [[InlineKeyboardButton(f"{'🔴 Desactivar' if a == 'on' else '🟢 Activar'} modo test",
                                  callback_data="modotest:toggle")]]
    await update.message.reply_text(t, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def modotest_cb(update, context):
    q = update.callback_query
    if q.from_user.id != ADMIN_ID:
        await q.answer("⛔ Solo admin", show_alert=True); return
    await q.answer()
    n = toggle_modo_test(); _invalidar_auth(ADMIN_ID)
    txt = "🧪 <b>Modo test ON</b>\n\n/start para probar. Salir: /modotest off" if n == "on" else "✅ <b>Modo test OFF</b>\n\nVuelves a admin."
    await q.edit_message_text(txt, parse_mode="HTML")

async def cmd_dbinfo(update, context):
    if update.effective_user.id != ADMIN_ID: return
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
            f"💾 <b>DB MaxStats</b>\n👥 {u} · 📊 {p}\n⏳ {pend} pend · 💾 {c} cache\n📜 {tyc} T&C\n🧪 {modo}",
            parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ {esc(str(e))}", parse_mode="HTML")

async def cmd_statsgeneral(update, context):
    if update.effective_user.id != ADMIN_ID: return
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""SELECT COUNT(*) FILTER (WHERE estado='acierto'),
                COUNT(*) FILTER (WHERE estado='fallo'),
                COUNT(*) FILTER (WHERE estado='pendiente'),
                COUNT(*) FILTER (WHERE estado IN ('acierto','fallo'))
                FROM predicciones""")
            a, f, p, tot = cur.fetchone() or (0,0,0,0)
            cur.execute("""SELECT user_id, username, COUNT(*) FILTER (WHERE estado='acierto'),
                COUNT(*) FILTER (WHERE estado='fallo') FROM predicciones
                WHERE estado IN ('acierto','fallo') GROUP BY user_id, username
                ORDER BY 3 DESC LIMIT 10""")
            top = cur.fetchall()
            cur.execute("""SELECT mercado, COUNT(*) FILTER (WHERE estado='acierto'),
                COUNT(*) FILTER (WHERE estado='fallo') FROM predicciones
                WHERE estado IN ('acierto','fallo') AND mercado IS NOT NULL
                GROUP BY mercado ORDER BY 2 DESC""")
            pm = cur.fetchall()
    except Exception as e:
        await update.message.reply_text(f"❌ {esc(str(e))}", parse_mode="HTML"); return
    pct = (a/tot*100) if tot else 0
    t = (f"📊 <b>ESTADÍSTICAS GLOBALES</b>\n━━━━━━━━━━━━━━━━━━━━\n"
         f"🎯 Aciertos: <b>{a}</b>\n❌ Fallos: <b>{f}</b>\n⏳ Pend: <b>{p}</b>\n"
         f"📈 Efectividad: <b>{pct:.1f}%</b>\n━━━━━━━━━━━━━━━━━━━━\n\n")
    if pm:
        t += "📋 <b>Por mercado:</b>\n"
        for m, ok, ko in pm:
            tt = ok + ko; pp = (ok/tt*100) if tt else 0
            t += f"  • {esc(m)}: {ok}✅ / {ko}❌ ({pp:.0f}%)\n"
        t += "\n"
    if top:
        t += "🏆 <b>Top usuarios:</b>\n"
        for i, (uid, un, ok, ko) in enumerate(top, 1):
            tt = ok + ko; pp = (ok/tt*100) if tt else 0
            t += f"  {i}. @{esc(un or f'user_{uid}')}: {ok}/{ko} ({pp:.0f}%)\n"
    if len(t) > 4000: t = t[:3950] + "…"
    await update.message.reply_text(t, parse_mode="HTML")

async def cmd_verificar(update, context):
    if update.effective_user.id != ADMIN_ID: return
    await update.message.reply_text("🔍 Verificando...")
    try:
        await job_verificar_predicciones(context)
        await update.message.reply_text("✅ OK")
    except Exception as e:
        await update.message.reply_text(f"❌ {esc(str(e))}", parse_mode="HTML")

async def cmd_limpiar_premium(update, context):
    if update.effective_user.id != ADMIN_ID: return
    limite = datetime.now() + timedelta(days=365)
    anom = []
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT user_id, username, premium_hasta FROM usuarios_autorizados WHERE premium_hasta IS NOT NULL AND user_id != %s", (ADMIN_ID,))
            for uid, un, ph in cur.fetchall():
                try:
                    if datetime.fromisoformat(ph) > limite:
                        anom.append((uid, un, (datetime.fromisoformat(ph) - datetime.now()).days))
                except: pass
    except Exception as e:
        await update.message.reply_text(f"❌ {esc(str(e))}", parse_mode="HTML"); return
    if not anom:
        await update.message.reply_text("✅ Sin anomalías."); return
    t = f"⚠️ <b>{len(anom)} usuarios &gt;365d:</b>\n\n"
    for uid, un, d in anom[:20]: t += f"• {code(uid)} — {d}d\n"
    t += "\n¿Resetear?"
    kb = [[InlineKeyboardButton("✅ Sí", callback_data="limpiar:confirmar"),
           InlineKeyboardButton("❌ No", callback_data="limpiar:cancelar")]]
    await update.message.reply_text(t, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def limpiar_cb(update, context):
    q = update.callback_query
    if q.from_user.id != ADMIN_ID:
        await q.answer("⛔", show_alert=True); return
    await q.answer()
    if q.data.endswith(":cancelar"):
        await q.edit_message_text("Cancelado."); return
    limite = datetime.now() + timedelta(days=365); ahora = datetime.now().isoformat(); r = 0
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT user_id, premium_hasta FROM usuarios_autorizados WHERE premium_hasta IS NOT NULL AND user_id != %s", (ADMIN_ID,))
            for uid, ph in cur.fetchall():
                try:
                    if datetime.fromisoformat(ph) > limite:
                        cur.execute("UPDATE usuarios_autorizados SET premium_hasta=%s WHERE user_id=%s", (ahora, uid))
                        r += 1
                except: pass
    except Exception as e:
        await q.edit_message_text(f"❌ {esc(str(e))}", parse_mode="HTML"); return
    _invalidar_auth()
    await q.edit_message_text(f"✅ {r} reseteados", parse_mode="HTML")

# ============================================================================
# LIGA → MATCH → ANALISIS
# ============================================================================
async def liga_cb(update, context):
    q = update.callback_query; await q.answer()
    cid = q.data.split(":")[1]; st(q.from_user.id)["liga"] = cid
    await q.edit_message_text(f"⏳ Dame un momento, estoy buscando partidos de {esc(COMPETICIONES[cid])}...", parse_mode="HTML")
    try: partidos, origen = await asyncio.to_thread(get_partidos_por_jornada, cid, 10)
    except Exception as e:
        await q.edit_message_text(f"❌ Uy, algo falló: {esc(str(e))}", parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️", callback_data="menu:predecir")]])); return
    if not partidos:
        await q.edit_message_text(f"No encontré partidos ({esc(origen)}). Prueba otro torneo.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️", callback_data="menu:predecir")]])); return
    kb = []
    for m in partidos:
        h = m['homeTeam'].get('name') or m['homeTeam'].get('shortName', '?')
        a = m['awayTeam'].get('name') or m['awayTeam'].get('shortName', '?')
        hora = ajustar_fecha_iso(m['utcDate'])
        st_m = m.get('status', ''); suf = ""
        if st_m in ('IN_PLAY','PAUSED'): suf = " 🔴"
        elif st_m == 'FINISHED': suf = " ✅"
        elif st_m in ('SCHEDULED','TIMED'): suf = " ⏳"
        kb.append([InlineKeyboardButton(f"{h} vs {a} · {hora}{suf}", callback_data=f"match:{m['id']}")])
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")])
    await q.edit_message_text(f"⚽ <b>{esc(origen).capitalize()}</b> — {esc(COMPETICIONES[cid])}\n\nElige un partido y lo analizo.",
                                parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def match_cb(update, context):
    q = update.callback_query; await q.answer()
    mid = int(q.data.split(":")[1]); cid = st(q.from_user.id).get("liga")
    await q.edit_message_text("⏳ Analizando el partido, dame unos segundos...", parse_mode="HTML")
    try:
        match = await asyncio.to_thread(_get_match, mid)
        if not match: raise Exception("No encontrado")
    except Exception as e:
        await q.edit_message_text(f"❌ No pude cargar el partido: {esc(str(e))}", parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️", callback_data=f"liga:{cid}")]])); return
    info = {
        "match_id": mid, "home_id": match['homeTeam']['id'], "away_id": match['awayTeam']['id'],
        "home": match['homeTeam'].get('name') or match['homeTeam'].get('shortName', '?'),
        "away": match['awayTeam'].get('name') or match['awayTeam'].get('shortName', '?'),
        "fecha": ajustar_fecha_mostrar(match['utcDate']),
        "liga": cid, "liga_nombre": COMPETICIONES.get(cid, "?"),
        "status": match.get('status', ''),
    }
    st(q.from_user.id)["info"] = info
    if info['status'] == 'FINISHED':
        await q.edit_message_text("⚠️ Este partido ya terminó. No puedo analizarlo para apostar.",
                                    parse_mode="HTML",
                                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️", callback_data=f"liga:{cid}")]])); return
    try:
        res = await asyncio.to_thread(_predecir, info)
        prob, sl, sv, h2h = res
        info['home_stats'] = sl; info['away_stats'] = sv; info['h2h'] = h2h
        st(q.from_user.id)["prob"] = prob
        st(q.from_user.id)["info"] = info
    except Exception as e:
        await q.edit_message_text(f"❌ No pude analizarlo: {code(esc(str(e)))}",
                                    parse_mode="HTML",
                                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️", callback_data=f"liga:{cid}")]])); return
    try:
        png = await asyncio.to_thread(generar_png_analisis, info, prob)
    except Exception as e:
        await q.edit_message_text(f"⚠️ El PNG falló: {esc(str(e))}", parse_mode="HTML"); return
    maxp = max(prob['1'], prob['X'], prob['2'])
    pred = f"🏠 {info['home']}" if maxp == prob['1'] else (f"✈️ {info['away']}" if maxp == prob['2'] else "🤝 Empate")
    conf = "ALTA" if maxp > 50 else ("MEDIA" if maxp > 40 else "BAJA")
    texto = (
        f"👋 Listo, aquí está mi análisis.\n\n"
        f"🏆 <b>{esc(info['home'])} vs {esc(info['away'])}</b>\n"
        f"📅 {esc(info['fecha'])} · {esc(info['liga_nombre'])}\n\n"
        f"🔮 <b>{esc(pred)}</b> ({maxp:.1f}%) · Confianza: <b>{conf}</b>\n\n"
        f"⚽ Goles FT: <b>{prob['goles_total_medio']:.2f}</b> · HT: <b>{prob['ht_goles_medio']:.2f}</b>\n"
        f"📈 Over 2.5: {prob['over_25']:.0f}%  ·  BTTS: {prob['ambos_marcan']:.0f}%\n\n"
        f"💡 ¿Apostaste en tu casa? Regístralo y te aviso cuando termine."
    )
    kb = [
        [InlineKeyboardButton("💰 Registrar apuesta", callback_data="reg:apuesta"),
         InlineKeyboardButton("⚽ Otro partido", callback_data="menu:predecir")],
        [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await context.bot.send_photo(chat_id=q.from_user.id, photo=png, caption=texto,
                                  parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    try: await q.delete_message()
    except: pass

async def registrar_apuesta_cb(update, context):
    q = update.callback_query; await q.answer()
    info = st(q.from_user.id).get("info"); prob = st(q.from_user.id).get("prob")
    if not info or not prob:
        await q.edit_message_caption(caption="❌ Sesión expirada. Usa /start", parse_mode="HTML"); return
    texto = (f"💰 <b>Registremos tu apuesta</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
             f"🏆 <b>{esc(info['home'])} vs {esc(info['away'])}</b>\n\n"
             f"⚠️ <b>Antes de continuar, ten en cuenta:</b>\n\n"
             f"• Las cuotas son <b>cálculos aproximados</b> de mi modelo\n"
             f"• Son Full Match (90 min)\n"
             f"• <b>No son oficiales</b> de ninguna casa\n"
             f"• <b>No soy casa de apuestas</b>. Juega con conciencia.\n\n"
             f"👉 <b>¿En qué mercado apostaste?</b>")
    kb = [
        [InlineKeyboardButton("⚽ 1X2 FT", callback_data="mkt:1X2"),
         InlineKeyboardButton("⏱ 1X2 HT", callback_data="mkt:1X2_HT")],
        [InlineKeyboardButton("🔀 Doble", callback_data="mkt:DOBLE"),
         InlineKeyboardButton("🥅 BTTS", callback_data="mkt:BTTS")],
        [InlineKeyboardButton("⚽ O/U 0.5", callback_data="mkt:GOLES_05"),
         InlineKeyboardButton("⚽ O/U 1.5", callback_data="mkt:GOLES_15")],
        [InlineKeyboardButton("⚽ O/U 2.5", callback_data="mkt:GOLES_25"),
         InlineKeyboardButton("⚽ O/U 3.5", callback_data="mkt:GOLES_35")],
        [InlineKeyboardButton("⏰ HT 0.5", callback_data="mkt:GOLES_HT_05"),
         InlineKeyboardButton("⏰ HT 1.5", callback_data="mkt:GOLES_HT_15")],
        [InlineKeyboardButton("🚫 Win Nil", callback_data="mkt:WIN_NIL"),
         InlineKeyboardButton("💰 DNB", callback_data="mkt:DNB")],
        [InlineKeyboardButton("⚖️ AH Local -1", callback_data="mkt:AH_L_M1"),
         InlineKeyboardButton("⚖️ AH Visit -1", callback_data="mkt:AH_V_M1")],
        [InlineKeyboardButton("🔄 HT/FT", callback_data="mkt:HTFT")],
        [InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")],
    ]
    try: await q.edit_message_caption(caption=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    except: await context.bot.send_message(chat_id=q.from_user.id, text=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def mkt_cb(update, context):
    q = update.callback_query; await q.answer()
    mkey = q.data.split(":")[1]
    info = st(q.from_user.id).get("info"); prob = st(q.from_user.id).get("prob")
    if not info or not prob:
        await q.edit_message_caption(caption="❌ Sesión expirada. Usa /start", parse_mode="HTML"); return
    cfg = MERCADOS.get(mkey)
    if not cfg: return
    kb = []
    opciones = cfg['opciones']
    if mkey == 'HTFT':
        for i in range(0, len(opciones), 3):
            row = []
            for k, t, fn in opciones[i:i+3]:
                p = fn(prob); cuota = prob_a_cuota(p)
                row.append(InlineKeyboardButton(f"{t} @{cuota:.2f}", callback_data=f"sel:{mkey}:{k}"))
            kb.append(row)
    else:
        for i in range(0, len(opciones), 2):
            row = []
            for k, t, fn in opciones[i:i+2]:
                p = fn(prob); cuota = prob_a_cuota(p)
                row.append(InlineKeyboardButton(f"{t} @{cuota:.2f}", callback_data=f"sel:{mkey}:{k}"))
            kb.append(row)
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="reg:apuesta")])
    texto = (f"📊 <b>{esc(cfg['titulo'])}</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
             f"🏆 {esc(info['home'])} vs {esc(info['away'])}\n\n"
             f"<i>Cuotas aproximadas · Full Match 90 min</i>\n\n"
             f"<b>¿Cuál fue tu apuesta?</b>")
    try: await q.edit_message_caption(caption=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    except: await context.bot.send_message(chat_id=q.from_user.id, text=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def sel_cb(update, context):
    q = update.callback_query; await q.answer("✅ Apuesta registrada")
    parts = q.data.split(":")
    if len(parts) != 3: return
    mkey, skey = parts[1], parts[2]
    info = st(q.from_user.id).get("info"); prob = st(q.from_user.id).get("prob")
    if not info or not prob:
        await q.edit_message_caption(caption="❌ Expirada", parse_mode="HTML"); return
    cfg = MERCADOS.get(mkey)
    if not cfg: return
    p_sel = prob_de_seleccion(mkey, skey, prob)
    cuota = prob_a_cuota(p_sel)
    pid = guardar_prediccion({
        "user_id": q.from_user.id, "username": q.from_user.username,
        "match_id": info['match_id'], "liga": info['liga'], "liga_nombre": info['liga_nombre'],
        "local": info['home'], "visitante": info['away'], "fecha": info['fecha'],
        "prob_local": prob['1'], "prob_empate": prob['X'], "prob_visitante": prob['2'],
        "prob_over15": prob['over_15'], "prob_over25": prob['over_25'], "prob_over35": prob['over_35'],
        "prob_ambos": prob['ambos_marcan'], "xg_local": prob['xg_local'], "xg_visitante": prob['xg_visitante'],
        "goles_total": prob['goles_total_medio'], "mercado": mkey, "seleccion": skey,
        "cuota": cuota, "prob_seleccion": p_sel,
    })
    lbl = next((t for k, t, _ in cfg['opciones'] if k == skey), skey)
    texto = (f"✅ <b>Apuesta registrada</b>\n━━━━━━━━━━━━━━━━━━━━\n"
             f"🏆 <b>{esc(info['home'])} vs {esc(info['away'])}</b>\n📅 {esc(info['fecha'])}\n\n"
             f"📊 <b>{esc(cfg['titulo'])}</b>\n👉 {esc(lbl)}\n"
             f"💰 Cuota (aprox.): <b>{cuota}</b>\n📈 Probabilidad: <b>{p_sel:.1f}%</b>\n\n"
             f"🆔 #{pid}\n\n"
             f"<i>⚠️ Cuota aproximada · Full Match 90 min\nPuede variar según tu casa.</i>\n\n"
             f"Te aviso en cuanto termine el partido. Puedes seguirla con /misapuestas")
    kb = [[InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds"),
           InlineKeyboardButton("⚽ Otra", callback_data="menu:predecir")],
          [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]
    try: await q.edit_message_caption(caption=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    except: await context.bot.send_message(chat_id=q.from_user.id, text=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    if GRUPO_ID:
        try:
            un = esc(q.from_user.username or q.from_user.first_name or "usuario")
            await context.bot.send_message(chat_id=GRUPO_ID,
                text=f"🆕 <b>Apuesta</b>\n👤 @{un}\n{esc(info['home'])} vs {esc(info['away'])}\n{esc(cfg['titulo'])} → {esc(lbl)}\nCuota: <b>{cuota}</b>",
                parse_mode="HTML")
        except: pass

def _predecir(info):
    cid = info['liga']
    sl = obtener_stats_equipo(info['home_id'], cid, 'home')
    if not sl: raise Exception(f"Sin stats de {info['home']}")
    sv = obtener_stats_equipo(info['away_id'], cid, 'away')
    if not sv: raise Exception(f"Sin stats de {info['away']}")
    h2h = obtener_h2h(info['home_id'], info['away_id'], cid, limite=10)
    sim = SimuladorMontecarlo(20000)
    return sim.ejecutar(sl, sv, h2h), sl, sv, h2h

# ============================================================================
# MISPEDIDAS CON SEGUIMIENTO EN VIVO
# ============================================================================
async def mostrar_mispreds(q):
    user_id = q.from_user.id
    rows = predicciones_user(user_id, 10)
    if not rows:
        await q.edit_message_text(
            "📋 <b>Aún no tienes apuestas registradas.</b>\n\n"
            "Analiza un partido, registra tu apuesta y la sigo por ti.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⚽ Analizar", callback_data="menu:predecir")],
                [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]
            ]))
        return
    
    await q.edit_message_text("⏳ Consultando estado de tus apuestas en tiempo real...", parse_mode="HTML")
    
    texto = "📋 <b>Tus apuestas en vivo</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    
    for r in rows:
        pid, loc, vis, f, mk, sk, cu, ps, est, ln, mid = r
        cfg = MERCADOS.get(mk, {})
        lbl = next((x[1] for x in cfg.get('opciones',[]) if x[0]==sk), sk)
        
        if est == 'pendiente' and mid:
            estado_partido = await asyncio.to_thread(obtener_estado_partido, mid)
            estado_txt = formatear_estado_apuesta(estado_partido, f)
        elif est == 'acierto':
            estado_txt = "✅ <b>ACERTASTE</b>"
        elif est == 'fallo':
            estado_txt = "❌ <b>FALLASTE</b>"
        else:
            estado_txt = "❓ Desconocido"
        
        emoji = {"pendiente":"⏳","acierto":"✅","fallo":"❌"}.get(est,"❓")
        texto += (f"\n{emoji} <b>#{pid}</b> — {esc(loc)} vs {esc(vis)}\n"
                  f"  📊 {esc(cfg.get('corto',mk))}: {esc(lbl)} @ {cu}\n"
                  f"  {estado_txt}\n")
    
    kb = [
        [InlineKeyboardButton("🔄 Actualizar", callback_data="menu:mispreds"),
         InlineKeyboardButton("⚽ Nueva", callback_data="menu:predecir")],
        [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await q.edit_message_text(texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def cmd_mispreds(update, context):
    user_id = update.effective_user.id
    rows = predicciones_user(user_id, 10)
    if not rows:
        await update.message.reply_text(
            "📋 <b>Aún no tienes apuestas registradas.</b>\n\n"
            "Analiza un partido, registra tu apuesta y la sigo por ti.\n\n"
            "Usa /start",
            parse_mode="HTML")
        return
    
    await update.message.reply_text("⏳ Consultando estado de tus apuestas...", parse_mode="HTML")
    
    texto = "📋 <b>Tus apuestas en vivo</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    
    for r in rows:
        pid, loc, vis, f, mk, sk, cu, ps, est, ln, mid = r
        cfg = MERCADOS.get(mk, {})
        lbl = next((x[1] for x in cfg.get('opciones',[]) if x[0]==sk), sk)
        
        if est == 'pendiente' and mid:
            estado_partido = await asyncio.to_thread(obtener_estado_partido, mid)
            estado_txt = formatear_estado_apuesta(estado_partido, f)
        elif est == 'acierto':
            estado_txt = "✅ <b>ACERTASTE</b>"
        elif est == 'fallo':
            estado_txt = "❌ <b>FALLASTE</b>"
        else:
            estado_txt = "❓"
        
        emoji = {"pendiente":"⏳","acierto":"✅","fallo":"❌"}.get(est,"❓")
        texto += (f"\n{emoji} <b>#{pid}</b> — {esc(loc)} vs {esc(vis)}\n"
                  f"  📊 {esc(cfg.get('corto',mk))}: {esc(lbl)} @ {cu}\n"
                  f"  {estado_txt}\n")
    
    kb = [
        [InlineKeyboardButton("🔄 Actualizar", callback_data="menu:mispreds"),
         InlineKeyboardButton("⚽ Nueva", callback_data="menu:predecir")],
        [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await update.message.reply_text(texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

# ============================================================================
# RESUMEN Y OTROS
# ============================================================================
async def mostrar_resumen(q):
    a, f, p = resumen_user(q.from_user.id)
    tot = a + f; pct = (a/tot*100) if tot else 0
    t = (f"📈 <b>Tu resumen</b>\n━━━━━━━━━━━━━━━━━━━━\n"
         f"✅ Aciertos: {a}\n❌ Fallos: {f}\n⏳ Pendientes: {p}\n"
         f"🎯 Efectividad: <b>{pct:.1f}%</b> ({tot})")
    kb = [[InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds")],
          [InlineKeyboardButton("🏠", callback_data="menu:main")]]
    await q.edit_message_text(t, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def cmd_resumen(update, context):
    a, f, p = resumen_user(update.effective_user.id)
    tot = a + f; pct = (a/tot*100) if tot else 0
    await update.message.reply_text(f"📈 ✅{a} · ❌{f} · ⏳{p}\n🎯 {pct:.1f}%", parse_mode="HTML")

async def cmd_ligas(update, context):
    items = list(COMPETICIONES.items())
    kb = []
    for i in range(0, len(items), 2):
        row = [InlineKeyboardButton(n, callback_data=f"liga:{c}") for c, n in items[i:i+2]]
        kb.append(row)
    kb.append([InlineKeyboardButton("🏠", callback_data="menu:main")])
    await update.message.reply_text("🏆 <b>¿Qué torneo te interesa?</b>", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

async def cmd_ayuda(update, context):
    await update.message.reply_text(
        "ℹ️ <b>Comandos de MaxStats</b>\n/start — Empezar\n/ligas — Torneos\n/misapuestas — Tus apuestas en vivo\n"
        "/mispredicciones — Alias de /misapuestas\n/resumen — Historial\n/premium — Pagar\n/mipremium — Tu estado\n/whoami — Tu ID\n"
        "/terminos — T&C\n\n👑 <b>Admin:</b> /statsgeneral /verificar /limpiar_premium /modotest /dbinfo\n"
        "🧪 /modotest on | /modotest off",
        parse_mode="HTML")

async def cmd_about(update, context):
    await update.message.reply_text(
        "🏆 <b>MaxStats</b>\n\n"
        "👋 Soy Max, tu analista de confianza.\n\n"
        "📊 Modelo Dixon-Coles con factores\n"
        "🎯 14 mercados: 1X2, HT, hándicap, correct score\n"
        "✅ Verificación automática\n"
        "📺 Seguimiento en vivo de tus apuestas\n"
        "🌐 Datos: Football-Data.org\n\n"
        f"💵 {PRECIO_CUP} CUP / {DIAS_SUSCRIPCION} días\n\n"
        "⚠️ No soy casa de apuestas. Juega con conciencia.",
        parse_mode="HTML")

async def cmd_whoami(update, context):
    u = update.effective_user; estado = estado_suscripcion(u.id)
    if estado == "admin": i = "👑 Admin"
    elif estado == "activo": i = f"💎 Premium · ⏳ {texto_tiempo_restante(u.id)}"
    elif estado == "expirado": i = "⚠️ Expirado"
    else: i = "❌ No autorizado"
    modo = "\n🧪 Modo test" if (ADMIN_ID and u.id == ADMIN_ID and modo_test_activo()) else ""
    tyc = "✅" if ha_aceptado_terminos(u.id) else "❌"
    await update.message.reply_text(
        f"👤 <b>Tu info</b>\n\n🆔 {code(u.id)}\n📛 @{esc(u.username or 'N/A')}\n"
        f"🔑 {i}{modo}\n📜 T&C: {tyc}",
        parse_mode="HTML")

# ============================================================================
# MAIN
# ============================================================================
def main():
    if not TELEGRAM_TOKEN: log("❌ Faltan tokens"); return
    if not FD_KEY: return
    if not DATABASE_URL: return
    init_pool(); init_db(); init_usuarios_autorizados()
    log(f"👑 Admin: {ADMIN_ID} | 💵 {PRECIO_CUP} CUP/{DIAS_SUSCRIPCION}d")
    log(f"📊 Dixon-Coles rho={RHO_DC} + forma + posición + H2H + HT")
    log(f"🕐 Ajuste de hora: -4h en TODOS los partidos mostrados")
    log(f"📺 Seguimiento en vivo en /misapuestas")
    log(f"🏆 {len(COMPETICIONES)} ligas disponibles")
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(MessageHandler(filters.ALL, auth_middleware), group=-1)
    app.add_handler(CallbackQueryHandler(auth_middleware), group=-1)
    for cmd, fn in [("start", cmd_start), ("menu", cmd_start), ("terminos", cmd_terminos),
                     ("ligas", cmd_ligas), ("mispredicciones", cmd_mispreds), ("misapuestas", cmd_mispreds),
                     ("resumen", cmd_resumen),
                     ("premium", cmd_premium), ("mipremium", cmd_mipremium), ("whoami", cmd_whoami),
                     ("ayuda", cmd_ayuda), ("about", cmd_about), ("adduser", cmd_adduser),
                     ("removeuser", cmd_removeuser), ("listusers", cmd_listusers), ("pendientes", cmd_pendientes),
                     ("aprobar", cmd_aprobar), ("rechazar", cmd_rechazar), ("modotest", cmd_modotest),
                     ("dbinfo", cmd_dbinfo), ("statsgeneral", cmd_statsgeneral), ("verificar", cmd_verificar),
                     ("limpiar_premium", cmd_limpiar_premium)]:
        app.add_handler(CommandHandler(cmd, fn))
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
        app.job_queue.run_repeating(job_verificar_predicciones,
                                     interval=VERIFICAR_INTERVALO_MIN * 60, first=30)
    log("🤖 MaxStats corriendo")
    app.run_polling()

if __name__ == "__main__":
    main()
