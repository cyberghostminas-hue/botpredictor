#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🏆 ANALIZADOR DE APUESTAS PRO - BOT TELEGRAM
============================================
API: Football-Data.org (free tier, temporada actual)
Cache: SQLite con TTL para no gastar requests
"""

import os
import asyncio
import time
import sqlite3
import json
from datetime import datetime, date, timedelta

import numpy as np
import requests
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, ContextTypes
)

# ============================================================================
# CONFIG
# ============================================================================
load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
FD_KEY = os.getenv("FOOTBALL_DATA_KEY", "")
GRUPO_ID = int(os.getenv("GRUPO_ID", "0"))

BASE = "https://api.football-data.org/v4"
HEADERS = {"X-Auth-Token": FD_KEY}
DB_PATH = "cache.db"

COMPETICIONES = {
    "2014": "🇪🇸 La Liga",
    "2021": "🏴 Premier League",
    "2019": "🇮🇹 Serie A",
    "2002": "🇩🇪 Bundesliga",
    "2015": "🇫🇷 Ligue 1",
    "2001": "🏆 Champions League",
}

# Throttle: 10 req/min → 1 cada 6s
_last_call = 0.0

# ============================================================================
# CACHE SQLITE
# ============================================================================
def init_cache():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS cache (
        key TEXT PRIMARY KEY,
        data TEXT,
        ts REAL
    );
    """)
    conn.commit()
    conn.close()


def cache_get(key, ttl_segundos):
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT data, ts FROM cache WHERE key = ?", (key,)).fetchone()
    conn.close()
    if not row:
        return None
    data, ts = row
    if time.time() - ts > ttl_segundos:
        return None
    return json.loads(data)


def cache_set(key, data):
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "INSERT OR REPLACE INTO cache (key, data, ts) VALUES (?, ?, ?)",
        (key, json.dumps(data), time.time())
    )
    conn.commit()
    conn.close()


# ============================================================================
# API CLIENT CON CACHE
# ============================================================================
def _get(endpoint, params=None, ttl=3600):
    """GET con cache. ttl en segundos. Default 1h."""
    cache_key = endpoint + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    cached = cache_get(cache_key, ttl)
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
        raise Exception("Rate limit alcanzado (10 req/min). Espera 1 minuto.")
    if r.status_code == 403:
        raise Exception("API key inválida o sin permisos para este recurso.")
    if r.status_code != 200:
        raise Exception(f"API {r.status_code}: {r.text[:200]}")

    data = r.json()
    cache_set(cache_key, data)
    return data


def get_partidos_hoy(competition_id):
    """Partidos de hoy en una competición."""
    hoy = date.today().isoformat()
    return _get(
        f"competitions/{competition_id}/matches",
        {"dateFrom": hoy, "dateTo": hoy},
        ttl=1800  # 30 min
    )


def get_partidos_recientes(competition_id, dias=7):
    """Partidos de los últimos N días (fallback si hoy no hay)."""
    hasta = date.today().isoformat()
    desde = (date.today() - timedelta(days=dias)).isoformat()
    return _get(
        f"competitions/{competition_id}/matches",
        {"dateFrom": desde, "dateTo": hasta, "status": "FINISHED"},
        ttl=3600
    )


def get_standings(competition_id):
    """Tabla de posiciones (para stats agregadas)."""
    return _get(f"competitions/{competition_id}/standings", ttl=7200)


def get_equipo_matches(team_id, limit=10):
    """Últimos partidos de un equipo."""
    return _get(f"teams/{team_id}/matches", {"limit": limit, "status": "FINISHED"}, ttl=3600)


