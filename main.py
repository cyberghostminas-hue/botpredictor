#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🏆 MaxStats — Tu analista de confianza con IA + Value Betting
"""

import os, asyncio, time, json, math, threading, unicodedata  # === FIX: unicodedata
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

# IA (opcional)
try:
    import google.generativeai as genai
    GENAI_DISPONIBLE = True
except ImportError:
    GENAI_DISPONIBLE = False

# ============================================================================
# CONFIG
# ============================================================================
load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
FD_KEY = os.getenv("FOOTBALL_DATA_KEY", "")
GRUPO_ID = int(os.getenv("GRUPO_ID", "0"))
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DATABASE_URL = os.getenv("DATABASE_URL", "")
GEMINI_KEY = os.getenv("GEMINI_KEY", "")
ODDS_API_KEY = os.getenv("ODDS_API_KEY", "")

TARJETA = os.getenv("TARJETA", "0000 0000 0000 0000")
NUM_VERIFICACION = os.getenv("NUM_VERIFICACION", "00000000")
DONACION_SUGERIDA = int(os.getenv("DONACION_SUGERIDA", "100"))

MARGEN_CASA = 0.07
CUOTA_MIN, CUOTA_MAX = 1.01, 100.0
RHO_DC = -0.13
VERIFICAR_INTERVALO_MIN = 15

# === FIX: VALUE BETTING PARAMS ===
EV_MINIMO = 0.03              # 3% mínimo para considerar value
EV_MAXIMO = 0.20              # 20% cap: EVs mayores se descartan (casi siempre error)
MAX_DISAGREEMENT_PP = 20      # si modelo y casa difieren >20pp, sospechar
ALPHA_MODELO = 0.45           # 45% modelo + 55% mercado (blend)

BASE = "https://api.football-data.org/v4"
HEADERS = {"X-Auth-Token": FD_KEY}

ODDS_BASE = "https://api.the-odds-api.com/v4"

COMPETICIONES = {
    "2014": "🇪🇸 La Liga", "2021": "🏴 Premier League", "2019": "🇮🇹 Serie A",
    "2002": "🇩🇪 Bundesliga", "2015": "🇫🇷 Ligue 1", "2003": "🇳🇱 Eredivisie",
    "2017": "🇵🇹 Primeira Liga", "2016": "🏴 Championship", "2013": "🇧🇷 Série A",
    "2001": "🏆 Champions League", "2146": "🏆 Europa League", "2133": "🏆 Conference League",
    "2018": "🇦🇷 Primera División", "2152": "🇺🇸 MLS", "2000": "🌍 FIFA World Cup",
}

LIGAS_ODDS = {
    "2014": "soccer_spain_la_liga",
    "2021": "soccer_epl",
    "2019": "soccer_italy_serie_a",
    "2002": "soccer_germany_bundesliga",
    "2015": "soccer_france_ligue_one",
    "2001": "soccer_uefa_champs_league",
    "2146": "soccer_uefa_europa_league",
    "2003": "soccer_netherlands_eredivisie",
    "2017": "soccer_portugal_primeira_liga",
    "2016": "soccer_efl_champ",
    "2013": "soccer_brazil_campeonato",
    "2152": "soccer_usa_mls",
}

TTL_FIXTURES = 1800
TTL_TEAM_MATCHES = 7200
TTL_STANDINGS = 7200
TTL_H2H = 86400
TTL_ESTADO_PARTIDO = 60
TTL_CUOTAS = 1800

COMANDOS_LIBRES = ("/start", "/menu", "/ayuda", "/about", "/whoami",
                    "/ligas", "/mispredicciones", "/misapuestas", "/resumen",
                    "/terminos", "/aceptar", "/donar", "/valuebets")

_last_call = 0.0
_pool = None
_llm_model = None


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
        return (dt - timedelta(hours=4)).strftime("%d/%m %H:%M")
    except: return "?"

def ajustar_fecha_iso(utc_iso):
    try:
        s = utc_iso.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        return (dt - timedelta(hours=4)).strftime("%H:%M")
    except: return "?"


# ============================================================================
# IA / LLM (Gemini Flash) — SIN CAMBIOS
# ============================================================================
def init_llm():
    global _llm_model
    if not GEMINI_KEY or not GENAI_DISPONIBLE:
        log("⚠️ IA no configurada (sin GEMINI_KEY o sin librería)")
        return
    try:
        genai.configure(api_key=GEMINI_KEY)
    except Exception as e:
        log(f"⚠️ IA config falló: {e}")
        return
    modelos_a_probar = [
        'gemini-2.0-flash', 'gemini-2.5-flash',
        'gemini-flash-latest', 'gemini-1.5-flash-latest',
    ]
    for nombre in modelos_a_probar:
        try:
            model = genai.GenerativeModel(nombre)
            test = model.generate_content("Di solo: ok")
            if test and test.text:
                _llm_model = model
                log(f"🧠 IA lista con modelo: {nombre}")
                return
        except Exception as e:
            log(f"⚠️ Modelo {nombre} no disponible: {str(e)[:80]}")
            continue
    log("⚠️ Ningún modelo de Gemini disponible")
    _llm_model = None


def generar_analisis_llm(info, prob, sl, sv, h2h):
    if not _llm_model:
        return None
    try:
        home = info['home']; away = info['away']
        forma_l = f"{sl.get('factor_forma', 0)*100:.0f}%" if sl else "sin datos"
        pos_l = sl.get('posicion', '-') if sl else '-'
        gf_l = sl.get('goles_favor', 0) if sl else 0
        gc_l = sl.get('goles_contra', 0) if sl else 0
        forma_v = f"{sv.get('factor_forma', 0)*100:.0f}%" if sv else "sin datos"
        pos_v = sv.get('posicion', '-') if sv else '-'
        gf_v = sv.get('goles_favor', 0) if sv else 0
        gc_v = sv.get('goles_contra', 0) if sv else 0
        h2h_txt = "Sin historial reciente"
        if h2h:
            h2h_txt = f"{h2h['wins_a']} victorias {home}, {h2h['draws']} empates, {h2h['wins_b']} victorias {away} en últimos {h2h['partidos']}"
        prompt = f"""Eres Max, un analista de apuestas profesional. EXPLICA un análisis estadístico ya calculado. NUNCA inventes números.

PARTIDO: {home} vs {away}

PROBABILIDADES (Dixon-Coles):
- Gana {home}: {prob['1']:.1f}%
- Empate: {prob['X']:.1f}%
- Gana {away}: {prob['2']:.1f}%

GOLES ESPERADOS (xG):
- {home}: {prob['xg_local']:.2f}
- {away}: {prob['xg_visitante']:.2f}
- Total: {prob['xg_total']:.2f}

MERCADOS:
- Over 1.5: {prob['over_15']:.1f}%
- Over 2.5: {prob['over_25']:.1f}%
- Over 3.5: {prob['over_35']:.1f}%
- BTTS: {prob['ambos_marcan']:.1f}%

FORMA Y POSICIÓN:
- {home}: forma {forma_l}, posición {pos_l}, GF {gf_l:.2f}, GC {gc_l:.2f}
- {away}: forma {forma_v}, posición {pos_v}, GF {gf_v:.2f}, GC {gc_v:.2f}

H2H: {h2h_txt}

INSTRUCCIONES:
1. Escribe 2-3 frases interpretando el análisis
2. Menciona qué mercado ve más respaldado
3. Si hay CONTRADICCIÓN, añade "⚠️ Ojo:"
4. No inventes datos. No menciones "noticias" o "expertos"
5. Máximo 80 palabras. Español. Sin markdown."""
        response = _llm_model.generate_content(prompt)
        return response.text.strip()
    except Exception as e:
        log(f"⚠️ LLM análisis: {e}")
        return None


def explicar_value_bets_llm(info, prob, value_bets):
    if not _llm_model or not value_bets:
        return None
    try:
        top = value_bets[:3]
        vb_txt = "\n".join([
            f"- {vb['casa']}: {vb['mercado']} → {vb['seleccion']} @ {vb['cuota']} "
            f"(EV +{vb['ev']:.1f}%, modelo {vb['prob_modelo']:.0f}%, "
            f"ajustada {vb.get('prob_ajustada', vb['prob_modelo']):.0f}%, "
            f"casa {vb['prob_casa']:.0f}%)"
            for vb in top
        ])
        prompt = f"""Eres Max, analista de apuestas profesional. El modelo ya detectó los value bets con matemática. EXPLÍCALOS en 2-3 frases. NO inventes números.

PARTIDO: {info['home']} vs {info['away']}

MODELO DIXON-COLES:
- Gana {info['home']}: {prob['1']:.1f}%
- Empate: {prob['X']:.1f}%
- Gana {info['away']}: {prob['2']:.1f}%
- Over 2.5: {prob['over_25']:.1f}%
- BTTS: {prob['ambos_marcan']:.1f}%

VALUE BETS DETECTADOS (ordenados por score):
{vb_txt}

INSTRUCCIONES:
1. Explica POR QUÉ el modelo ve value en el principal
2. Si el EV es bajo (<5%), dilo honestamente ("value moderado")
3. Si el EV es alto (>12%), añade "⚠️ Ojo: value alto, revisa lesiones"
4. Máximo 80 palabras. Español. Sin markdown.
5. NO inventes datos."""
        response = _llm_model.generate_content(prompt)
        return response.text.strip()
    except Exception as e:
        log(f"⚠️ LLM value: {e}")
        return None


def generar_comentario_post_partido(local, visitante, mercado, seleccion,
                                     acierto, ft_h, ft_a, cuota, prob_sel):
    if not _llm_model:
        return None
    try:
        resultado = "acertó" if acierto else "falló"
        prompt = f"""Eres Max. Genera un comentario breve (máx 50 palabras).

