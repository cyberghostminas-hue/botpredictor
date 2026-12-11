#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🏆 ANALIZADOR DE APUESTAS PRO — Bot de Telegram (con seguridad)
API: Football-Data.org | Cache SQLite | PNG con matplotlib | Allowlist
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
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
ALLOWED_USERS_ENV = os.getenv("ALLOWED_USERS", "")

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
        prediccion TEXT,
        confianza TEXT,
        creada_en TEXT,
        estado TEXT DEFAULT 'pendiente',
        marcada_por INTEGER,
        marcada_en TEXT
    );
    """)
    conn.commit()
    conn.close()


def init_usuarios_autorizados():
    """Crea la tabla de autorizados y siembra desde ALLOWED_USERS (solo 1ª vez)."""
    conn = sqlite3.connect(DB_PATH)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS usuarios_autorizados (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        nombre TEXT,
        added_by INTEGER,
        added_at TEXT
    );
    """)
    conn.commit()

    count = conn.execute("SELECT COUNT(*) FROM usuarios_autorizados").fetchone()[0]

    if count == 0 and ALLOWED_USERS_ENV:
        log("🔧 Primera ejecución: sembrando usuarios desde ALLOWED_USERS")
        for uid_str in ALLOWED_USERS_ENV.split(","):
            uid_str = uid_str.strip()
            if not uid_str:
                continue
            try:
                uid = int(uid_str)
                conn.execute(
                    "INSERT OR IGNORE INTO usuarios_autorizados "
                    "(user_id, added_by, added_at) VALUES (?, 0, ?)",
                    (uid, datetime.now().isoformat())
                )
            except ValueError:
                log(f"⚠️ ID inválido en ALLOWED_USERS: {uid_str}")
        conn.commit()

    # Admin siempre asegurado en la tabla
    if ADMIN_ID:
        conn.execute(
            "INSERT OR IGNORE INTO usuarios_autorizados "
            "(user_id, added_by, added_at) VALUES (?, 0, ?)",
            (ADMIN_ID, datetime.now().isoformat())
        )
        conn.commit()

    total = conn.execute("SELECT COUNT(*) FROM usuarios_autorizados").fetchone()[0]
    log(f"👥 Usuarios autorizados en DB: {total}")
    conn.close()


def es_autorizado(user_id):
    """True si el user_id está en la allowlist o es el admin."""
    if ADMIN_ID and user_id == ADMIN_ID:
        return True
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute(
        "SELECT 1 FROM usuarios_autorizados WHERE user_id = ?", (user_id,)
    ).fetchone()
    conn.close()
    return row is not None


def agregar_usuario(user_id, username, nombre, added_by):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        INSERT OR REPLACE INTO usuarios_autorizados
        (user_id, username, nombre, added_by, added_at)
        VALUES (?, ?, ?, ?, ?)
    """, (user_id, username, nombre, added_by, datetime.now().isoformat()))
    conn.commit()
    conn.close()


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
        SELECT user_id, username, nombre, added_at
        FROM usuarios_autorizados ORDER BY added_at DESC
    """).fetchall()
    conn.close()
    return rows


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
            xg_local, xg_visitante, goles_total, prediccion, confianza, creada_en, estado
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pendiente')
    """, (
        p['user_id'], p.get('username'), p['match_id'], p['liga'], p['liga_nombre'],
        p['local'], p['visitante'], p['fecha'],
        p['prob_local'], p['prob_empate'], p['prob_visitante'],
        p['prob_over25'], p['prob_ambos'],
        p['xg_local'], p['xg_visitante'], p['goles_total'],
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
# MIDDLEWARE DE AUTORIZACIÓN
# ============================================================================
async def auth_middleware(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Se ejecuta ANTES que cualquier handler (group=-1).
    Si el usuario no está autorizado, responde y detiene la propagación.
    """
    user = update.effective_user
    if not user:
        raise ApplicationHandlerStop

    # Admin siempre pasa (fail-safe aunque la DB falle)
    if ADMIN_ID and user.id == ADMIN_ID:
        return

    try:
        autorizado = es_autorizado(user.id)
    except Exception as e:
        log(f"⚠️ Error verificando autorización user={user.id}: {e}")
        autorizado = False

    if not autorizado:
        log(f"⛔ Acceso denegado user_id={user.id} (@{user.username})")
        try:
            if update.message:
                await update.message.reply_text(
                    f"⛔ *Acceso restringido*\n\n"
                    f"🆔 Tu ID: `{user.id}`\n\n"
                    f"Este bot es privado. Copia tu ID y pídele acceso al administrador.",
                    parse_mode="Markdown"
                )
            elif update.callback_query:
                await update.callback_query.answer(
                    "⛔ Acceso restringido. Contacta al admin.",
                    show_alert=True
                )
        except Exception as e:
            log(f"⚠️ No se pudo notificar denegación: {e}")

        raise ApplicationHandlerStop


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