# ============================================================================
# STATS DESDE FOOTBALL-DATA.ORG
# ============================================================================
def stats_desde_standings(standings, team_id, es_local):
    """Extrae stats agregadas de la tabla de posiciones."""
    for tabla in standings.get('standings', []):
        if tabla.get('type') != 'TOTAL':
            continue
        for row in tabla.get('table', []):
            if row['team']['id'] == team_id:
                pg = row.get('playedGames', 1) or 1
                gf = row.get('goalsFor', 0) or 0
                gc = row.get('goalsAgainst', 0) or 0
                return {
                    'partidos': pg,
                    'victorias': row.get('won', 0),
                    'empates': row.get('draw', 0),
                    'derrotas': row.get('lost', 0),
                    '%_victorias': row.get('won', 0) / pg * 100,
                    '%_empates': row.get('draw', 0) / pg * 100,
                    '%_derrotas': row.get('lost', 0) / pg * 100,
                    'goles_favor': gf / pg,
                    'goles_contra': gc / pg,
                }
    return None


def stats_desde_matches(matches, team_id, condicion):
    """
    Calcula stats de goles desde últimos partidos.
    condicion: 'home' o 'away' o 'all'
    """
    gf_total = 0
    gc_total = 0
    partidos = 0
    victorias = empates = derrotas = 0

    for m in matches:
        if m.get('status') != 'FINISHED':
            continue
        home_id = m['homeTeam']['id']
        away_id = m['awayTeam']['id']
        if team_id not in (home_id, away_id):
            continue

        es_local = (home_id == team_id)
        if condicion == 'home' and not es_local:
            continue
        if condicion == 'away' and es_local:
            continue

        gh = m['score']['fullTime']['home']
        ga = m['score']['fullTime']['away']
        if gh is None or ga is None:
            continue

        if es_local:
            gf_total += gh
            gc_total += ga
            if gh > ga: victorias += 1
            elif gh == ga: empates += 1
            else: derrotas += 1
        else:
            gf_total += ga
            gc_total += gh
            if ga > gh: victorias += 1
            elif ga == gh: empates += 1
            else: derrotas += 1
        partidos += 1

    if partidos == 0:
        return None

    return {
        'partidos': partidos,
        'victorias': victorias,
        'empates': empates,
        'derrotas': derrotas,
        '%_victorias': victorias / partidos * 100,
        '%_empates': empates / partidos * 100,
        '%_derrotas': derrotas / partidos * 100,
        'goles_favor': gf_total / partidos,
        'goles_contra': gc_total / partidos,
    }


# ============================================================================
# SIMULADOR MONTECARLO (solo goles)
# ============================================================================
class SimuladorMontecarlo:
    def __init__(self, n_simulaciones=20000):
        self.n = n_simulaciones
        self.probabilidades = {}

    def ejecutar_simulaciones(self, sl, sv, factor_localia=0.45):
        # xG: 60% ataque propio + 40% defensa rival + 0.10 base
        xg_l = (sl['goles_favor'] * 0.60 + sv['goles_contra'] * 0.40 + 0.10)
        xg_v = (sv['goles_favor'] * 0.60 + sl['goles_contra'] * 0.40 + 0.10)

        # Localía +10%
        xg_l *= (1 + factor_localia * 0.10)

        xg_l = max(0.3, min(3.5, xg_l))
        xg_v = max(0.3, min(3.5, xg_v))

        g_l = np.random.poisson(xg_l, self.n)
        g_v = np.random.poisson(xg_v, self.n)
        total = g_l + g_v

        self.probabilidades = {
            '1': float(np.mean(g_l > g_v)) * 100,
            'X': float(np.mean(g_l == g_v)) * 100,
            '2': float(np.mean(g_l < g_v)) * 100,
            'over_15': float(np.mean(total > 1.5)) * 100,
            'over_25': float(np.mean(total > 2.5)) * 100,
            'over_35': float(np.mean(total > 3.5)) * 100,
            'ambos_marcan': float(np.mean((g_l > 0) & (g_v > 0))) * 100,
            'goles_local_medio': float(np.mean(g_l)),
            'goles_visitante_medio': float(np.mean(g_v)),
            'goles_total_medio': float(np.mean(total)),
            'xg_local': float(xg_l),
            'xg_visitante': float(xg_v),
        }
        return self.probabilidades


# ============================================================================
# ESTADO
# ============================================================================
STATE = {}