PARTIDO: {local} vs {visitante}
RESULTADO FINAL: {ft_h}-{ft_a}
APUESTA: {mercado} → {seleccion}
CUOTA APROX: {cuota}
PROB QUE DABA EL MODELO: {prob_sel:.0f}%
El usuario {resultado}.

INSTRUCCIONES:
- Si acertó: felicita
- Si falló: anima
- Máx 50 palabras. Español. Sin markdown.
- NO inventes datos."""
        response = _llm_model.generate_content(prompt)
        return response.text.strip()
    except Exception as e:
        log(f"⚠️ LLM post: {e}")
        return None


# ============================================================================
# THE ODDS API — NORMALIZACIÓN Y MATCHING === FIX
# ============================================================================

# === FIX: Alias de equipos (editable) ===
ALIASES = {
    # Inglaterra
    'man utd': 'manchester united', 'man united': 'manchester united',
    'manchester utd': 'manchester united',
    'man city': 'manchester city',
    'newcastle': 'newcastle united', 'newcastle utd': 'newcastle united',
    'spurs': 'tottenham hotspur', 'tottenham': 'tottenham hotspur',
    'wolves': 'wolverhampton',
    'west ham': 'west ham united',
    'brighton': 'brighton hove albion',
    'nottingham': 'nottingham forest', 'nottm forest': 'nottingham forest',
    # España
    'barca': 'barcelona', 'barça': 'barcelona',
    'atletico': 'atletico madrid', 'atleti': 'atletico madrid',
    'betis': 'real betis',
    'athletic': 'athletic bilbao',
    'sociedad': 'real sociedad',
    # Italia
    'inter': 'inter milan', 'internazionale': 'inter milan',
    'inter de milan': 'inter milan',
    'milan': 'ac milan',
    'juve': 'juventus',
    # Alemania
    'bayern': 'bayern munich', 'bayern munchen': 'bayern munich',
    'dortmund': 'borussia dortmund', 'bvb': 'borussia dortmund',
    'leverkusen': 'bayer leverkusen',
    'gladbach': 'borussia monchengladbach',
    'monchengladbach': 'borussia monchengladbach',
    'frankfurt': 'eintracht frankfurt',
    'wolfsburg': 'vfl wolfsburg',
    'stuttgart': 'vfb stuttgart',
    # Francia
    'psg': 'paris saint germain', 'paris sg': 'paris saint germain',
    'marseille': 'olympique marseille', 'om': 'olympique marseille',
    'lyon': 'olympique lyonnais', 'ol': 'olympique lyonnais',
    'monaco': 'as monaco',
    # Portugal
    'sporting': 'sporting cp', 'sporting lisboa': 'sporting cp',
    'porto': 'fc porto',
    'benfica': 'sl benfica',
    'braga': 'sc braga',
    # Holanda
    'psv': 'psv eindhoven',
}


def _strip_accents(s):
    """Quita tildes/diacríticos: 'Atlético' → 'Atletico'."""
    return ''.join(c for c in unicodedata.normalize('NFD', s)
                   if unicodedata.category(c) != 'Mn')


def _normalizar_nombre(s):
    """=== FIX: normalización robusta (tildes, puntuación, prefijos, alias)."""
    if not s:
        return ""
    s = _strip_accents(s).lower().strip()
    for ch in ['.', ',', "'", '’', '·', '/']:
        s = s.replace(ch, ' ')
    s = ' '.join(s.split())

    # Prefijos genéricos (NO 'real ' ni 'atletico ', que distinguen equipos)
    for prefix in ['fc ', 'cf ', 'sc ', 'as ', 'ac ', 'ss ', 'ssc ',
                   'ud ', 'cd ', 'rc ', 'rcd ']:
        if s.startswith(prefix):
            s = s[len(prefix):]
            break

    # Sufijos genéricos (NO 'united' ni 'city ', para no confundir
    # Man United con Man City)
    for suffix in [' fc', ' cf', ' sc', ' afc', ' ac', ' fk', ' bk']:
        if s.endswith(suffix):
            s = s[:-len(suffix)]
            break

    s = s.strip()

    # Alias
    if s in ALIASES:
        s = ALIASES[s]

    return s


def _nombres_coinciden(norm_a, norm_b):
    """=== FIX: match ESTRICTO. Ante la duda, False.
    Preferimos perder un partido que inventar un EV de 104%.
    """
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    # Uno contenido en el otro, con longitud mínima
    if len(norm_a) >= 4 and norm_a in norm_b:
        return True
    if len(norm_b) >= 4 and norm_b in norm_a:
        return True
    # Primera Y última palabra coinciden (ambos >=2 palabras)
    wa, wb = norm_a.split(), norm_b.split()
    if len(wa) >= 2 and len(wb) >= 2 and wa[0] == wb[0] and wa[-1] == wb[-1]:
        return True
    return False


def obtener_cuotas_reales(liga_fd, equipo_local, equipo_visitante):
    """
    Obtiene cuotas reales de varias casas para un partido.
    Devuelve dict {casa: {mercado: cuota}} o None.
    """
    if not ODDS_API_KEY:
        return None

    liga_odds = LIGAS_ODDS.get(liga_fd)
    if not liga_odds:
        return None

    home_norm = _normalizar_nombre(equipo_local)
    away_norm = _normalizar_nombre(equipo_visitante)

    # === FIX: si algún nombre quedó vacío, abortar (evita matching con todo)
    if not home_norm or not away_norm:
        log(f"⚠️ Odds: nombre vacío tras normalizar ({equipo_local!r} / {equipo_visitante!r})")
        return None

    cache_key = f"odds_{liga_odds}_{home_norm}_{away_norm}"
    cached = cache_get(cache_key, TTL_CUOTAS)
    if cached is not None:
        return cached

    try:
        url = f"{ODDS_BASE}/sports/{liga_odds}/odds"
        params = {
            "apiKey": ODDS_API_KEY,
            "regions": "eu,uk",
            "markets": "h2h,totals",
            "oddsFormat": "decimal",
        }
        r = requests.get(url, params=params, timeout=20)

        if r.status_code == 401:
            log("⚠️ Odds API: key inválida"); return None
        if r.status_code == 429:
            log("⚠️ Odds API: rate limit"); return None
        if r.status_code != 200:
            log(f"⚠️ Odds API {r.status_code}"); return None

        data = r.json()

        for match in data:
            api_home = _normalizar_nombre(match.get('home_team', ''))
            api_away = _normalizar_nombre(match.get('away_team', ''))

            # === FIX: matching estricto, sin or/and ambiguos
            if not _nombres_coinciden(home_norm, api_home):
                continue
            if not _nombres_coinciden(away_norm, api_away):
                continue

            cuotas = {}
            for bookmaker in match.get('bookmakers', []):
                casa = bookmaker.get('title', 'Unknown')
                casa_data = {}

                for market in bookmaker.get('markets', []):
                    if market['key'] == 'h2h':
                        for outcome in market['outcomes']:
                            name_norm = _normalizar_nombre(outcome['name'])
                            price = outcome['price']
                            if _nombres_coinciden(home_norm, name_norm):
                                casa_data['1'] = price
                            elif _nombres_coinciden(away_norm, name_norm):
                                casa_data['2'] = price
                            elif 'draw' in name_norm or 'empate' in name_norm:
                                casa_data['X'] = price

                    elif market['key'] == 'totals':
                        for outcome in market['outcomes']:
                            if outcome.get('point') == 2.5:
                                if 'over' in outcome['name'].lower():
                                    casa_data['over_25'] = outcome['price']
                                elif 'under' in outcome['name'].lower():
                                    casa_data['under_25'] = outcome['price']
                            elif outcome.get('point') == 1.5:
                                if 'over' in outcome['name'].lower():
                                    casa_data['over_15'] = outcome['price']
                                elif 'under' in outcome['name'].lower():
                                    casa_data['under_15'] = outcome['price']

                if casa_data:
                    cuotas[casa] = casa_data

            if cuotas:
                cache_set(cache_key, cuotas)
                log(f"💰 {len(cuotas)} casas para {equipo_local} vs {equipo_visitante}")
                return cuotas

        log(f"📭 Odds: sin match para {equipo_local} vs {equipo_visitante}")
        return None
    except Exception as e:
        log(f"⚠️ Odds API: {e}")
        return None


def calcular_value_bets(prob_modelo, cuotas_casas, alpha=ALPHA_MODELO):
    """
    === FIX: value betting con blend modelo↔mercado, caps y score.

    EV = (prob_ajustada × cuota_casa) − 1
    prob_ajustada = alpha·modelo + (1−alpha)·casa

    Filtros:
      - disagreement ≤ MAX_DISAGREEMENT_PP (20pp)
      - EV_MINIMO ≤ EV ≤ EV_MAXIMO (3% – 20%)
    """
    if not cuotas_casas:
        return []

    value_bets = []

    def evaluar(casa, mercado, seleccion, prob_pct, cuota, p_casa):
        if not cuota or cuota <= 1.0:
            return None
        if not p_casa or p_casa <= 0:
            return None

        disagreement = abs(prob_pct - p_casa)
        if disagreement > MAX_DISAGREEMENT_PP:
            return None  # probable error de datos o modelo sobreconfiado

        prob_ajustada = alpha * prob_pct + (1 - alpha) * p_casa
        ev = (prob_ajustada / 100.0) * cuota - 1.0

        if ev < EV_MINIMO or ev > EV_MAXIMO:
            return None

        confianza = max(0.0, 1.0 - disagreement / MAX_DISAGREEMENT_PP)

        return {
            'casa': casa, 'mercado': mercado, 'seleccion': seleccion,
            'cuota': cuota,
            'prob_modelo': prob_pct,
            'prob_casa': p_casa,
            'prob_ajustada': prob_ajustada,
            'ev': ev * 100.0,
            'confianza': confianza,
            'disagreement_pp': disagreement,
            'score': ev * 100.0 * (0.5 + confianza),  # orden final
        }

    for casa, cuotas in cuotas_casas.items():
        # --- 1X2 ---
        if all(k in cuotas for k in ('1', 'X', '2')):
            p1i, pXi, p2i = 1/cuotas['1'], 1/cuotas['X'], 1/cuotas['2']
            s = p1i + pXi + p2i
            if s > 0:
                for sel, p_modelo, cuota, p_imp in [
                    ('LOCAL',     prob_modelo['1'], cuotas['1'], p1i),
                    ('EMPATE',    prob_modelo['X'], cuotas['X'], pXi),
                    ('VISITANTE', prob_modelo['2'], cuotas['2'], p2i),
                ]:
                    p_casa = (p_imp / s) * 100.0
                    vb = evaluar(casa, '1X2', sel, p_modelo, cuota, p_casa)
                    if vb: value_bets.append(vb)

        # --- O/U 2.5 ---
        if 'over_25' in cuotas and 'under_25' in cuotas:
            pOi, pUi = 1/cuotas['over_25'], 1/cuotas['under_25']
            s = pOi + pUi
            if s > 0:
                for sel, p_modelo, cuota, p_imp in [
                    ('OVER',  prob_modelo['over_25'],  cuotas['over_25'],  pOi),
                    ('UNDER', prob_modelo['under_25'], cuotas['under_25'], pUi),
                ]:
                    p_casa = (p_imp / s) * 100.0
                    vb = evaluar(casa, 'GOLES_25', sel, p_modelo, cuota, p_casa)
                    if vb: value_bets.append(vb)

        # --- O/U 1.5 ---
        if 'over_15' in cuotas and 'under_15' in cuotas:
            pOi, pUi = 1/cuotas['over_15'], 1/cuotas['under_15']
            s = pOi + pUi
            if s > 0:
                for sel, p_modelo, cuota, p_imp in [
                    ('OVER',  prob_modelo['over_15'],  cuotas['over_15'],  pOi),
                    ('UNDER', prob_modelo['under_15'], cuotas['under_15'], pUi),
                ]:
                    p_casa = (p_imp / s) * 100.0
                    vb = evaluar(casa, 'GOLES_15', sel, p_modelo, cuota, p_casa)
                    if vb: value_bets.append(vb)

    # === FIX: ordenar por SCORE (EV × confianza), no por EV puro
    value_bets.sort(key=lambda x: -x['score'])
    return value_bets


# ============================================================================
# TÉRMINOS — SIN CAMBIOS
# ============================================================================
TEXTO_TERMINOS = (
    "👋 Hola, soy <b>Max</b>, tu analista de confianza en <b>MaxStats</b>.\n\n"
    "Soy <b>completamente gratis</b>. Si te sirvo, puedes donar lo que quieras. "
    "Nunca es obligatorio.\n\n"
    "Antes de empezar, necesito que leas y aceptes:\n\n"
    "📊 <b>1. Cómo trabajo</b>\n"
    "Analizo con Dixon-Coles, consulto cuotas reales de casas de apuestas "
    "y detecto value bets con matemática (EV). Te doy las mejores oportunidades.\n\n"
    "⚠️ <b>2. No soy infalible</b>\n"
    "Ningún sistema garantiza aciertos. El deporte tiene azar.\n\n"
    "💰 <b>3. No me comprometo con tus apuestas</b>\n"
    "No soy casa de apuestas.\n\n"
    "🎲 <b>4. Juega con conciencia</b>\n"
    "Las apuestas implican riesgo real. Apuesta solo lo que puedas perder.\n\n"
    "📈 <b>5. Cuotas y value bets</b>\n"
    "Las cuotas del modelo son aproximadas. Las cuotas reales vienen de "
    "The Odds API. Los value bets son cálculos matemáticos de EV positivo.\n\n"
    "🤖 <b>6. IA en el análisis</b>\n"
    "Uso IA para explicar los datos. La IA NO inventa números.\n\n"
    "💝 <b>7. Donaciones opcionales</b>\n"
    "El bot es gratis. Si quieres donar, verás la tarjeta en /donar.\n\n"
    "🔒 <b>8. Tu responsabilidad</b>\n"
    "Al aceptar confirmas que eres mayor de edad.\n\n"
    "⚖️ <b>9. Mi limitación</b>\n"
    "No me hago responsable por pérdidas económicas.\n\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "✅ Si estás de acuerdo, pulsa el botón y empecemos."
)


# ============================================================================
# MERCADOS — SIN CAMBIOS
# ============================================================================
MERCADOS = {
    '1X2': {'titulo': '⚽ Resultado final (1X2)', 'corto': '1X2',
        'opciones': [('LOCAL','🏠 Local',lambda m:m['1']), ('EMPATE','🤝 Empate',lambda m:m['X']), ('VISITANTE','✈️ Visitante',lambda m:m['2'])]},
    'DOBLE': {'titulo': '🔀 Doble oportunidad', 'corto': 'Doble',
        'opciones': [('1X','1X',lambda m:m['1']+m['X']), ('12','12',lambda m:m['1']+m['2']), ('X2','X2',lambda m:m['X']+m['2'])]},
    'BTTS': {'titulo': '🥅 Ambos equipos marcan', 'corto': 'BTTS',
        'opciones': [('SI','✅ Sí',lambda m:m['ambos_marcan']), ('NO','❌ No',lambda m:100-m['ambos_marcan'])]},
    'GOLES_05': {'titulo': '⚽ Goles: Over/Under 0.5', 'corto': 'O/U 0.5',
        'opciones': [('OVER','⬆️ Over 0.5',lambda m:m['over_05']), ('UNDER','⬇️ Under 0.5',lambda m:m['under_05'])]},
    'GOLES_15': {'titulo': '⚽ Goles: Over/Under 1.5', 'corto': 'O/U 1.5',
        'opciones': [('OVER','⬆️ Over 1.5',lambda m:m['over_15']), ('UNDER','⬇️ Under 1.5',lambda m:m['under_15'])]},
    'GOLES_25': {'titulo': '⚽ Goles: Over/Under 2.5', 'corto': 'O/U 2.5',
        'opciones': [('OVER','⬆️ Over 2.5',lambda m:m['over_25']), ('UNDER','⬇️ Under 2.5',lambda m:m['under_25'])]},
    'GOLES_35': {'titulo': '⚽ Goles: Over/Under 3.5', 'corto': 'O/U 3.5',
        'opciones': [('OVER','⬆️ Over 3.5',lambda m:m['over_35']), ('UNDER','⬇️ Under 3.5',lambda m:m['under_35'])]},
    'WIN_NIL': {'titulo': '🚫 Ganador a cero', 'corto': 'Win Nil',
        'opciones': [('LOCAL','🏠 Local a cero',lambda m:m['win_nil_local']), ('VISITANTE','✈️ Visitante a cero',lambda m:m['win_nil_visitante'])]},
    'DNB': {'titulo': '💰 Draw No Bet', 'corto': 'DNB',
        'opciones': [('LOCAL','🏠 Local',lambda m:m['dnb_local']), ('VISITANTE','✈️ Visitante',lambda m:m['dnb_visitante'])]},
    'AH_L_M1': {'titulo': '⚖️ Hándicap Local -1', 'corto': 'AH L-1',
        'opciones': [('SI','Local gana por 2+',lambda m:m['ah_l_menos1']), ('NO','No',lambda m:100-m['ah_l_menos1'])]},
    'AH_V_M1': {'titulo': '⚖️ Hándicap Visitante -1', 'corto': 'AH V-1',
        'opciones': [('SI','Visitante gana por 2+',lambda m:m['ah_v_menos1']), ('NO','No',lambda m:100-m['ah_v_menos1'])]},
}


def prob_a_cuota(p):
    if p is None or p <= 0: return CUOTA_MAX
    if p >= 99: p = 99
    return round(max(CUOTA_MIN, min(CUOTA_MAX, (100.0/p)*(1-MARGEN_CASA))), 2)


def prob_de_seleccion(mkey, skey, m):
    cfg = MERCADOS.get(mkey)
    if not cfg: return 0.0
    for k, _, fn in cfg['opciones']:
        if k == skey:
            try: return float(fn(m))
            except: return 0.0
    return 0.0


def verificar_seleccion(mercado, seleccion, ft_h, ft_a):
    ft_t = ft_h + ft_a
    if mercado == '1X2':
        return (ft_h > ft_a) if seleccion=='LOCAL' else ((ft_h == ft_a) if seleccion=='EMPATE' else (ft_h < ft_a))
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
    if mercado == 'WIN_NIL':
        return (ft_h > 0 and ft_a == 0) if seleccion=='LOCAL' else (ft_a > 0 and ft_h == 0)
    if mercado == 'DNB':
        return (ft_h > ft_a) if seleccion=='LOCAL' else (ft_a > ft_h)
    if mercado == 'AH_L_M1': return ft_h - ft_a >= 2
    if mercado == 'AH_V_M1': return ft_a - ft_h >= 2
    return None


# ============================================================================
# POOL + DB — SIN CAMBIOS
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
    log("✅ Tablas verificadas")


# ============================================================================
# TÉRMINOS ACEPTADOS — SIN CAMBIOS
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
# CACHE + PREDICCIONES — SIN CAMBIOS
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
# ESTADO PARTIDO — SIN CAMBIOS
# ============================================================================
def obtener_estado_partido(match_id):
    key = f"estado_partido_{match_id}"
    cached = cache_get(key, TTL_ESTADO_PARTIDO)
    if cached is not None: return cached
    try:
        m = _get_match(match_id)
        if not m: return None
        status = m.get('status', 'SCHEDULED')
        ft = m.get('score', {}).get('fullTime', {}) or {}
        result = {
            'status': status,
            'fh': ft.get('home'),
            'fa': ft.get('away'),
            'utcDate': m.get('utcDate', ''),
        }
        cache_set(key, result)
        return result
    except Exception as e:
        log(f"⚠️ estado partido {match_id}: {e}")
        return None


def formatear_estado_apuesta(estado_partido, fecha_guardada):
    if not estado_partido: return "⏳ Esperando info"
    status = estado_partido['status']
    fh = estado_partido['fh']; fa = estado_partido['fa']
    if status == 'FINISHED':
        return f"✅ <b>FINALIZADO</b> · {fh}-{fa}" if fh is not None else "✅ <b>FINALIZADO</b>"
    if status == 'IN_PLAY':
        return f"🔴 <b>EN VIVO</b> · {fh}-{fa}" if fh is not None else "🔴 <b>EN VIVO</b>"
    if status == 'PAUSED':
        return f"⏸ <b>DESCANSO</b> · {fh}-{fa}" if fh is not None else "⏸ <b>DESCANSO</b>"
    if status == 'SUSPENDED': return "⚠️ <b>SUSPENDIDO</b>"
    if status == 'POSTPONED': return "📅 <b>APLAZADO</b>"
    if status == 'CANCELLED': return "❌ <b>CANCELADO</b>"
    try:
        dt = datetime.fromisoformat(estado_partido['utcDate'].replace("Z", "+00:00"))
        dt_ajustada = dt - timedelta(hours=4)
        ahora = datetime.now()
        delta = dt_ajustada - ahora
        if delta.days == 0:
            return f"⏳ <b>NO HA COMENZADO</b> · hoy {dt_ajustada.strftime('%H:%M')}"
        elif delta.days == 1:
            return f"⏳ <b>NO HA COMENZADO</b> · mañana {dt_ajustada.strftime('%H:%M')}"
        elif delta.days > 1:
            return f"⏳ <b>NO HA COMENZADO</b> · {dt_ajustada.strftime('%d/%m %H:%M')}"
        else:
            return f"⏳ <b>NO HA COMENZADO</b> · {dt_ajustada.strftime('%H:%M')}"
    except:
        return f"⏳ <b>NO HA COMENZADO</b> · {fecha_guardada}"


# ============================================================================
# VERIFICACIÓN === FIX: notificado solo si el envío tiene éxito
# ============================================================================
def verificar_prediccion(pid, mid, merc, sel):
    try:
        m = _get_match(mid)
        if not m or m.get('status') != 'FINISHED': return None
        ft = m.get('score', {}).get('fullTime', {}) or {}
        ft_h, ft_a = ft.get('home'), ft.get('away')
        if ft_h is None or ft_a is None: return None
        ok = verificar_seleccion(merc, sel, ft_h, ft_a)
        return (ok, ft_h, ft_a)
    except Exception as e:
        log(f"⚠️ verificar {pid}: {e}"); return None


async def job_verificar_predicciones(context):
    log("🔍 Job verificación")
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            # === FIX: incluye ya-verificados-pero-no-notificados (reintento)
            cur.execute("""SELECT id,user_id,match_id,mercado,seleccion,cuota,local,visitante,
                fecha,prob_seleccion,estado,resultado_real
                FROM predicciones
                WHERE notificado=0 AND mercado IS NOT NULL
                  AND (estado='pendiente' OR estado IN ('acierto','fallo'))
                ORDER BY id ASC LIMIT 100""")
            rows = cur.fetchall()
    except Exception as e:
        log(f"❌ {e}"); return

    proc = 0
    for pid, uid, mid, merc, sel, cuota, loc, vis, fecha, prob_sel, est_actual, rr_actual in rows:
        # === FIX: si ya está verificado, solo notificar
        if est_actual == 'pendiente':
            res = await asyncio.to_thread(verificar_prediccion, pid, mid, merc, sel)
            if res is None: continue
            ok, ft_h, ft_a = res
            ne = 'acierto' if ok else 'fallo'
            try:
                with get_conn() as conn:
                    conn.cursor().execute("""UPDATE predicciones SET estado=%s, resultado_real=%s,
                        verificado_en=%s WHERE id=%s""",
                        (ne, f"{ft_h}-{ft_a}", datetime.now().isoformat(), pid))
            except Exception as e:
                log(f"❌ {e}"); continue
        else:
            ne = est_actual
            ok = (ne == 'acierto')
            try:
                parts = (rr_actual or "0-0").split("-")
                ft_h, ft_a = int(parts[0]), int(parts[1])
            except:
                ft_h, ft_a = 0, 0

        comentario = await asyncio.to_thread(
            generar_comentario_post_partido,
            loc, vis, merc, sel, ok, ft_h, ft_a, cuota, prob_sel or 0)

        emoji = "🎉" if ok else "😔"
        estado_txt = "ACERTASTE" if ok else "FALLASTE"
        texto = (f"{emoji} <b>{estado_txt}</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                 f"🏆 <b>{esc(loc)} vs {esc(vis)}</b>\n"
                 f"📊 Resultado: <b>{ft_h}-{ft_a}</b>\n"
                 f"🎯 {merc} → {sel}\n💰 Cuota: <b>{cuota}</b>\n\n")
        if comentario:
            texto += f"💬 <i>{esc(comentario)}</i>\n\n"
        texto += f"💝 Si te sirvo, /donar (opcional)"

        try:
            await context.bot.send_message(chat_id=uid, text=texto, parse_mode="HTML")
            # === FIX: notificado=1 SOLO tras envío exitoso
            try:
                with get_conn() as conn:
                    conn.cursor().execute("UPDATE predicciones SET notificado=1 WHERE id=%s", (pid,))
            except: pass
            proc += 1
        except Exception as e:
            log(f"⚠️ no se pudo notificar a {uid}: {e}")
            # queda notificado=0, se reintenta en el próximo job

        await asyncio.sleep(0.5)
    log(f"✅ Job: {proc} procesadas")


# ============================================================================
# API FOOTBALL-DATA — SIN CAMBIOS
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
        d = _get(f"matches/{mid}", ttl=60)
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
# STATS — SIN CAMBIOS
# ============================================================================
def stats_desde_matches(matches, tid, cond):
    ms = [m for m in matches if m.get('status') == 'FINISHED'
          and tid in (m['homeTeam']['id'], m['awayTeam']['id'])]
    ms.sort(key=lambda x: x.get('utcDate', ''), reverse=True)
    if cond == 'home': ms = [m for m in ms if m['homeTeam']['id'] == tid]
    elif cond == 'away': ms = [m for m in ms if m['awayTeam']['id'] == tid]
    if not ms: return None
    tw = w_gf = w_gc = w_pts = 0
    for i, m in enumerate(ms):
        w = math.exp(-i / 5.0)
        tw += w
        ft = m.get('score', {}).get('fullTime', {}) or {}
        fh = ft.get('home', 0) or 0; fa = ft.get('away', 0) or 0
        es_local = m['homeTeam']['id'] == tid
        if es_local:
            w_gf += w * fh; w_gc += w * fa
            pts = 3 if fh > fa else (1 if fh == fa else 0)
        else:
            w_gf += w * fa; w_gc += w * fh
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
# MONTECARLO DC — SIN CAMBIOS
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
        P = self._dc_matrix(xg_l, xg_v)
        flat = P.flatten()
        idx = np.random.choice(len(flat), size=self.n, p=flat)
        ft_l, ft_v = np.unravel_index(idx, P.shape)
        return self._calcular_mercados(ft_l, ft_v, xg_l, xg_v)

    def _calcular_mercados(self, ft_l, ft_v, xg_l, xg_v):
        ft_t = ft_l + ft_v
        def pct(arr): return float(np.mean(arr)) * 100
        return {
            '1': pct(ft_l > ft_v), 'X': pct(ft_l == ft_v), '2': pct(ft_l < ft_v),
            'over_05': pct(ft_t > 0.5), 'under_05': pct(ft_t < 0.5),
            'over_15': pct(ft_t > 1.5), 'under_15': pct(ft_t < 1.5),
            'over_25': pct(ft_t > 2.5), 'under_25': pct(ft_t < 2.5),
            'over_35': pct(ft_t > 3.5), 'under_35': pct(ft_t < 3.5),
            'ambos_marcan': pct((ft_l > 0) & (ft_v > 0)),
            'win_nil_local': pct((ft_l > 0) & (ft_v == 0)),
            'win_nil_visitante': pct((ft_v > 0) & (ft_l == 0)),
            'dnb_local': pct(ft_l > ft_v) / max(pct(ft_l != ft_v) / 100, 0.001),
            'dnb_visitante': pct(ft_v > ft_l) / max(pct(ft_l != ft_v) / 100, 0.001),
            'ah_l_menos1': pct((ft_l - ft_v) >= 2),
            'ah_v_menos1': pct((ft_v - ft_l) >= 2),
            'xg_local': float(xg_l), 'xg_visitante': float(xg_v),
            'xg_total': float(xg_l + xg_v),
            'goles_total_medio': float(np.mean(ft_t)),
            'goles_local_medio': float(np.mean(ft_l)),
            'goles_visitante_medio': float(np.mean(ft_v)),
        }


# ============================================================================
# PNG — SIN CAMBIOS
# ============================================================================
def _trunc(s, n=14): return s if len(s) <= n else s[:n-1] + "…"


def generar_png_analisis(info, m):
    fig = Figure(figsize=(10, 13), facecolor='#0f1923')
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 10); ax.set_ylim(0, 13); ax.axis('off')
    ax.add_patch(Rectangle((0, 12), 10, 1, facecolor='#1a2332'))
    ax.text(5, 12.65, 'MAXSTATS', color='#f1c40f', fontsize=22,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 12.15, f"Análisis de Max · {info['liga_nombre']}", color='#7f8c8d', fontsize=11,
            ha='center', va='center')
    ax.text(2.5, 11.1, _trunc(info['home'], 15), color='#3498db', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 11.1, 'VS', color='#e74c3c', fontsize=15, ha='center', va='center', fontweight='bold')
    ax.text(7.5, 11.1, _trunc(info['away'], 15), color='#e74c3c', fontsize=17,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 10.4, info['fecha'], color='#7f8c8d', fontsize=10, ha='center', va='center')
    ax.text(5, 9.6, 'PROBABILIDADES 1X2', color='white', fontsize=13,
            ha='center', va='center', fontweight='bold')
    y = 8.85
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
    ax.add_patch(FancyBboxPatch((1, 7.2), 8, 0.75, boxstyle="round,pad=0.05",
                                 facecolor='#1a2332', edgecolor=pc, linewidth=2.5))
    ax.text(5, 7.55, f'{pt}  ({maxp:.1f}%)', color=pc, fontsize=14,
            ha='center', va='center', fontweight='bold')
    ax.text(5, 6.7, 'GOLES ESPERADOS', color='white', fontsize=12,
            ha='center', va='center', fontweight='bold')
    y = 6.2
    for lbl, val in [('xG Local', m['xg_local']), ('xG Visitante', m['xg_visitante']),
                      ('Total FT', m['xg_total'])]:
        ax.text(1.5, y, lbl, color='#bdc3c7', fontsize=10, ha='left', va='center')
        ax.text(8.5, y, f'{val:.2f}', color='#ecf0f1', fontsize=11, ha='right', va='center', fontweight='bold')
        y -= 0.4
    extra_y = 4.7
    if info.get('home_stats') and info['home_stats'].get('factor_forma') is not None:
        ax.text(1.5, extra_y, f'Forma {_trunc(info["home"],10)}: {info["home_stats"]["factor_forma"]*100:.0f}% · Pos: {info["home_stats"].get("posicion","-")}',
                color='#3498db', fontsize=9, ha='left', va='center')
    if info.get('away_stats') and info['away_stats'].get('factor_forma') is not None:
        ax.text(1.5, extra_y - 0.3, f'Forma {_trunc(info["away"],10)}: {info["away_stats"]["factor_forma"]*100:.0f}% · Pos: {info["away_stats"].get("posicion","-")}',
                color='#e74c3c', fontsize=9, ha='left', va='center')
    if info.get('h2h'):
        h = info['h2h']
        ax.text(1.5, extra_y - 0.6, f'H2H: {h["wins_a"]}L-{h["draws"]}E-{h["wins_b"]}V',
                color='#f1c40f', fontsize=9, ha='left', va='center')
    ax.text(5, 3.7, 'MERCADOS', color='white', fontsize=12,
            ha='center', va='center', fontweight='bold')
    y = 3.2
    for lbl, val in [('Over 1.5', m['over_15']), ('Over 2.5', m['over_25']),
                      ('Over 3.5', m['over_35']), ('BTTS', m['ambos_marcan'])]:
        ax.text(1.3, y, lbl, color='#bdc3c7', fontsize=10, ha='left', va='center')
        ax.add_patch(Rectangle((4.8, y-0.10), 3.5, 0.20, facecolor='#2c3e50'))
        ax.add_patch(Rectangle((4.8, y-0.10), 3.5*(val/100), 0.20, facecolor='#3498db'))
        ax.text(8.5, y, f'{val:.1f}%', color='#3498db', fontsize=10, ha='right', va='center', fontweight='bold')
        y -= 0.42
    if maxp > 50: conf, cc = 'ALTA', '#2ecc71'
    elif maxp > 40: conf, cc = 'MEDIA', '#f1c40f'
    else: conf, cc = 'BAJA', '#e67e22'
    ax.add_patch(FancyBboxPatch((3.5, 0.4), 3, 0.4, boxstyle="round,pad=0.05",
                                 facecolor=cc, edgecolor='none'))
    ax.text(5, 0.6, f'CONFIANZA {conf}', color='white', fontsize=11,
            ha='center', va='center', fontweight='bold')
    ax.text(0.3, 0.1, f'Partido #{info["match_id"]}', color='#7f8c8d', fontsize=9,
            ha='left', va='center')
    ax.text(9.7, 0.1, datetime.now().strftime('%d/%m/%Y %H:%M'),
            color='#7f8c8d', fontsize=9, ha='right', va='center')
    buf = BytesIO()
    fig.savefig(buf, format='png', dpi=100, facecolor='#0f1923', bbox_inches='tight', pad_inches=0.1)
    buf.seek(0); return buf


# ============================================================================
# STATE + MIDDLEWARE — SIN CAMBIOS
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
                    "✅ <b>Perfecto.</b> Ya podemos empezar.\n\nEscribe /start cuando quieras.",
                    parse_mode="HTML")
                raise ApplicationHandlerStop
            if update.callback_query and update.callback_query.data:
                if update.callback_query.data.startswith("tyc:"): return
            if update.callback_query:
                await update.callback_query.answer("Primero acepta los términos", show_alert=True)
                raise ApplicationHandlerStop
            if update.effective_chat and update.effective_chat.type == "private":
                await enviar_terminos(update, context)
                raise ApplicationHandlerStop
            raise ApplicationHandlerStop
    except ApplicationHandlerStop: raise
    except Exception as e:
        log(f"⚠️ T&C: {e}")
    return


async def enviar_terminos(update, context):
    kb = [[InlineKeyboardButton("✅ Acepto y quiero empezar", callback_data="tyc:aceptar")]]
    if update.message:
        await update.message.reply_text(TEXTO_TERMINOS, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    else:
        await update.callback_query.edit_message_text(TEXTO_TERMINOS, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


# ============================================================================
# HANDLERS
# ============================================================================
async def cmd_start(update, context):
    texto = (f"👋 Hola, soy <b>Max</b>.\n━━━━━━━━━━━━━━━━━━━━\n"
             f"Tu analista de confianza, <b>100% gratis</b>.\n\n¿Qué hacemos hoy?")
    kb = [
        [InlineKeyboardButton("⚽ Analizar partido", callback_data="menu:predecir"),
         InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds")],
        [InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen"),
         InlineKeyboardButton("💝 Donar", callback_data="donar:info")],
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
    kb = [
        [InlineKeyboardButton("⚽ Analizar partido", callback_data="menu:predecir"),
         InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds")],
        [InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen"),
         InlineKeyboardButton("💝 Donar", callback_data="donar:info")],
        [InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
    ]
    await q.edit_message_text(
        f"✅ <b>¡Perfecto!</b>\n\n👋 Soy <b>Max</b>, ya estamos listos.\n"
        f"━━━━━━━━━━━━━━━━━━━━\n¿Qué analizamos hoy?",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


async def cmd_terminos(update, context): await enviar_terminos(update, context)


async def cmd_donar(update, context):
    await _mostrar_donacion(update, context, edit=False)


async def _mostrar_donacion(update, context, edit=False):
    texto = (
        f"💝 <b>Apoya a MaxStats</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Soy <b>Max</b> y este bot es <b>100% gratis</b>.\n\n"
        f"Si te sirve y quieres ayudarme a seguir funcionando, "
        f"puedes hacer una donación <b>opcional</b> desde <b>{DONACION_SUGERIDA} CUP</b>.\n\n"
        f"📲 <b>Datos de transferencia:</b>\n"
        f"  💳 Tarjeta: {code(esc(TARJETA))}\n"
        f"  🔢 Confirmación: {code(esc(NUM_VERIFICACION))}\n"
        f"  💰 Importe sugerido: <b>{DONACION_SUGERIDA} CUP</b>\n\n"
        f"<i>Nunca es obligatorio. Pero se agradece muchísimo 💛</i>\n\n"
        f"<b>Gracias por confiar en mí.</b>")
    kb = [[InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]
    if edit and update.callback_query:
        await update.callback_query.edit_message_text(texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    else:
        await update.message.reply_text(texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


async def donar_cb(update, context):
    q = update.callback_query; await q.answer()
    await _mostrar_donacion(update, context, edit=True)


# === FIX: /valuebets con nuevo formato y orden por score
async def cmd_valuebets(update, context):
    if not ODDS_API_KEY:
        await update.message.reply_text(
            "⚠️ <b>Value betting no configurado</b>\n\nEl admin debe añadir ODDS_API_KEY.",
            parse_mode="HTML"); return

    await update.message.reply_text("⏳ Buscando value bets en las ligas...", parse_mode="HTML")

    todos_vb = []
    ligas_a_buscar = ["2014", "2021", "2019", "2002", "2015"]

    for cid in ligas_a_buscar:
        try:
            partidos, _ = await asyncio.to_thread(get_partidos_por_jornada, cid, 5)
            for m in partidos[:3]:
                home = m['homeTeam'].get('name', '?')
                away = m['awayTeam'].get('name', '?')
                cuotas = await asyncio.to_thread(obtener_cuotas_reales, cid, home, away)
                if not cuotas: continue
                info_tmp = {
                    "match_id": m['id'], "home_id": m['homeTeam']['id'],
                    "away_id": m['awayTeam']['id'], "home": home, "away": away,
                    "fecha": ajustar_fecha_mostrar(m['utcDate']),
                    "liga": cid, "liga_nombre": COMPETICIONES.get(cid, "?"),
                    "status": m.get('status', ''),
                }
                try:
                    res = await asyncio.to_thread(_predecir, info_tmp)
                    prob = res[0]
                except: continue
                vbs = calcular_value_bets(prob, cuotas)
                for vb in vbs[:2]:
                    vb['partido'] = f"{home} vs {away}"
                    todos_vb.append(vb)
        except Exception as e:
            log(f"⚠️ VB {cid}: {e}")

    if not todos_vb:
        await update.message.reply_text(
            "📭 <b>No hay value bets destacados ahora mismo.</b>\n\n"
            "Puede que las cuotas no estén disponibles o el modelo no vea value.",
            parse_mode="HTML"); return

    # === FIX: ordenar por score y mostrar probabilidades detalladas
    todos_vb.sort(key=lambda x: -x['score'])
    top = todos_vb[:8]

    texto = "💰 <b>MEJORES VALUE BETS</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
    for vb in top:
        emoji = "🟢" if vb['ev'] > 10 else ("🟡" if vb['ev'] > 6 else "⚪")
        sel_label = {'LOCAL':'Local','EMPATE':'Empate','VISITANTE':'Visitante',
                     'OVER':'Over','UNDER':'Under'}.get(vb['seleccion'], vb['seleccion'])
        texto += (
            f"{emoji} <b>{esc(vb['partido'])}</b>\n"
            f"   {esc(vb['casa'])}: {sel_label} @ <b>{vb['cuota']}</b>\n"
            f"   EV: <b>+{vb['ev']:.1f}%</b> · "
            f"Modelo {vb['prob_modelo']:.0f}% → Calibrada {vb['prob_ajustada']:.0f}% "
            f"(Casa {vb['prob_casa']:.0f}%)\n\n"
        )
    texto += "💝 <i>Si te sirvo, /donar (opcional)</i>"
    await update.message.reply_text(texto, parse_mode="HTML")


async def menu_cb(update, context):
    q = update.callback_query; await q.answer()
    accion = q.data.split(":", 1)[1]
    if accion == "main":
        kb = [
            [InlineKeyboardButton("⚽ Analizar partido", callback_data="menu:predecir"),
             InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds")],
            [InlineKeyboardButton("📈 Mi resumen", callback_data="menu:resumen"),
             InlineKeyboardButton("💝 Donar", callback_data="donar:info")],
            [InlineKeyboardButton("ℹ️ Ayuda", callback_data="menu:ayuda")],
        ]
        await q.edit_message_text(
            f"👋 Soy <b>Max</b>.\n━━━━━━━━━━━━━━━━━━━━\n¿Qué hacemos?",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb)); return
    if accion == "predecir":
        items = list(COMPETICIONES.items())
        kb = []
        for i in range(0, len(items), 2):
            row = [InlineKeyboardButton(n, callback_data=f"liga:{c}") for c, n in items[i:i+2]]
            kb.append(row)
        kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")])
        await q.edit_message_text("🏆 <b>¿Qué torneo analizamos?</b>",
                                    parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb)); return
    if accion == "ayuda":
        texto = (
            "ℹ️ <b>CÓMO TRABAJO</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
            "👋 Soy Max. Soy <b>gratis</b>.\n\n"
            "🔮 <b>Flujo:</b>\n  1. Eliges torneo y partido\n  2. Analizo con Dixon-Coles\n"
            "  3. Consulto cuotas reales\n  4. Detecto value bets con EV\n  5. Te explico con IA\n"
            "  6. Registras tu apuesta\n  7. Al terminar, te aviso\n\n"
            "💰 <b>Value Betting:</b>\n  El modelo calcula probabilidades. Comparo con cuotas.\n"
            "  Filto EVs absurdos (>20%) y blend modelo↔mercado.\n"
            "  Usa /valuebets para ver los mejores.\n\n"
            "📊 <b>Mercados:</b>\n  1X2 · Doble · Goles O/U 0.5-3.5 · BTTS · Win Nil · DNB · AH -1\n\n"
            "⚠️ <b>Importante:</b>\n  • Cuotas aproximadas · Full Match (90 min)\n"
            "  • <b>No soy casa de apuestas</b>\n  • Juega con conciencia\n\n"
            "💝 <b>Donaciones:</b> soy gratis. Si te sirvo, /donar.")
        kb = [[InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")]]
        await q.edit_message_text(texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb)); return
    if accion == "resumen": await mostrar_resumen(q); return
    if accion == "mispreds": await mostrar_mispreds(q); return


# ============================================================================
# LIGA → MATCH → ANALISIS CON VALUE BETS
# ============================================================================
async def liga_cb(update, context):
    q = update.callback_query; await q.answer()
    cid = q.data.split(":")[1]; st(q.from_user.id)["liga"] = cid
    await q.edit_message_text(f"⏳ Buscando partidos de {esc(COMPETICIONES[cid])}...", parse_mode="HTML")
    try: partidos, origen = await asyncio.to_thread(get_partidos_por_jornada, cid, 10)
    except Exception as e:
        await q.edit_message_text(f"❌ {esc(str(e))}", parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️", callback_data="menu:predecir")]])); return
    if not partidos:
        await q.edit_message_text(f"No encontré partidos ({esc(origen)}).",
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
    await q.edit_message_text(f"⚽ <b>{esc(origen).capitalize()}</b> — {esc(COMPETICIONES[cid])}\n\nElige un partido.",
                                parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


async def match_cb(update, context):
    q = update.callback_query; await q.answer()
    mid = int(q.data.split(":")[1]); cid = st(q.from_user.id).get("liga")
    await q.edit_message_text("⏳ Analizando partido y consultando cuotas reales...", parse_mode="HTML")
    try:
        match = await asyncio.to_thread(_get_match, mid)
        if not match: raise Exception("No encontrado")
    except Exception as e:
        await q.edit_message_text(f"❌ {esc(str(e))}", parse_mode="HTML",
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
        await q.edit_message_text("⚠️ Este partido ya terminó.", parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️", callback_data=f"liga:{cid}")]])); return

    try:
        res = await asyncio.to_thread(_predecir, info)
        prob, sl, sv, h2h = res
        info['home_stats'] = sl; info['away_stats'] = sv; info['h2h'] = h2h
        st(q.from_user.id)["prob"] = prob
        st(q.from_user.id)["info"] = info
    except Exception as e:
        await q.edit_message_text(f"❌ No pude analizarlo: {code(esc(str(e)))}", parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️", callback_data=f"liga:{cid}")]])); return

    cuotas_reales = None
    value_bets = []
    if ODDS_API_KEY:
        try:
            cuotas_reales = await asyncio.to_thread(obtener_cuotas_reales, cid, info['home'], info['away'])
            if cuotas_reales:
                value_bets = calcular_value_bets(prob, cuotas_reales)
                st(q.from_user.id)["cuotas_reales"] = cuotas_reales
                st(q.from_user.id)["value_bets"] = value_bets
        except Exception as e:
            log(f"⚠️ odds en match_cb: {e}")

    analisis_llm = None
    if _llm_model:
        try:
            if value_bets:
                analisis_llm = await asyncio.to_thread(explicar_value_bets_llm, info, prob, value_bets)
            else:
                analisis_llm = await asyncio.to_thread(generar_analisis_llm, info, prob, sl, sv, h2h)
        except Exception as e:
            log(f"⚠️ LLM: {e}")

    try:
        png = await asyncio.to_thread(generar_png_analisis, info, prob)
    except Exception as e:
        await q.edit_message_text(f"⚠️ PNG falló: {esc(str(e))}", parse_mode="HTML"); return

    maxp = max(prob['1'], prob['X'], prob['2'])
    pred = f"🏠 {info['home']}" if maxp == prob['1'] else (f"✈️ {info['away']}" if maxp == prob['2'] else "🤝 Empate")
    conf = "ALTA" if maxp > 50 else ("MEDIA" if maxp > 40 else "BAJA")

    texto = (f"👋 Listo, aquí está mi análisis.\n\n"
             f"🏆 <b>{esc(info['home'])} vs {esc(info['away'])}</b>\n"
             f"📅 {esc(info['fecha'])} · {esc(info['liga_nombre'])}\n\n"
             f"🔮 <b>{esc(pred)}</b> ({maxp:.1f}%) · Confianza: <b>{conf}</b>\n\n")

    if analisis_llm:
        texto += f"💬 <i>{esc(analisis_llm)}</i>\n\n"

    # === FIX: mostrar probabilidades detalladas en value bets
    if value_bets:
        texto += "💰 <b>VALUE BETS DETECTADOS:</b>\n"
        for vb in value_bets[:3]:
            emoji_ev = "🟢" if vb['ev'] > 8 else ("🟡" if vb['ev'] > 5 else "⚪")
            sel_label = {'LOCAL':'Local','EMPATE':'Empate','VISITANTE':'Visitante',
                         'OVER':'Over','UNDER':'Under'}.get(vb['seleccion'], vb['seleccion'])
            texto += (
                f"{emoji_ev} <b>{esc(vb['casa'])}</b>: {sel_label} @ <b>{vb['cuota']}</b>\n"
                f"   EV: <b>+{vb['ev']:.1f}%</b> · "
                f"Modelo {vb['prob_modelo']:.0f}% → Calibrada {vb['prob_ajustada']:.0f}% "
                f"(Casa {vb['prob_casa']:.0f}%)\n"
            )
        texto += "\n"
    elif cuotas_reales:
        texto += "📊 <i>Cuotas reales consultadas, pero sin value bets claros (EV fuera de rango sano)</i>\n\n"
    elif ODDS_API_KEY:
        texto += "📭 <i>Sin cuotas disponibles para este partido</i>\n\n"

    texto += (f"⚽ Goles FT: <b>{prob['goles_total_medio']:.2f}</b>\n"
              f"📈 Over 2.5: {prob['over_25']:.0f}%  ·  BTTS: {prob['ambos_marcan']:.0f}%\n\n"
              f"💡 ¿Apostaste? Regístralo y te aviso cuando termine.\n"
              f"💝 Si te sirvo, /donar (opcional)")

    kb = [
        [InlineKeyboardButton("💰 Registrar apuesta", callback_data="reg:apuesta"),
         InlineKeyboardButton("💝 Donar", callback_data="donar:info")],
        [InlineKeyboardButton("⚽ Otro", callback_data="menu:predecir"),
         InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await context.bot.send_photo(chat_id=q.from_user.id, photo=png, caption=texto,
                                  parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    try: await q.delete_message()
    except: pass


async def registrar_apuesta_cb(update, context):
    q = update.callback_query; await q.answer()
    info = st(q.from_user.id).get("info"); prob = st(q.from_user.id).get("prob")
    value_bets = st(q.from_user.id).get("value_bets", [])
    if not info or not prob:
        await q.edit_message_caption(caption="❌ Sesión expirada. Usa /start", parse_mode="HTML"); return

    texto = (f"💰 <b>Registremos tu apuesta</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
             f"🏆 <b>{esc(info['home'])} vs {esc(info['away'])}</b>\n\n")
    if value_bets:
        texto += f"💡 <i>Tienes {len(value_bets)} value bets detectados. Los verás marcados con 💰 en cada mercado.</i>\n\n"
    texto += (f"⚠️ Las cuotas son <b>aproximadas</b>, Full Match (90 min). "
              f"No son oficiales. <b>No soy casa de apuestas</b>.\n\n"
              f"👉 <b>¿En qué mercado apostaste?</b>")
    kb = [
        [InlineKeyboardButton("⚽ 1X2", callback_data="mkt:1X2"),
         InlineKeyboardButton("🔀 Doble", callback_data="mkt:DOBLE")],
        [InlineKeyboardButton("🥅 BTTS", callback_data="mkt:BTTS"),
         InlineKeyboardButton("⚽ O/U 0.5", callback_data="mkt:GOLES_05")],
        [InlineKeyboardButton("⚽ O/U 1.5", callback_data="mkt:GOLES_15"),
         InlineKeyboardButton("⚽ O/U 2.5", callback_data="mkt:GOLES_25")],
        [InlineKeyboardButton("⚽ O/U 3.5", callback_data="mkt:GOLES_35"),
         InlineKeyboardButton("🚫 Win Nil", callback_data="mkt:WIN_NIL")],
        [InlineKeyboardButton("💰 DNB", callback_data="mkt:DNB"),
         InlineKeyboardButton("⚖️ AH L-1", callback_data="mkt:AH_L_M1")],
        [InlineKeyboardButton("⚖️ AH V-1", callback_data="mkt:AH_V_M1")],
        [InlineKeyboardButton("⬅️ Volver", callback_data="menu:main")],
    ]
    try: await q.edit_message_caption(caption=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    except: await context.bot.send_message(chat_id=q.from_user.id, text=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


async def mkt_cb(update, context):
    q = update.callback_query; await q.answer()
    mkey = q.data.split(":")[1]
    info = st(q.from_user.id).get("info"); prob = st(q.from_user.id).get("prob")
    value_bets = st(q.from_user.id).get("value_bets", [])
    if not info or not prob:
        await q.edit_message_caption(caption="❌ Sesión expirada. Usa /start", parse_mode="HTML"); return
    cfg = MERCADOS.get(mkey)
    if not cfg: return
    vb_selecciones = set()
    for vb in value_bets:
        if vb['mercado'] == mkey:
            vb_selecciones.add(vb['seleccion'])
    kb = []
    for i in range(0, len(cfg['opciones']), 2):
        row = []
        for k, t, fn in cfg['opciones'][i:i+2]:
            p = fn(prob); cuota = prob_a_cuota(p)
            marca = "💰" if k in vb_selecciones else ""
            row.append(InlineKeyboardButton(f"{marca}{t} @{cuota:.2f}", callback_data=f"sel:{mkey}:{k}"))
        kb.append(row)
    kb.append([InlineKeyboardButton("⬅️ Volver", callback_data="reg:apuesta")])
    texto = (f"📊 <b>{esc(cfg['titulo'])}</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
             f"🏆 {esc(info['home'])} vs {esc(info['away'])}\n\n"
             f"<i>Cuotas aproximadas · Full Match 90 min</i>\n\n")
    if vb_selecciones:
        texto += f"💰 <b>Marcadas con 💰 tienen value bet</b>\n\n"
    texto += f"<b>¿Cuál fue tu apuesta?</b>"
    try: await q.edit_message_caption(caption=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    except: await context.bot.send_message(chat_id=q.from_user.id, text=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


async def sel_cb(update, context):
    q = update.callback_query; await q.answer("✅ Apuesta registrada")
    parts = q.data.split(":")
    if len(parts) != 3: return
    mkey, skey = parts[1], parts[2]
    info = st(q.from_user.id).get("info"); prob = st(q.from_user.id).get("prob")
    value_bets = st(q.from_user.id).get("value_bets", [])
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

    es_vb = any(vb['mercado'] == mkey and vb['seleccion'] == skey for vb in value_bets)
    vb_info = ""
    if es_vb:
        for vb in value_bets:
            if vb['mercado'] == mkey and vb['seleccion'] == skey:
                # === FIX: mostrar prob calibrada
                vb_info = (f"\n💰 <b>VALUE BET</b> · {vb['casa']} @ {vb['cuota']} · "
                           f"EV +{vb['ev']:.1f}% · "
                           f"Modelo {vb['prob_modelo']:.0f}% → Calibrada {vb['prob_ajustada']:.0f}% "
                           f"(Casa {vb['prob_casa']:.0f}%)\n")
                break

    texto = (f"✅ <b>Apuesta registrada</b>\n━━━━━━━━━━━━━━━━━━━━\n"
             f"🏆 <b>{esc(info['home'])} vs {esc(info['away'])}</b>\n📅 {esc(info['fecha'])}\n\n"
             f"📊 <b>{esc(cfg['titulo'])}</b>\n👉 {esc(lbl)}\n"
             f"💰 Cuota modelo: <b>{cuota}</b> · Prob: <b>{p_sel:.1f}%</b>\n"
             f"{vb_info}\n🆔 #{pid}\n\n"
             f"<i>⚠️ Cuota aproximada · Full Match 90 min</i>\n\n"
             f"Te aviso cuando termine. Síguela con /misapuestas\n\n"
             f"💝 Si te sirvo, /donar (opcional)")

    kb = [[InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds"),
           InlineKeyboardButton("💝 Donar", callback_data="donar:info")],
          [InlineKeyboardButton("⚽ Otra", callback_data="menu:predecir"),
           InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]
    try: await q.edit_message_caption(caption=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
    except: await context.bot.send_message(chat_id=q.from_user.id, text=texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

    if GRUPO_ID:
        try:
            un = esc(q.from_user.username or q.from_user.first_name or "usuario")
            await context.bot.send_message(chat_id=GRUPO_ID,
                text=f"🆕 <b>Apuesta</b>\n👤 @{un}\n{esc(info['home'])} vs {esc(info['away'])}\n{esc(cfg['titulo'])} → {esc(lbl)}\nCuota: <b>{cuota}</b>{vb_info}",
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
# MIS APUESTAS — SIN CAMBIOS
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
                [InlineKeyboardButton("🏠 Menú", callback_data="menu:main")]]))
        return
    await q.edit_message_text("⏳ Consultando estado de tus apuestas...", parse_mode="HTML")
    texto = "📋 <b>Tus apuestas en vivo</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for r in rows:
        pid, loc, vis, f, mk, sk, cu, ps, est, ln, mid = r
        cfg = MERCADOS.get(mk, {})
        lbl = next((x[1] for x in cfg.get('opciones',[]) if x[0]==sk), sk)
        if est == 'pendiente' and mid:
            estado_partido = await asyncio.to_thread(obtener_estado_partido, mid)
            estado_txt = formatear_estado_apuesta(estado_partido, f)
        elif est == 'acierto': estado_txt = "✅ <b>ACERTASTE</b>"
        elif est == 'fallo': estado_txt = "❌ <b>FALLASTE</b>"
        else: estado_txt = "❓"
        emoji = {"pendiente":"⏳","acierto":"✅","fallo":"❌"}.get(est,"❓")
        texto += (f"\n{emoji} <b>#{pid}</b> — {esc(loc)} vs {esc(vis)}\n"
                  f"  📊 {esc(cfg.get('corto',mk))}: {esc(lbl)} @ {cu}\n  {estado_txt}\n")
    texto += "\n💝 <i>Si te sirvo, /donar (opcional)</i>"
    kb = [
        [InlineKeyboardButton("🔄 Actualizar", callback_data="menu:mispreds"),
         InlineKeyboardButton("⚽ Nueva", callback_data="menu:predecir")],
        [InlineKeyboardButton("💝 Donar", callback_data="donar:info"),
         InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await q.edit_message_text(texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


async def cmd_mispreds(update, context):
    user_id = update.effective_user.id
    rows = predicciones_user(user_id, 10)
    if not rows:
        await update.message.reply_text(
            "📋 <b>Aún no tienes apuestas registradas.</b>\n\n"
            "Analiza un partido, registra tu apuesta y la sigo por ti.\n\nUsa /start",
            parse_mode="HTML"); return
    await update.message.reply_text("⏳ Consultando estado...", parse_mode="HTML")
    texto = "📋 <b>Tus apuestas en vivo</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for r in rows:
        pid, loc, vis, f, mk, sk, cu, ps, est, ln, mid = r
        cfg = MERCADOS.get(mk, {})
        lbl = next((x[1] for x in cfg.get('opciones',[]) if x[0]==sk), sk)
        if est == 'pendiente' and mid:
            estado_partido = await asyncio.to_thread(obtener_estado_partido, mid)
            estado_txt = formatear_estado_apuesta(estado_partido, f)
        elif est == 'acierto': estado_txt = "✅ <b>ACERTASTE</b>"
        elif est == 'fallo': estado_txt = "❌ <b>FALLASTE</b>"
        else: estado_txt = "❓"
        emoji = {"pendiente":"⏳","acierto":"✅","fallo":"❌"}.get(est,"❓")
        texto += (f"\n{emoji} <b>#{pid}</b> — {esc(loc)} vs {esc(vis)}\n"
                  f"  📊 {esc(cfg.get('corto',mk))}: {esc(lbl)} @ {cu}\n  {estado_txt}\n")
    texto += "\n💝 <i>Si te sirvo, /donar (opcional)</i>"
    kb = [
        [InlineKeyboardButton("🔄 Actualizar", callback_data="menu:mispreds"),
         InlineKeyboardButton("⚽ Nueva", callback_data="menu:predecir")],
        [InlineKeyboardButton("💝 Donar", callback_data="donar:info"),
         InlineKeyboardButton("🏠 Menú", callback_data="menu:main")],
    ]
    await update.message.reply_text(texto, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


# ============================================================================
# RESUMEN — SIN CAMBIOS
# ============================================================================
async def mostrar_resumen(q):
    a, f, p = resumen_user(q.from_user.id)
    tot = a + f; pct = (a/tot*100) if tot else 0
    t = (f"📈 <b>Tu resumen</b>\n━━━━━━━━━━━━━━━━━━━━\n"
         f"✅ Aciertos: {a}\n❌ Fallos: {f}\n⏳ Pendientes: {p}\n"
         f"🎯 Efectividad: <b>{pct:.1f}%</b> ({tot})\n\n"
         f"💝 <i>Si te sirvo, /donar (opcional)</i>")
    kb = [[InlineKeyboardButton("📋 Mis apuestas", callback_data="menu:mispreds"),
           InlineKeyboardButton("💝 Donar", callback_data="donar:info")],
          [InlineKeyboardButton("🏠", callback_data="menu:main")]]
    await q.edit_message_text(t, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


async def cmd_resumen(update, context):
    a, f, p = resumen_user(update.effective_user.id)
    tot = a + f; pct = (a/tot*100) if tot else 0
    await update.message.reply_text(
        f"📈 ✅{a} · ❌{f} · ⏳{p}\n🎯 {pct:.1f}%\n\n💝 /donar (opcional)",
        parse_mode="HTML")


# ============================================================================
# OTROS
# ============================================================================
async def cmd_ligas(update, context):
    items = list(COMPETICIONES.items())
    kb = []
    for i in range(0, len(items), 2):
        row = [InlineKeyboardButton(n, callback_data=f"liga:{c}") for c, n in items[i:i+2]]
        kb.append(row)
    kb.append([InlineKeyboardButton("🏠", callback_data="menu:main")])
    await update.message.reply_text("🏆 <b>¿Qué torneo?</b>", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


async def cmd_ayuda(update, context):
    await update.message.reply_text(
        "ℹ️ <b>Comandos</b>\n/start — Empezar\n/ligas — Torneos\n/misapuestas — En vivo\n"
        "/resumen — Historial\n/valuebets — Mejores value bets del día\n"
        "/donar — Apoyar (opcional)\n/terminos — T&C\n/whoami — Tu ID",
        parse_mode="HTML")


async def cmd_about(update, context):
    ia = "🧠 Activa" if _llm_model else "❌ No configurada"
    odds = "💰 Activa" if ODDS_API_KEY else "❌ No configurada"
    await update.message.reply_text(
        f"🏆 <b>MaxStats</b>\n\n👋 Soy Max, tu analista de confianza.\n\n"
        f"📊 Modelo Dixon-Coles\n🤖 IA: {ia}\n💰 Value Betting: {odds}\n"
        f"✅ Verificación automática\n📺 Seguimiento en vivo\n"
        f"💝 <b>100% gratis</b> (donaciones opcionales)\n\n"
        f"⚠️ No soy casa de apuestas.",
        parse_mode="HTML")


async def cmd_whoami(update, context):
    u = update.effective_user
    tyc = "✅" if ha_aceptado_terminos(u.id) else "❌"
    rol = "👑 Admin" if u.id == ADMIN_ID else "👤 Usuario"
    ia = "🧠 Activa" if _llm_model else "❌ No configurada"
    odds = "💰 Activa" if ODDS_API_KEY else "❌ No configurada"
    await update.message.reply_text(
        f"👤 <b>Tu info</b>\n\n🆔 {code(u.id)}\n📛 @{esc(u.username or 'N/A')}\n"
        f"🔑 {rol}\n📜 T&C: {tyc}\n🤖 IA: {ia}\n💰 Odds: {odds}",
        parse_mode="HTML")


# ============================================================================
# ADMIN — SIN CAMBIOS
# ============================================================================
async def cmd_dbinfo(update, context):
    if update.effective_user.id != ADMIN_ID: return
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM usuarios_aceptaron_terminos"); u = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM predicciones"); p = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM predicciones WHERE estado='pendiente'"); pend = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM cache"); c = cur.fetchone()[0]
        ia = "🧠 ON" if _llm_model else "❌ OFF"
        odds = "💰 ON" if ODDS_API_KEY else "❌ OFF"
        await update.message.reply_text(
            f"💾 <b>DB MaxStats</b>\n👥 {u} usuarios · 📊 {p} apuestas\n"
            f"⏳ {pend} pendientes · 💾 {c} cache\n🤖 IA: {ia} · 💰 Odds: {odds}",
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
    except Exception as e:
        await update.message.reply_text(f"❌ {esc(str(e))}", parse_mode="HTML"); return
    pct = (a/tot*100) if tot else 0
    t = (f"📊 <b>ESTADÍSTICAS</b>\n━━━━━━━━━━━━━━━━━━━━\n"
         f"🎯 Aciertos: <b>{a}</b>\n❌ Fallos: <b>{f}</b>\n⏳ Pend: <b>{p}</b>\n"
         f"📈 Efectividad: <b>{pct:.1f}%</b>\n━━━━━━━━━━━━━━━━━━━━\n\n")
    if top:
        t += "🏆 <b>Top usuarios:</b>\n"
        for i, (uid, un, ok, ko) in enumerate(top, 1):
            tt = ok + ko; pp = (ok/tt*100) if tt else 0
            t += f"  {i}. @{esc(un or f'user_{uid}')}: {ok}/{ko} ({pp:.0f}%)\n"
    await update.message.reply_text(t, parse_mode="HTML")


async def cmd_verificar(update, context):
    if update.effective_user.id != ADMIN_ID: return
    await update.message.reply_text("🔍 Verificando...")
    try:
        await job_verificar_predicciones(context)
        await update.message.reply_text("✅ OK")
    except Exception as e:
        await update.message.reply_text(f"❌ {esc(str(e))}", parse_mode="HTML")


# ============================================================================
# MAIN
# ============================================================================
def main():
    if not TELEGRAM_TOKEN: log("❌ Faltan tokens"); return
    if not FD_KEY: return
    if not DATABASE_URL: return
    init_pool(); init_db()
    init_llm()
    log(f"👑 Admin: {ADMIN_ID}")
    log(f"💝 Donación: {DONACION_SUGERIDA} CUP")
    log(f"📊 Dixon-Coles rho={RHO_DC}")
    log(f"🕐 Ajuste: -4h")
    log(f"🏆 {len(COMPETICIONES)} ligas")
    log(f"🆓 ACCESO LIBRE")
    log(f"🤖 IA: {'ON' if _llm_model else 'OFF'}")
    log(f"💰 The Odds API: {'ON' if ODDS_API_KEY else 'OFF'}")
    log(f"⚖️  Value betting: EV {EV_MINIMO*100:.0f}%–{EV_MAXIMO*100:.0f}% · "
        f"alpha={ALPHA_MODELO} · max disagreement {MAX_DISAGREEMENT_PP}pp")
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(MessageHandler(filters.ALL, auth_middleware), group=-1)
    app.add_handler(CallbackQueryHandler(auth_middleware), group=-1)
    for cmd, fn in [("start", cmd_start), ("menu", cmd_start), ("terminos", cmd_terminos),
                     ("donar", cmd_donar), ("ligas", cmd_ligas),
                     ("mispredicciones", cmd_mispreds), ("misapuestas", cmd_mispreds),
                     ("resumen", cmd_resumen), ("whoami", cmd_whoami),
                     ("ayuda", cmd_ayuda), ("about", cmd_about),
                     ("valuebets", cmd_valuebets),
                     ("dbinfo", cmd_dbinfo), ("statsgeneral", cmd_statsgeneral),
                     ("verificar", cmd_verificar)]:
        app.add_handler(CommandHandler(cmd, fn))
    app.add_handler(CallbackQueryHandler(tyc_cb, pattern="^tyc:"))
    app.add_handler(CallbackQueryHandler(donar_cb, pattern="^donar:"))
    app.add_handler(CallbackQueryHandler(menu_cb, pattern="^menu:"))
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