def obtener_matches_equipo(team_id, cid, limite=15):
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


def generar_png(info, prob, pred_id):
    fig = Figure(figsize=(10, 13), facecolor='#0f1923')
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 10); ax.set_ylim(0, 13); ax.axis('off')

    ax.add_patch(Rectangle((0, 12), 10, 1, facecolor='#1a2332'))
    ax.text(5, 12.65, 'PREDICCIÓN', color='white', fontsize=22,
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

    ax.text(5, 3.1, 'MERCADOS', color='white', fontsize=14,
            ha='center', va='center', fontweight='bold')
    y = 2.4
    for label, val in [
        ('Over 1.5', prob['over_15']),
        ('Over 2.5', prob['over_25']),
        ('Over 3.5', prob['over_35']),
        ('Ambos marcan', prob['ambos_marcan']),
    ]:
        ax.text(1.3, y, label, color='#bdc3c7', fontsize=11, ha='left', va='center')
        ax.add_patch(Rectangle((4.8, y-0.12), 3.5, 0.24, facecolor='#2c3e50'))
        ax.add_patch(Rectangle((4.8, y-0.12), 3.5*(val/100), 0.24, facecolor='#3498db'))
        ax.text(8.5, y, f'{val:.1f}%', color='#3498db', fontsize=11,
                ha='right', va='center', fontweight='bold')
        y -= 0.45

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
        f"🎯 Confianza: *{conf}*\n"
        f"🆔 Predicción #{pred_id}"
    )


# ============================================================================
# HANDLERS
# ============================================================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = (
        "🏆 *ANALIZADOR DE APUESTAS PRO*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📊 Probabilidades basadas en stats históricas\n"
        "🎲 20,000 simulaciones Montecarlo\n"
        "🖼️ Imagen profesional por cada predicción\n\n"
        "Elige una opción para empezar:"
    )
    kb = [
        [InlineKeyboardButton("⚽ Predecir partido", callback_data="menu:predecir")],
        [InlineKeyboardButton("📋 Mis predicciones", callback_data="menu:mispreds"),
         InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen")],
        [InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
    ]
    if update.message:
        await update.message.reply_text(texto, parse_mode="Markdown",
                                         reply_markup=InlineKeyboardMarkup(kb))
    else:
        q = update.callback_query
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb))


async def menu_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    accion = q.data.split(":", 1)[1]

    if accion == "main":
        await cmd_start(update, context); return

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
            "  /start → Ver torneos → Partido → Predecir\n\n"
            "📋 *Comandos:*\n"
            "  /start — Menú principal\n"
            "  /menu — Igual que /start\n"
            "  /ligas — Ir directo a torneos\n"
            "  /mispredicciones — Tus últimas 5\n"
            "  /resumen — Tu historial\n"
            "  /resultado <id> ✅|❌ — Marcar resultado\n"
            "  /whoami — Ver tu ID y estado\n"
            "  /ayuda — Esta ayuda\n"
            "  /about — Info del bot\n\n"
            "👑 *Solo admin:*\n"
            "  /adduser <id>\n"
            "  /removeuser <id>\n"
            "  /listusers"
        )
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")]]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb)); return

    if accion == "resumen":
        await mostrar_resumen(q); return

    if accion == "mispreds":
        await mostrar_mispreds(q); return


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
            f"No hay partidos en {COMPETICIONES[cid]} ({origen}).\n"
            "La liga puede estar en pausa o sin calendario.",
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
        f"1/3 Buscando stats de {info['home']}\n"
        f"2/3 Buscando stats de {info['away']}\n"
        f"3/3 Ejecutando 20,000 simulaciones",
        parse_mode="Markdown"
    )

    try:
        prob = await asyncio.to_thread(_predecir, info)
    except Exception as e:
        log(f"❌ Error en _predecir: {e}")
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")]]
        await q.edit_message_text(
            f"❌ *No se pudo predecir*\n\n`{e}`\n\n"
            f"Posibles causas:\n"
            f"• La API no tiene stats suficientes\n"
            f"• Rate limit (espera 1 minuto)\n"
            f"• Liga sin datos esta temporada",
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
        "prediccion": pred,
        "confianza": conf,
    })

    try:
        png = await asyncio.to_thread(generar_png, info, prob, pred_id)
    except Exception as e:
        await q.edit_message_text(f"⚠️ Predicción #{pred_id} guardada, pero falló el PNG: {e}")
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
        f"GF={sl['goles_favor']:.2f} GC={sl['goles_contra']:.2f} | "
        f"{info['away']} {sv['partidos']}P "
        f"GF={sv['goles_favor']:.2f} GC={sv['goles_contra']:.2f}")

    sim = SimuladorMontecarlo(20000)
    return sim.ejecutar(sl, sv)