def st(uid):
    if uid not in STATE:
        STATE[uid] = {}
    return STATE[uid]


# ============================================================================
# HANDLERS
# ============================================================================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = [[InlineKeyboardButton("⚽ Ver torneos", callback_data="torneos")]]
    await update.message.reply_text(
        "🏆 *ANALIZADOR DE APUESTAS PRO*\n\n"
        "Elige torneo → partido de hoy → crear predicción.\n\n"
        "📊 API: Football-Data.org (temporada actual)\n"
        "🎲 20,000 simulaciones Montecarlo\n"
        "💾 Cache activo para ahorrar requests",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb)
    )


async def torneos_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    kb = [[InlineKeyboardButton(n, callback_data=f"liga:{cid}")] for cid, n in COMPETICIONES.items()]
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="inicio")])
    await q.edit_message_text("🏆 Elige un torneo:", reply_markup=InlineKeyboardMarkup(kb))


async def inicio_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    kb = [[InlineKeyboardButton("⚽ Ver torneos", callback_data="torneos")]]
    await q.edit_message_text(
        "🏆 *ANALIZADOR DE APUESTAS PRO*\n\nElige un torneo.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb)
    )


async def liga_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    cid = q.data.split(":")[1]
    st(q.from_user.id)["liga"] = cid
    await q.edit_message_text(f"⏳ Buscando partidos de hoy en {COMPETICIONES.get(cid, cid)}...")

    try:
        data = await asyncio.to_thread(get_partidos_hoy, cid)
        partidos = data.get('matches', [])
        origen = "hoy"

        if not partidos:
            # fallback: últimos 7 días
            await q.edit_message_text(f"⏳ Sin partidos hoy. Buscando últimos 7 días...")
            data = await asyncio.to_thread(get_partidos_recientes, cid, 7)
            partidos = [m for m in data.get('matches', []) if m.get('status') == 'FINISHED']
            origen = "últimos 7 días"
    except Exception as e:
        await q.edit_message_text(f"❌ Error API: {e}")
        return

    if not partidos:
        await q.edit_message_text(
            f"No hay partidos en {COMPETICIONES.get(cid, cid)} ({origen}).",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ Volver", callback_data="torneos")]]
            )
        )
        return

    kb = []
    for m in partidos[:10]:
        h = m['homeTeam'].get('name') or m['homeTeam'].get('shortName', '?')
        a = m['awayTeam'].get('name') or m['awayTeam'].get('shortName', '?')
        fecha = m['utcDate'][:16].replace("T", " ")
        kb.append([InlineKeyboardButton(
            f"{h} vs {a} — {fecha}",
            callback_data=f"fx:{m['id']}"
        )])
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="torneos")])
    await q.edit_message_text(f"⚽ Partidos ({origen}):", reply_markup=InlineKeyboardMarkup(kb))


async def fixture_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
            await q.edit_message_text("❌ Partido no encontrado en cache. Prueba otra liga.")
            return
    except Exception as e:
        await q.edit_message_text(f"❌ Error: {e}")
        return

    home = match['homeTeam']
    away = match['awayTeam']
    info = {
        "match_id": match_id,
        "home_id": home['id'],
        "away_id": away['id'],
        "home": home.get('name') or home.get('shortName', '?'),
        "away": away.get('name') or away.get('shortName', '?'),
        "fecha": match['utcDate'][:16].replace("T", " "),
        "liga": cid,
    }
    st(q.from_user.id)["info"] = info

    kb = [
        [InlineKeyboardButton("✅ Crear predicción", callback_data="crear")],
        [InlineKeyboardButton("⬅️ Volver", callback_data=f"liga:{cid}")],
    ]
    await q.edit_message_text(
        f"🏆 *{info['home']} vs {info['away']}*\n"
        f"📅 {info['fecha']}\n\n¿Crear predicción?",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb)
    )


