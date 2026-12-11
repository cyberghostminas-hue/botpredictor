#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🏆 ANALIZADOR DE APUESTAS PRO — Bot de Telegram (versión profesional)
API: Football-Data.org | Cache SQLite | PNG con matplotlib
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
    Application, CommandHandler, CallbackQueryHandler, ContextTypes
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

_last_call = 0.0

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
        SELECT id, local, visitante, fecha, prediccion, confianza, prob_local, prob_empate,
               prob_visitante, estado, liga_nombre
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
        SELECT id, user_id, local, visitante, prediccion, estado FROM predicciones WHERE id = ?
    """, (pred_id,)).fetchone()
    conn.close()
    return row


# ============================================================================
# API CLIENT CON CACHE
# ============================================================================
def _get(endpoint, params=None, ttl=3600):
    key = endpoint + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    cached = cache_get(key, ttl)
    if cached is not None:
        return cached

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


def get_partidos_hoy(cid):
    hoy = date.today().isoformat()
    return _get(f"competitions/{cid}/matches",
                {"dateFrom": hoy, "dateTo": hoy}, ttl=1800)


def get_partidos_recientes(cid, dias=7):
    hasta = date.today().isoformat()
    desde = (date.today() - timedelta(days=dias)).isoformat()
    return _get(f"competitions/{cid}/matches",
                {"dateFrom": desde, "dateTo": hasta, "status": "FINISHED"}, ttl=3600)


def get_standings(cid):
    return _get(f"competitions/{cid}/standings", ttl=7200)


def get_equipo_matches(team_id, limit=15):
    return _get(f"teams/{team_id}/matches", {"limit": limit, "status": "FINISHED"}, ttl=3600)


# ============================================================================
# STATS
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
        gh = m['score']['fullTime']['home']
        ga = m['score']['fullTime']['away']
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
# PNG GENERATOR (thread-safe)
# ============================================================================
def _trunc(s, n=14):
    return s if len(s) <= n else s[:n-1] + "…"


def generar_png(info, prob, pred_id):
    fig = Figure(figsize=(10, 13), facecolor='#0f1923')
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 13)
    ax.axis('off')

    # HEADER
    ax.add_patch(Rectangle((0, 12), 10, 1, facecolor='#1a2332'))
    ax.text(5, 12.65, 'PREDICCIÓN', color='white', fontsize=22,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 12.15, info['liga_nombre'], color='#7f8c8d', fontsize=12,
            ha='center', va='center')

    # EQUIPOS
    ax.text(2.5, 11.0, _trunc(info['home'], 15), color='#3498db', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 11.0, 'VS', color='#e74c3c', fontsize=15,
            ha='center', va='center', fontweight='bold')
    ax.text(7.5, 11.0, _trunc(info['away'], 15), color='#e74c3c', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 10.3, info['fecha'], color='#7f8c8d', fontsize=10,
            ha='center', va='center')

    # 1X2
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
        ax.text(1.6, y, label, color='white', fontsize=11,
                ha='right', va='center')
        ax.text(8.1, y, f'{val:.1f}%', color=color, fontsize=12,
                ha='left', va='center', fontweight='bold')
        y -= 0.6

    # PREDICCIÓN DESTACADA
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

    # GOLES ESPERADOS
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

    # MERCADOS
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

    # CONFIANZA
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
# TEXTO / FORMATO
# ============================================================================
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
# HANDLERS: MENÚ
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
        await cmd_start(update, context)
        return

    if accion == "predecir":
        kb = [[InlineKeyboardButton(n, callback_data=f"liga:{cid}")]
              for cid, n in COMPETICIONES.items()]
        kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")])
        await q.edit_message_text(
            "🏆 *Elige un torneo*",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        return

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
            "  /ayuda — Esta ayuda\n"
            "  /about — Info del bot\n\n"
            "💡 *Cómo marcar resultados:*\n"
            "En /mispredicciones aparecen botones ✅/❌\n"
            "También puedes responder en el grupo a la predicción con /resultado <id> ✅"
        )
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")]]
        await q.edit_message_text(texto, parse_mode="Markdown",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if accion == "resumen":
        await mostrar_resumen(q)
        return

    if accion == "mispreds":
        await mostrar_mispreds(q)
        return


# ============================================================================
# HANDLERS: LIGA → PARTIDO → PREDECIR
# ============================================================================
async def liga_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cid = q.data.split(":")[1]
    st(q.from_user.id)["liga"] = cid
    await q.edit_message_text(f"⏳ Buscando partidos de hoy en {COMPETICIONES[cid]}...")

    try:
        data = await asyncio.to_thread(get_partidos_hoy, cid)
        partidos = data.get('matches', [])
        origen = "hoy"

        if not partidos:
            await q.edit_message_text("⏳ Sin partidos hoy. Buscando últimos 7 días...")
            data = await asyncio.to_thread(get_partidos_recientes, cid, 7)
            partidos = [m for m in data.get('matches', []) if m.get('status') == 'FINISHED']
            origen = "últimos 7 días"
    except Exception as e:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")]]
        await q.edit_message_text(f"❌ Error API: {e}",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    if not partidos:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")]]
        await q.edit_message_text(
            f"No hay partidos en {COMPETICIONES[cid]} ({origen}).",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        return

    kb = []
    for m in partidos[:10]:
        h = m['homeTeam'].get('name') or m['homeTeam'].get('shortName', '?')
        a = m['awayTeam'].get('name') or m['awayTeam'].get('shortName', '?')
        fecha = m['utcDate'][:16].replace("T", " ")
        kb.append([InlineKeyboardButton(
            f"{h} vs {a}\n{fecha}",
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
        data = await asyncio.to_thread(get_partidos_recientes, cid, 30)
        partidos = data.get('matches', [])
        match = next((m for m in partidos if m['id'] == match_id), None)
        if not match:
            kb = [[InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")]]
            await q.edit_message_text("❌ Partido no encontrado.", reply_markup=InlineKeyboardMarkup(kb))
            return
    except Exception as e:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")]]
        await q.edit_message_text(f"❌ Error: {e}", reply_markup=InlineKeyboardMarkup(kb))
        return

    info = {
        "match_id": match_id,
        "home_id": match['homeTeam']['id'],
        "away_id": match['awayTeam']['id'],
        "home": match['homeTeam'].get('name') or match['homeTeam'].get('shortName', '?'),
        "away": match['awayTeam'].get('name') or match['awayTeam'].get('shortName', '?'),
        "fecha": match['utcDate'][:16].replace("T", " "),
        "liga": cid,
        "liga_nombre": COMPETICIONES[cid],
    }
    st(q.from_user.id)["info"] = info

    kb = [
        [InlineKeyboardButton("✅ Crear predicción", callback_data="crear")],
        [InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")],
    ]
    await q.edit_message_text(
        f"🏆 *{info['home']} vs {info['away']}*\n"
        f"📅 {info['fecha']}\n"
        f"🏆 {info['liga_nombre']}\n\n"
        f"¿Crear predicción?",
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
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

    await q.edit_message_text("⏳ Calculando predicción (~10s)...")

    try:
        prob = await asyncio.to_thread(_predecir, info)
    except Exception as e:
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:predecir")]]
        await q.edit_message_text(f"❌ Error predicción: {e}",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return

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

    # Enviar al grupo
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
            print(f"No se pudo enviar al grupo: {e}")


def _predecir(info):
    home_data = get_equipo_matches(info['home_id'], 15)
    home_matches = home_data.get('matches', [])
    sl = stats_desde_matches(home_matches, info['home_id'], 'home')

    away_data = get_equipo_matches(info['away_id'], 15)
    away_matches = away_data.get('matches', [])
    sv = stats_desde_matches(away_matches, info['away_id'], 'away')

    if not sl or sl['partidos'] < 3:
        standings = get_standings(info['liga'])
        sl = stats_desde_standings(standings, info['home_id']) or sl
    if not sv or sv['partidos'] < 3:
        standings = get_standings(info['liga'])
        sv = stats_desde_standings(standings, info['away_id']) or sv

    if not sl or not sv:
        raise Exception("No hay suficientes datos para este partido.")

    sim = SimuladorMontecarlo(20000)
    return sim.ejecutar(sl, sv)


# ============================================================================
# HANDLERS: MARCAR RESULTADO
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
        await q.answer("Predicción no encontrada", show_alert=True)
        return

    ok = marcar_resultado(pred_id, estado, q.from_user.id)
    if ok:
        emoji = "✅" if estado == "acierto" else "❌"
        await q.answer(f"{emoji} Predicción #{pred_id} marcada como {estado}")
        # Editar mensaje original sin botones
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
            parse_mode="Markdown"
        )
        return
    try:
        pred_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("ID inválido")
        return

    estado = "acierto" if "✅" in context.args[1] or context.args[1].lower() == "ok" else "fallo"
    pred = get_prediccion_by_id(pred_id)
    if not pred:
        await update.message.reply_text("Predicción no encontrada")
        return

    # Permitir solo al dueño o al admin
    if pred[1] != update.effective_user.id and update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("Solo el dueño o el admin pueden marcar esta predicción.")
        return

    if marcar_resultado(pred_id, estado, update.effective_user.id):
        emoji = "✅" if estado == "acierto" else "❌"
        await update.message.reply_text(f"{emoji} Predicción #{pred_id} marcada como {estado}")
    else:
        await update.message.reply_text("Esta predicción ya fue marcada.")


# ============================================================================
# HANDLERS: MISPREDICCIONES Y RESUMEN
# ============================================================================
async def mostrar_mispreds(q):
    rows = predicciones_user(q.from_user.id, 5)
    if not rows:
        kb = [[InlineKeyboardButton("⚽ Predecir ahora", callback_data="menu:predecir")],
              [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]
        await q.edit_message_text(
            "📋 *Aún no tienes predicciones.*\n\nEmpieza con /predecir",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        return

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

        texto += (
            f"\n{emoji} *#{pid}* — {local} vs {away}\n"
            f"     {fecha} · {liga_nombre}\n"
            f"     {pred_txt} · {conf}\n"
        )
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

    texto = (
        f"📈 *TU RESUMEN*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"✅ Aciertos: *{a}*\n"
        f"❌ Fallos: *{f}*\n"
        f"⏳ Pendientes: *{p}*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Efectividad: *{pct:.1f}%* ({total} verificadas)"
    )
    kb = [
        [InlineKeyboardButton("📋 Mis predicciones", callback_data="menu:mispreds")],
        [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await q.edit_message_text(texto, parse_mode="Markdown",
                               reply_markup=InlineKeyboardMarkup(kb))


async def cmd_mispreds(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Creamos un query fake: usamos un helper que envía mensaje nuevo
    rows = predicciones_user(update.effective_user.id, 5)
    if not rows:
        await update.message.reply_text("📋 Aún no tienes predicciones. Usa /predecir")
        return
    texto = "📋 *Tus últimas predicciones:*\n━━━━━━━━━━━━━━━━━━━━\n"
    kb = []
    for r in rows:
        pid, local, away, fecha, pred, conf, pl, pe, pv, estado, liga_nombre = r
        emoji = {"pendiente": "⏳", "acierto": "✅", "fallo": "❌"}.get(estado, "❓")
        texto += (
            f"\n{emoji} *#{pid}* — {local} vs {away}\n"
            f"     {fecha} · {liga_nombre}\n"
        )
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
        f"📈 *Tu resumen*\n"
        f"✅ Aciertos: {a}\n"
        f"❌ Fallos: {f}\n"
        f"⏳ Pendientes: {p}\n"
        f"🎯 Efectividad: {pct:.1f}%",
        parse_mode="Markdown"
    )


async def cmd_ligas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = [[InlineKeyboardButton(n, callback_data=f"liga:{cid}")]
          for cid, n in COMPETICIONES.items()]
    kb.append([InlineKeyboardButton("🏠 Menú", callback_data="menu:main")])
    await update.message.reply_text(
        "🏆 *Elige un torneo*",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb)
    )


async def cmd_ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ *COMANDOS*\n"
        "/start — Menú principal\n"
        "/menu — Menú principal\n"
        "/ligas — Torneos disponibles\n"
        "/mispredicciones — Tus últimas 5\n"
        "/resumen — Tu historial\n"
        "/resultado <id> ✅|❌ — Marcar resultado\n"
        "/ayuda — Esta ayuda\n"
        "/about — Info del bot",
        parse_mode="Markdown"
    )


async def cmd_about(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🏆 *ANALIZADOR DE APUESTAS PRO*\n\n"
        "📊 Modelo: Montecarlo 20,000 simulaciones\n"
        "🌐 Datos: Football-Data.org\n"
        "💾 Cache SQLite\n"
        "🖼️ PNG generado con matplotlib\n\n"
        "⚠️ *Disclaimer:* Las predicciones son estimaciones "
        "estadísticas. Ningún modelo acierta siempre. "
        "Usa esta herramienta como apoyo, no como garantía.",
        parse_mode="Markdown"
    )


# ============================================================================
# MAIN
# ============================================================================
def main():
    if not TELEGRAM_TOKEN:
        print("❌ Falta TELEGRAM_TOKEN en .env")
        return
    if not FD_KEY:
        print("❌ Falta FOOTBALL_DATA_KEY en .env")
        return

    init_db()
    print(f"🔑 Football-Data key: ...{FD_KEY[-6:]}")
    print(f"💾 DB: {DB_PATH}")
    print(f"👥 Grupo: {GRUPO_ID if GRUPO_ID else 'no configurado'}")

    app = Application.builder().token(TELEGRAM_TOKEN).build()

    # Comandos
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("menu", cmd_start))
    app.add_handler(CommandHandler("ligas", cmd_ligas))
    app.add_handler(CommandHandler("mispredicciones", cmd_mispreds))
    app.add_handler(CommandHandler("resumen", cmd_resumen))
    app.add_handler(CommandHandler("resultado", cmd_resultado))
    app.add_handler(CommandHandler("ayuda", cmd_ayuda))
    app.add_handler(CommandHandler("about", cmd_about))

    # Callbacks
    app.add_handler(CallbackQueryHandler(menu_cb, pattern="^menu:"))
    app.add_handler(CallbackQueryHandler(liga_cb, pattern="^liga:"))
    app.add_handler(CallbackQueryHandler(match_cb, pattern="^match:"))
    app.add_handler(CallbackQueryHandler(crear_cb, pattern="^crear$"))
    app.add_handler(CallbackQueryHandler(mark_cb, pattern="^mark:"))

    print("🤖 Bot corriendo...")
    app.run_polling()


if __name__ == "__main__":
    main()