# ============================================================================
# MARCAR RESULTADO
# ============================================================================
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

    ok = marcar_resultado(pred_id, estado, q.from_user.id)
    if ok:
        emoji = "✅" if estado == "acierto" else "❌"
        await q.answer(f"{emoji} Predicción #{pred_id} marcada como {estado}")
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
        await q.answer("Esta predicción ya fue marcada", show_alert=True)


async def cmd_resultado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or len(context.args) < 2:
        await update.message.reply_text(
            "Uso: `/resultado <id> ✅` o `/resultado <id> ❌`",
            parse_mode="Markdown"); return
    try:
        pred_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("ID inválido"); return

    estado = "acierto" if "✅" in context.args[1] or context.args[1].lower() == "ok" else "fallo"
    pred = get_prediccion_by_id(pred_id)
    if not pred:
        await update.message.reply_text("Predicción no encontrada"); return

    if pred[1] != update.effective_user.id and update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("Solo el dueño o el admin."); return

    if marcar_resultado(pred_id, estado, update.effective_user.id):
        emoji = "✅" if estado == "acierto" else "❌"
        await update.message.reply_text(f"{emoji} Predicción #{pred_id} → {estado}")
    else:
        await update.message.reply_text("Ya fue marcada.")


# ============================================================================
# MISPREDICCIONES / RESUMEN
# ============================================================================
async def mostrar_mispreds(q):
    rows = predicciones_user(q.from_user.id, 5)
    if not rows:
        kb = [[InlineKeyboardButton("⚽ Predecir ahora", callback_data="menu:predecir")],
              [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]
        await q.edit_message_text("📋 *Aún no tienes predicciones.*",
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
        await update.message.reply_text("📋 Aún no tienes predicciones. Usa /start"); return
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
        f"📈 *Tu resumen*\n✅ Aciertos: {a}\n❌ Fallos: {f}\n⏳ Pendientes: {p}\n"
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
        "/start — Menú principal\n/menu — Menú principal\n"
        "/ligas — Torneos disponibles\n/mispredicciones — Tus últimas 5\n"
        "/resumen — Tu historial\n/resultado <id> ✅|❌ — Marcar resultado\n"
        "/whoami — Ver tu ID y estado\n"
        "/ayuda — Esta ayuda\n/about — Info del bot\n\n"
        "👑 *Solo admin:* /adduser /removeuser /listusers",
        parse_mode="Markdown")


async def cmd_about(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🏆 *ANALIZADOR DE APUESTAS PRO*\n\n"
        "📊 Modelo: Montecarlo 20,000 simulaciones\n"
        "🌐 Datos: Football-Data.org\n"
        "💾 Cache SQLite\n"
        "🖼️ PNG con matplotlib\n"
        "🔒 Bot privado (allowlist)\n\n"
        "⚠️ *Disclaimer:* Las predicciones son estimaciones "
        "estadísticas. Ningún modelo acierta siempre.",
        parse_mode="Markdown")


# ============================================================================
# COMANDOS DE SEGURIDAD
# ============================================================================
async def cmd_whoami(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    admin = "✅ Sí" if u.id == ADMIN_ID else "❌ No"
    auth = "✅ Sí" if es_autorizado(u.id) else "❌ No"
    await update.message.reply_text(
        f"👤 *Tu información*\n\n"
        f"🆔 ID: `{u.id}`\n"
        f"📛 Username: @{u.username or 'sin username'}\n"
        f"🔑 Autorizado: {auth}\n"
        f"👑 Admin: {admin}",
        parse_mode="Markdown"
    )


async def cmd_adduser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Solo el admin puede usar este comando.")
        return

    if not context.args:
        await update.message.reply_text(
            "Uso: `/adduser <user_id>`\n\n"
            "💡 El ID lo obtienes del mensaje que el bot le envía al usuario no autorizado, "
            "o con /whoami si ya tiene acceso.",
            parse_mode="Markdown"
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ ID inválido. Debe ser un número.")
        return

    if es_autorizado(target_id) and target_id != ADMIN_ID:
        await update.message.reply_text(f"ℹ️ El usuario `{target_id}` ya estaba autorizado.",
                                         parse_mode="Markdown")
        return

    agregar_usuario(target_id, None, None, update.effective_user.id)
    log(f"➕ Admin añadió user_id={target_id}")
    await update.message.reply_text(
        f"✅ Usuario añadido\n🆔 `{target_id}`\n\n"
        f"Ya puede usar el bot con /start.",
        parse_mode="Markdown"
    )


async def cmd_removeuser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Solo el admin puede usar este comando.")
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
        await update.message.reply_text("⛔ No puedes eliminarte a ti mismo (admin).")
        return

    if quitar_usuario(target_id):
        log(f"➖ Admin quitó user_id={target_id}")
        await update.message.reply_text(f"✅ Usuario `{target_id}` eliminado.",
                                         parse_mode="Markdown")
    else:
        await update.message.reply_text(f"⚠️ El usuario `{target_id}` no estaba autorizado.",
                                         parse_mode="Markdown")


async def cmd_listusers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Solo el admin puede usar este comando.")
        return

    rows = listar_usuarios()
    if not rows:
        await update.message.reply_text("No hay usuarios autorizados (solo el admin).")
        return

    texto = f"👥 *Usuarios autorizados ({len(rows)}):*\n\n"
    for uid, username, nombre, added in rows:
        marca = "👑" if uid == ADMIN_ID else "👤"
        un = f"@{username}" if username else ""
        texto += f"{marca} `{uid}` {un}\n"
        if len(texto) > 3500:
            await update.message.reply_text(texto, parse_mode="Markdown")
            texto = ""
    if texto:
        await update.message.reply_text(texto, parse_mode="Markdown")


# ============================================================================
# MAIN
# ============================================================================
def main():
    if not TELEGRAM_TOKEN:
        log("❌ Falta TELEGRAM_TOKEN en .env"); return
    if not FD_KEY:
        log("❌ Falta FOOTBALL_DATA_KEY en .env"); return
    if not ADMIN_ID:
        log("⚠️ ADMIN_ID no configurado. El bot será inaccesible (fail-closed).")

    init_db()
    init_usuarios_autorizados()

    log(f"🔑 Football-Data key: ...{FD_KEY[-6:]}")
    log(f"👑 Admin: {ADMIN_ID if ADMIN_ID else 'NO CONFIGURADO'}")
    log(f"💾 DB: {DB_PATH}")
    log(f"👥 Grupo: {GRUPO_ID if GRUPO_ID else 'no configurado'}")

    app = Application.builder().token(TELEGRAM_TOKEN).build()

    # 🔒 MIDDLEWARE — group=-1 corre ANTES que todo lo demás
    app.add_handler(MessageHandler(filters.ALL, auth_middleware), group=-1)
    app.add_handler(CallbackQueryHandler(auth_middleware), group=-1)

    # Comandos normales
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("menu", cmd_start))
    app.add_handler(CommandHandler("ligas", cmd_ligas))
    app.add_handler(CommandHandler("mispredicciones", cmd_mispreds))
    app.add_handler(CommandHandler("resumen", cmd_resumen))
    app.add_handler(CommandHandler("resultado", cmd_resultado))
    app.add_handler(CommandHandler("whoami", cmd_whoami))
    app.add_handler(CommandHandler("ayuda", cmd_ayuda))
    app.add_handler(CommandHandler("about", cmd_about))

    # Comandos de admin
    app.add_handler(CommandHandler("adduser", cmd_adduser))
    app.add_handler(CommandHandler("removeuser", cmd_removeuser))
    app.add_handler(CommandHandler("listusers", cmd_listusers))

    # Callbacks
    app.add_handler(CallbackQueryHandler(menu_cb, pattern="^menu:"))
    app.add_handler(CallbackQueryHandler(liga_cb, pattern="^liga:"))
    app.add_handler(CallbackQueryHandler(match_cb, pattern="^match:"))
    app.add_handler(CallbackQueryHandler(crear_cb, pattern="^crear$"))
    app.add_handler(CallbackQueryHandler(mark_cb, pattern="^mark:"))

    log("🤖 Bot corriendo...")
    app.run_polling()


if __name__ == "__main__":
    main()