async def crear_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    info = st(q.from_user.id).get("info")
    if not info:
        await q.edit_message_text("❌ No hay partido seleccionado. Usa /start")
        return

    await q.edit_message_text("⏳ Calculando stats y ejecutando 20,000 simulaciones...")
    try:
        prob = await asyncio.to_thread(_predecir, info)
    except Exception as e:
        await q.edit_message_text(f"❌ Error predicción: {e}")
        return

    maxp = max(prob['1'], prob['X'], prob['2'])
    if maxp == prob['1']:
        res = f"🏠 {info['home']}"
    elif maxp == prob['2']:
        res = f"✈️ {info['away']}"
    else:
        res = "🤝 Empate"

    conf = "ALTA" if maxp > 50 else ("MEDIA" if maxp > 40 else "BAJA")

    texto = (
        f"🏆 *{info['home']} vs {info['away']}*\n"
        f"📅 {info['fecha']}\n\n"
        f"🔮 *Predicción:* {res} ({maxp:.1f}%)\n"
        f"🎯 Confianza: *{conf}*\n\n"
        f"*1X2:*\n"
        f"  🏠 Local: {prob['1']:.1f}%\n"
        f"  🤝 Empate: {prob['X']:.1f}%\n"
        f"  ✈️ Visitante: {prob['2']:.1f}%\n\n"
        f"*Goles:*\n"
        f"  ⚽ xG Local: {prob['xg_local']:.2f}\n"
        f"  ⚽ xG Visitante: {prob['xg_visitante']:.2f}\n"
        f"  ⚽ Total esperado: {prob['goles_total_medio']:.2f}\n"
        f"  📈 Over 2.5: {prob['over_25']:.1f}%\n"
        f"  🤝 Ambos marcan: {prob['ambos_marcan']:.1f}%\n"
    )

    kb = [[InlineKeyboardButton("🏠 Inicio", callback_data="inicio")]]
    await q.edit_message_text(texto, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))

    if GRUPO_ID:
        try:
            await context.bot.send_message(
                chat_id=GRUPO_ID,
                text=f"🆕 *Nueva predicción*\n👤 @{q.from_user.username or q.from_user.id}\n\n{texto}",
                parse_mode="Markdown"
            )
        except Exception as e:
            print(f"No se pudo enviar al grupo: {e}")


def _predecir(info):
    cid = info['liga']

    # Stats del local: últimos 10 partidos como local
    home_matches_data = get_equipo_matches(info['home_id'], 15)
    home_matches = home_matches_data.get('matches', [])
    sl = stats_desde_matches(home_matches, info['home_id'], 'home')

    # Stats del visitante: últimos 10 partidos como visitante
    away_matches_data = get_equipo_matches(info['away_id'], 15)
    away_matches = away_matches_data.get('matches', [])
    sv = stats_desde_matches(away_matches, info['away_id'], 'away')

    # Fallback: standings si no hay suficientes partidos
    if not sl or sl['partidos'] < 3:
        standings = get_standings(cid)
        sl = stats_desde_standings(standings, info['home_id'], True) or sl
    if not sv or sv['partidos'] < 3:
        standings = get_standings(cid)
        sv = stats_desde_standings(standings, info['away_id'], False) or sv

    if not sl or not sv:
        raise Exception("No hay suficientes datos para predecir este partido.")

    sim = SimuladorMontecarlo(20000)
    return sim.ejecutar_simulaciones(sl, sv)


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

    init_cache()
    print(f"🔑 Football-Data key: ...{FD_KEY[-6:]}")
    print(f"💾 Cache: {DB_PATH}")
    print(f"👥 Grupo: {GRUPO_ID if GRUPO_ID else 'no configurado'}")

    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(inicio_cb, pattern="^inicio$"))
    app.add_handler(CallbackQueryHandler(torneos_cb, pattern="^torneos$"))
    app.add_handler(CallbackQueryHandler(liga_cb, pattern="^liga:"))
    app.add_handler(CallbackQueryHandler(fixture_cb, pattern="^fx:"))
    app.add_handler(CallbackQueryHandler(crear_cb, pattern="^crear$"))

    print("🤖 Bot corriendo... Ctrl+C para parar")
    app.run_polling()


if __name__ == "__main__":
    main()
