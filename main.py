from flask import Flask, request, jsonify
import threading

# === LOCK PARA SERIALIZAR SEÑALES (evita concurrencia) ===
SIGNAL_LOCK = __import__('threading').Lock()
import os
import time
import hashlib
import requests
import secrets
import json

app = Flask(__name__)

# ════════════════════════════════════════════════════════════════════════════
# CONFIGURACIÓN
# ════════════════════════════════════════════════════════════════════════════
BITUNIX_API_KEY = os.environ.get('BITUNIX_API_KEY', '')
BITUNIX_SECRET_KEY = os.environ.get('BITUNIX_SECRET_KEY', '')
BITUNIX_BASE_URL = 'https://fapi.bitunix.com'

POSITION_SIZE_PERCENT = float(os.environ.get('POSITION_SIZE_PERCENT', '1.0'))
LEVERAGE = int(os.environ.get('LEVERAGE', '20'))
SFP_ALERT_MODE = os.environ.get('SFP_ALERT_MODE', 'CONFIRMATION')

ENTRY_ORDER_TYPE = os.environ.get('ENTRY_ORDER_TYPE', 'MARKET')
LIMIT_TIMEOUT_MINUTES = int(os.environ.get('LIMIT_TIMEOUT_MINUTES', '15'))

# ═══ FILTRO DE DIRECCIÓN ═══
TRADE_DIRECTION = os.environ.get('TRADE_DIRECTION', 'BOTH').upper()

# ═══ BE + TRAILING STOP ═══
ENABLE_BE = os.environ.get('ENABLE_BE', 'true').lower() == 'true'
BE_ACTIVATION_PCT = float(os.environ.get('BE_ACTIVATION_PCT', '0.75'))
FEE_BUFFER_PCT = float(os.environ.get('FEE_BUFFER_PCT', '0.2'))

# ═══ FILTRO DE SIZING ═══
MAX_RISK_PCT = float(os.environ.get('MAX_RISK_PCT', '2.0'))

# ═══ PARES PAUSADOS ═══
PAUSED_SYMBOLS = [s.strip() for s in os.environ.get('PAUSED_SYMBOLS', 'AAVEUSDT').split(',') if s.strip()]

# ════════════════════════════════════════════════════════════════════════════
# CLASIFICACIÓN DE VOLATILIDAD (solo informativa, no gobierna TP)
# ════════════════════════════════════════════════════════════════════════════
LOW_VOLATILITY_CAPS = [
    'BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'ADA', 'DOGE', 'AVAX',
    'DOT', 'LINK', 'LTC', 'BCH', 'UNI', 'ATOM', 'NEAR',
    'APT', 'ARB', 'OP', 'FIL', 'TRX', 'TON', 'SUI',
    'TAO', 'ENS', 'WLD', 'THETA', 'RAY', 'LDO', 'TIA', 'COMP'
]

def get_volatility_class(symbol):
    """Retorna 'low_vol' o 'high_vol' según capitalización.
    Nota: solo informativa, los TP los fija el webhook del Pine."""
    base = symbol.replace('USDT', '').replace('-USDT', '').replace('_USDT', '').replace('.P', '')
    return 'low_vol' if base in LOW_VOLATILITY_CAPS else 'high_vol'

# ════════════════════════════════════════════════════════════════════════════
# AUTENTICACIÓN
# ════════════════════════════════════════════════════════════════════════════
def sha256_hex(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()

def generate_signature(secret_key, timestamp, nonce, api_key, query_string='', body=''):
    message = f"{nonce}{timestamp}{api_key}{query_string}{body}"
    digest = sha256_hex(message)
    sign = sha256_hex(f"{digest}{secret_key}")
    return sign

def bitunix_request(method, endpoint, params=None, data=None, auth=False, max_retries=3):
    url = f"{BITUNIX_BASE_URL}{endpoint}"
    for attempt in range(max_retries):
        try:
            timestamp = time.strftime('%Y%m%d%H%M%S', time.gmtime())
            nonce = secrets.token_hex(8)
            headers = {'Content-Type': 'application/json', 'language': 'en-US'}
            query_string = ''
            body_str = ''
            if auth:
                headers['api-key'] = BITUNIX_API_KEY
                headers['timestamp'] = timestamp
                headers['nonce'] = nonce
                if params:
                    sorted_params = sorted(params.items())
                    query_string = ''.join([f"{k}{v}" for k, v in sorted_params])
                if data:
                    body_str = json.dumps(data, separators=(',', ':'), sort_keys=True)
                signature = generate_signature(BITUNIX_SECRET_KEY, timestamp, nonce,
                                               BITUNIX_API_KEY, query_string, body_str)
                headers['sign'] = signature
            if method == 'GET':
                response = requests.get(url, params=params, headers=headers, timeout=10)
            elif method == 'POST':
                response = requests.post(url, data=body_str, headers=headers, timeout=10)
            if response.status_code == 200:
                result = response.json()
                if result.get('code') == 0:
                    return result
                if attempt < max_retries - 1:
                    time.sleep(2); continue
                return result
            else:
                if attempt < max_retries - 1:
                    time.sleep(2); continue
        except Exception as e:
            print(f"⚠️ bitunix_request error: {e}")
            if attempt < max_retries - 1:
                time.sleep(2); continue
    return None

# ════════════════════════════════════════════════════════════════════════════
# FUNCIONES DE BITUNIX
# ════════════════════════════════════════════════════════════════════════════
def get_balance():
    result = bitunix_request('GET', '/api/v1/futures/account', auth=True)
    if result and result.get('code') == 0:
        data = result.get('data', {})
        if isinstance(data, list):
            for item in data:
                if item.get('marginCoin') == 'USDT':
                    return float(item.get('available', 0))
        elif isinstance(data, dict):
            return float(data.get('available', 0))
    return 0

def set_leverage(symbol, leverage):
    result = bitunix_request('POST', '/api/v1/futures/account/change_leverage', data={
        'symbol': symbol, 'leverage': leverage, 'marginCoin': 'USDT'}, auth=True)
    return result and result.get('code') == 0

# === PRECISIONES POR SIMBOLO (price_decimals, qty_decimals) ===
SYMBOL_PRECISION = {
    'ETCUSDT':   (3, 2), 'SUIUSDT':   (4, 1), 'TIAUSDT':   (4, 1),
    'ATOMUSDT':  (3, 2), 'COMPUSDT':  (2, 3), 'AVAXUSDT':  (3, 2),
    'THETAUSDT': (4, 1), 'LDOUSDT':   (4, 1), 'RAYUSDT':   (3, 2),
    'PIXELUSDT': (5, 0), 'WLDUSDT':   (4, 1), 'LTCUSDT':   (2, 3),
    'ENSUSDT':   (3, 2), 'BTCUSDT':   (2, 3), 'ETHUSDT':   (2, 3),
    'SOLUSDT':   (3, 2),
}

def _normalize_symbol(symbol):
    s = symbol.upper().replace('.P', '')
    if not s.endswith('USDT'):
        s = s + 'USDT'
    return s

def get_price_precision(price, symbol=None):
    if symbol:
        sym = _normalize_symbol(symbol)
        if sym in SYMBOL_PRECISION:
            return SYMBOL_PRECISION[sym][0]
    if price >= 1000: return 2
    elif price >= 100: return 2
    elif price >= 10: return 2
    elif price >= 1: return 3
    elif price >= 0.1: return 4
    elif price >= 0.01: return 5
    elif price >= 0.001: return 6
    else: return 7

def get_qty_precision(symbol):
    sym = _normalize_symbol(symbol)
    if sym in SYMBOL_PRECISION:
        return SYMBOL_PRECISION[sym][1]
    return 2

def place_order(symbol, side, qty, price=None, reduce_only=False):
    """Entrada MARKET o cierre parcial reduceOnly."""
    order_type = 'MARKET' if price is None else 'LIMIT'
    trade_side = 'CLOSE' if reduce_only else 'OPEN'
    
    print(f"📤 Colocando orden {order_type} {side} de {qty} {symbol}" +
          (f" @ {price}" if price else " (mercado)") +
          (" [REDUCE]" if reduce_only else ""))

    symbol_variations = [symbol, symbol.replace('USDT', '-USDT'), symbol.replace('USDT', '_USDT')]

    if price is not None:
        price = round(price, get_price_precision(price, symbol))

    qty_variations = [
        str(qty), f"{qty:.2f}", f"{qty:.3f}", f"{qty:.4f}",
        str(round(qty, 2)), str(int(qty)), str(int(qty) + 1),
        str(int(qty) + 2), str(int(qty) + 3), str(int(qty) + 5), str(int(qty) + 10),
    ]

    for sym in symbol_variations:
        for qty_str in qty_variations:
            if float(qty_str) <= 0:
                continue
            data = {
                'symbol': sym,
                'qty': qty_str,
                'side': side,
                'tradeSide': trade_side,
                'orderType': order_type
            }
            if order_type == 'LIMIT':
                data['price'] = str(price)
                data['timeInForce'] = 'GTC'
            if reduce_only:
                data['reduceOnly'] = True
            result = bitunix_request('POST', '/api/v1/futures/trade/place_order',
                                     data=data, auth=True, max_retries=1)
            if result and result.get('code') == 0:
                print(f"✅ ¡ORDEN {order_type} EJECUTADA con {sym} qty={qty_str}!")
                return result.get('data'), sym
            else:
                error_msg = result.get('msg', 'Unknown') if result else 'Sin respuesta'
                print(f"   ❌ {error_msg}")
                if 'not allowed to trade' in error_msg:
                    break
    print(f"❌ Ninguna combinación funcionó")
    return None, None

def get_position_id(symbol):
    symbol_variations = [symbol, symbol.replace('USDT', '-USDT'), symbol.replace('USDT', '_USDT')]
    result = bitunix_request('GET', '/api/v1/futures/position/get_pending_positions', auth=True)
    if not result or result.get('code') != 0:
        return None, 0
    data = result.get('data', [])
    if not isinstance(data, list):
        return None, 0
    for pos in data:
        if pos.get('symbol', '') in symbol_variations:
            position_id = pos.get('positionId')
            position_qty = float(
                pos.get('positionQty') or pos.get('qty') or pos.get('size') or
                pos.get('holdQty') or pos.get('positionSize') or 0
            )
            if position_qty > 0:
                return position_id, position_qty
    return None, 0

def get_pending_tpsl_orders(symbol, position_id):
    result = bitunix_request('GET', '/api/v1/futures/tpsl/get_pending_orders',
                             params={'symbol': symbol}, auth=True)
    if result and result.get('code') == 0:
        data = result.get('data', [])
        if isinstance(data, dict):
            data = data.get('list', data.get('orders', []))
        if isinstance(data, list):
            return [o for o in data if str(o.get('positionId')) == str(position_id)]
    return []

def cancel_tpsl_order(symbol, order_id):
    result = bitunix_request('POST', '/api/v1/futures/tpsl/cancel_order', data={
        'symbol': symbol, 'orderId': str(order_id)}, auth=True)
    return result and result.get('code') == 0

def place_tp_sl_combined(symbol, position_id, sl_price, tp_price):
    """Coloca SL y TP juntos en una sola solicitud."""
    print(f"🛡️🎯 Colocando SL={sl_price} + TP={tp_price} para {symbol}...")

    sl_rounded = round(sl_price, get_price_precision(sl_price, symbol))
    tp_rounded = round(tp_price, get_price_precision(tp_price, symbol))

    for o in get_pending_tpsl_orders(symbol, position_id):
        oid = o.get('orderId')
        if oid:
            cancel_tpsl_order(symbol, oid)
            time.sleep(0.5)

    data = {
        'symbol': symbol,
        'positionId': str(position_id),
        'slPrice': str(sl_rounded),
        'tpPrice': str(tp_rounded)
    }

    result = bitunix_request('POST', '/api/v1/futures/tpsl/position/place_order',
                             data=data, auth=True)
    print(f"📦 Respuesta SL+TP: {result}")

    if result and result.get('code') == 0:
        print(f"✅ SL+TP colocados juntos: SL={sl_rounded} TP={tp_rounded}")
        return result.get('data')
    print(f"⚠️ Error colocando SL+TP: {result}")
    return None

def get_current_price(symbol):
    endpoints = [
        ('/api/v1/futures/market/kline', {'symbol': symbol, 'interval': '1m', 'limit': 1}),
        ('/api/v1/futures/market/ticker', {'symbol': symbol}),
    ]
    for endpoint, params in endpoints:
        try:
            result = bitunix_request('GET', endpoint, params=params, auth=False, max_retries=1)
            if result and result.get('code') == 0:
                data = result.get('data', {})
                price = None
                if isinstance(data, list) and len(data) > 0:
                    item = data[0]
                    price = item.get('lastPrice') or item.get('price') or item.get('close')
                    if price is None and isinstance(item, list) and len(item) >= 5:
                        price = item[4]
                elif isinstance(data, dict):
                    price = data.get('lastPrice') or data.get('price') or data.get('close')
                if price is not None:
                    return float(price)
        except Exception:
            continue
    return None

def verify_sltp_placed(symbol, position_id, sl_price, tp_price):
    """Confirma que SL y TP existen."""
    def _price_matches(found, expected, tol=0.0008):
        try:
            found = float(found); expected = float(expected)
        except (ValueError, TypeError):
            return False
        if expected == 0:
            return False
        return abs(found - expected) / expected <= tol

    has_sl = has_tp = False
    for attempt in range(3):
        time.sleep(2)
        orders = get_pending_tpsl_orders(symbol, position_id)
        has_sl = any(o.get('slPrice') and _price_matches(o.get('slPrice'), sl_price) for o in orders)
        has_tp = any(o.get('tpPrice') and _price_matches(o.get('tpPrice'), tp_price) for o in orders)
        if has_sl and has_tp:
            print(f"✅ VERIFICADO: SL y TP activos (intento {attempt+1})")
            return True, True
        print(f"🔍 SL={has_sl} TP={has_tp} (intento {attempt+1}/3)...")
    print(f"❌ NO confirmados (SL={has_sl}, TP={has_tp})")
    return has_sl, has_tp

# ════════════════════════════════════════════════════════════════════════════
# MONITOREO ROBUSTO CON TP ESCALONADO + BE + TRAILING
# ════════════════════════════════════════════════════════════════════════════
def monitor_trade(symbol, entry_price, action, position_id, sl_initial, tp1_price, tp2_price, vol_class, tp_safety):
    """
    Monitor robusto: tolera 5 fallos de API seguidos antes de rendirse.
    - BE al 0.75% (o 50% de distancia a TP1)
    - TP1: cierra 34%, mantiene SL en BE
    - TP2: cierra 33%, mueve SL a precio de TP1 (asegura ganancia)
    - Runner (33%): trailing stop proporcional (50% de distancia a TP1)
    - tp_safety: red de seguridad lejana para el TP nativo de Bitunix
    """
    fee_buffer = FEE_BUFFER_PCT / 100
    be_price = entry_price * (1 + fee_buffer) if action == 'LONG' else entry_price * (1 - fee_buffer)

    tp1_distance_pct = abs(tp1_price - entry_price) / entry_price * 100
    tp2_distance_pct = abs(tp2_price - entry_price) / entry_price * 100
    tp3_distance_pct = abs(tp3_price - entry_price) / entry_price * 100
    be_activation = min(BE_ACTIVATION_PCT, tp1_distance_pct * 0.5)
    trailing_distance_pct = 1.5  # Trailing fijo del 1.5% despues de TP2
    close_side = 'SELL' if action == 'LONG' else 'BUY'

    print(f"👁️ Monitor iniciado: {symbol} [{vol_class.upper()}]")
    print(f"📊 TP1: {tp1_price:.6f} ({tp1_distance_pct:.2f}%) | TP2: {tp2_price:.6f} ({tp2_distance_pct:.2f}%) | TP3: {tp3_price:.6f}")
    print(f"   BE: {be_activation:.2f}% | Trailing: {trailing_distance_pct:.2f}%")
    print(f"   Cierres: TP1=34% | TP2=33% | Runner=33%")

    be_activated = tp1_activated = tp2_activated = runner_active = False
    highest_price = lowest_price = entry_price
    pos_id, initial_qty = get_position_id(symbol)
    if not pos_id:
        pos_id = position_id
    remaining_qty = initial_qty or 1
    current_sl = sl_initial
    consecutive_pos_errors = 0
    consecutive_price_errors = 0

    while consecutive_pos_errors < 15:
        try:
            pos_id, current_qty = get_position_id(symbol)
            if pos_id is None:
                consecutive_pos_errors += 1
                if consecutive_pos_errors >= 15:
                    print(f"✅ {symbol} cerrada o API caída 15x. Monitor finaliza.")
                    break
                time.sleep(10)
                continue
            consecutive_pos_errors = 0
            remaining_qty = current_qty
            current_price = get_current_price(symbol)
            if not current_price:
                consecutive_price_errors += 1
                if consecutive_price_errors >= 15:
                    print(f"⚠️ API de precios caída 515x. Monitor finaliza.")
                    break
                time.sleep(10)
                continue
            consecutive_price_errors = 0
            if action == 'LONG':
                pnl_pct = ((current_price - entry_price) / entry_price) * 100
                if current_price > highest_price:
                    highest_price = current_price
            else:
                pnl_pct = ((entry_price - current_price) / entry_price) * 100
                if current_price < lowest_price:
                    lowest_price = current_price
            # FASE 1: BE
            if not be_activated and pnl_pct >= be_activation:
                print(f"🛡️ BE ACTIVADO (PnL {pnl_pct:.2f}%). SL → {be_price:.6f}")
                if place_tp_sl_combined(symbol, pos_id, be_price, tp_safety):
                    be_activated = True
                    current_sl = be_price
            # FASE 2: TP1 ejecutado por Bitunix - mover SL a TP1
            if not tp1_activated and pnl_pct >= tp1_distance_pct:
                print(f"TP1 alcanzado (PnL {pnl_pct:.2f}%). SL -> TP1 {tp1_price:.6f}")
                if place_tp_sl_combined(symbol, pos_id, tp1_price, tp_safety):
                    tp1_activated = True
                    current_sl = tp1_price
            # FASE 3: TP2 ejecutado por Bitunix - mover SL a TP2 + activar trailing
            if tp1_activated and not tp2_activated and pnl_pct >= tp2_distance_pct:
                print(f"TP2 alcanzado (PnL {pnl_pct:.2f}%). SL -> TP2 {tp2_price:.6f}")
                if place_tp_sl_combined(symbol, pos_id, tp2_price, tp_safety):
                    tp2_activated = True
                    current_sl = tp2_price
                    runner_active = True
                    print(f"Runner activado. Trailing 1.5%")
                    print(f"🏃 Runner activado. Trailing {trailing_distance_pct:.2f}%")
                # FASE 4: Runner trailing
                if runner_active and remaining_qty > 0:
                    if action == 'LONG':
                        new_sl = highest_price * (1 - trailing_distance_pct / 100)
                        if new_sl > current_sl:
                            print(f"📈 Trailing: {current_sl:.6f} → {new_sl:.6f}")
                            place_tp_sl_combined(symbol, pos_id, new_sl, tp_safety)
                            current_sl = new_sl
                    else:
                        new_sl = lowest_price * (1 + trailing_distance_pct / 100)
                        if new_sl < current_sl:
                            print(f"📉 Trailing: {current_sl:.6f} → {new_sl:.6f}")
                            place_tp_sl_combined(symbol, pos_id, new_sl, tp_safety)
                            current_sl = new_sl
                time.sleep(10)
        except Exception as e:
            print(f"⚠️ Error monitor: {e}")
            time.sleep(10)
    print(f"🏁 Monitor finalizado {symbol}")
# ════════════════════════════════════════════════════════════════════════════
# WATCHDOG: Monitor genérico para posiciones huérfanas (al arrancar)
# ════════════════════════════════════════════════════════════════════════════
def monitor_orphan_position(symbol, entry_price, action, position_id, sl_initial):
    """
    Monitor genérico para posiciones que quedaron abiertas tras un reinicio.
    Solo activa BE + trailing (no escalonado, porque no conocemos TP1/TP2 originales).
    """
    fee_buffer = FEE_BUFFER_PCT / 100
    be_price = entry_price * (1 + fee_buffer) if action == 'LONG' else entry_price * (1 - fee_buffer)
    trailing_distance_pct = 1.5  # Valor por defecto para huérfanas
    close_side = 'SELL' if action == 'LONG' else 'BUY'
    tp_safety = entry_price * (1.15 if action == 'LONG' else 0.85)

    print(f"🐕 Watchdog: Monitor huérfano iniciado para {symbol}")
    print(f"   Entry: {entry_price} | SL inicial: {sl_initial} | BE: {be_price:.6f}")
    print(f"   Trailing: {trailing_distance_pct}% | TP Safety: {tp_safety:.6f}")

    be_activated = False
    trailing_activated = False
    highest_price = lowest_price = entry_price
    current_sl = sl_initial
    consecutive_errors = 0

    while consecutive_errors < 5:
        try:
            pos_id, current_qty = get_position_id(symbol)
            if pos_id is None:
                consecutive_errors += 1
                if consecutive_errors >= 5:
                    print(f"✅ {symbol} cerrada. Watchdog finaliza.")
                    break
                time.sleep(10)
                continue
            consecutive_errors = 0

            current_price = get_current_price(symbol)
            if not current_price:
                time.sleep(10)
                continue

            if action == 'LONG':
                pnl_pct = ((current_price - entry_price) / entry_price) * 100
                if current_price > highest_price:
                    highest_price = current_price
            else:
                pnl_pct = ((entry_price - current_price) / entry_price) * 100
                if current_price < lowest_price:
                    lowest_price = current_price

            # BE
            if not be_activated and pnl_pct >= BE_ACTIVATION_PCT:
                print(f"🛡️ BE ACTIVADO (PnL {pnl_pct:.2f}%). SL → {be_price:.6f}")
                if place_tp_sl_combined(symbol, pos_id, be_price, tp_safety):
                    be_activated = True
                    current_sl = be_price
                    trailing_activated = True

            # Trailing
            if trailing_activated:
                if action == 'LONG':
                    new_sl = highest_price * (1 - trailing_distance_pct / 100)
                    if new_sl > current_sl:
                        print(f"📈 Trailing: {current_sl:.6f} → {new_sl:.6f}")
                        place_tp_sl_combined(symbol, pos_id, new_sl, tp_safety)
                        current_sl = new_sl
                else:
                    new_sl = lowest_price * (1 + trailing_distance_pct / 100)
                    if new_sl < current_sl:
                        print(f"📉 Trailing: {current_sl:.6f} → {new_sl:.6f}")
                        place_tp_sl_combined(symbol, pos_id, new_sl, tp_safety)
                        current_sl = new_sl

            time.sleep(10)
        except Exception as e:
            print(f"⚠️ Error watchdog: {e}")
            consecutive_errors += 1
            time.sleep(10)

    print(f"🏁 Watchdog finalizado {symbol}")

def startup_watchdog():
    """Al arrancar, escanea posiciones abiertas y lanza monitores genéricos."""
    print("\n" + "="*60)
    print("🐕 WATCHDOG: Escaneando posiciones abiertas...")
    print("="*60)

    if not BITUNIX_API_KEY:
        print("⚠️ Sin API Key. Watchdog omitido.")
        return

    result = bitunix_request('GET', '/api/v1/futures/position/get_pending_positions', auth=True)
    if not result or result.get('code') != 0:
        print("⚠️ No se pudieron obtener posiciones. Watchdog omitido.")
        return

    positions = result.get('data', [])
    if not isinstance(positions, list) or len(positions) == 0:
        print("✅ No hay posiciones abiertas. Watchdog omitido.")
        return

    print(f"📊 {len(positions)} posición(es) abierta(s) detectada(s)")

    for pos in positions:
        symbol = pos.get('symbol', '')
        position_id = pos.get('positionId')
        position_qty = float(
            pos.get('positionQty') or pos.get('qty') or pos.get('size') or
            pos.get('holdQty') or pos.get('positionSize') or 0
        )
        if position_qty <= 0:
            continue

        # Determinar dirección y precio de entrada
        # Bitunix no siempre devuelve entry_price directamente, usamos avgPrice si existe
        entry_price = float(pos.get('avgPrice') or pos.get('entryPrice') or 0)
        if entry_price <= 0:
            print(f"⚠️ {symbol}: no se pudo determinar entry_price. Omitido.")
            continue

        # Determinar lado: si positionQty > 0 es LONG, si < 0 es SHORT
        # Bitunix usa valores positivos para ambos, necesitamos otra pista
        # Usamos el campo 'side' o 'positionSide' si existe
        side = pos.get('side') or pos.get('positionSide') or 'LONG'
        action = 'LONG' if 'long' in str(side).lower() or position_qty > 0 else 'SHORT'

        # Obtener SL actual de las órdenes TP/SL pendientes
        sl_initial = entry_price * 0.95 if action == 'LONG' else entry_price * 1.05  # Fallback
        orders = get_pending_tpsl_orders(symbol, position_id)
        for o in orders:
            if o.get('slPrice'):
                try:
                    sl_initial = float(o.get('slPrice'))
                    break
                except:
                    pass

        print(f"   📍 {symbol} {action} | Entry: {entry_price} | SL: {sl_initial} | Qty: {position_qty}")

        # Lanzar monitor genérico
        threading.Thread(
            target=monitor_orphan_position,
            args=(symbol, entry_price, action, position_id, sl_initial),
            daemon=True
        ).start()
        print(f"   ✅ Monitor huérfano lanzado para {symbol}")

    print("="*60 + "\n")

# ════════════════════════════════════════════════════════════════════════════
# RIESGO
# ════════════════════════════════════════════════════════════════════════════
def safe_float(value):
    try:
        f = float(value)
        if f != f or f <= 0:
            return None
        return f
    except (ValueError, TypeError):
        return None

def calculate_quantity(balance, entry_price, percent, leverage):
    usdt_to_use = balance * (percent / 100)
    return round((usdt_to_use * leverage) / entry_price, 3)

# ════════════════════════════════════════════════════════════════════════════
# TRADING
# ════════════════════════════════════════════════════════════════════════════
def convert_symbol(symbol):
    if '.P' in symbol:
        symbol = symbol.replace('.P', '')
    symbol_map = {'ZAMAUSDT': 'ZAMALUSDT'}
    return symbol_map.get(symbol, symbol)


def place_partial_orders(symbol, action, position_qty, tp1_price, tp2_price, tp3_price):
    """Coloca 3 ordenes LIMIT reduceOnly para TP1 (34%), TP2 (33%), TP3 (33%)."""
    close_side = 'SELL' if action == 'LONG' else 'BUY'
    qty_precision = get_qty_precision(symbol)
    
    qty_tp1 = round(position_qty * 0.34, qty_precision)
    qty_tp2 = round(position_qty * 0.33, qty_precision)
    qty_tp3 = round(position_qty * 0.33, qty_precision)
    
    print(f"Colocando ordenes parciales nativas:")
    print(f"   TP1: {qty_tp1} {symbol} @ {tp1_price} (34%)")
    print(f"   TP2: {qty_tp2} {symbol} @ {tp2_price} (33%)")
    print(f"   TP3: {qty_tp3} {symbol} @ {tp3_price} (33%)")
    
    result1 = place_order(symbol, close_side, qty_tp1, price=tp1_price, reduce_only=True)
    if not result1:
        print(f"Fallo TP1")
        return False
    
    result2 = place_order(symbol, close_side, qty_tp2, price=tp2_price, reduce_only=True)
    if not result2:
        print(f"Fallo TP2")
        return False
    
    result3 = place_order(symbol, close_side, qty_tp3, price=tp3_price, reduce_only=True)
    if not result3:
        print(f"Fallo TP3")
        return False
    
    print(f"3 ordenes parciales colocadas correctamente")
    return True

def execute_order(action, raw_symbol, entry_price, sl_raw=None, tp_raw=None, tp2_raw=None, tp3_raw=None):
    try:
        print(f"\n{'='*60}")
        print(f"🚀 Ejecución: {action} {raw_symbol} @ {entry_price} | Entrada: {ENTRY_ORDER_TYPE}")
        print(f"{'='*60}\n")

        symbol = convert_symbol(raw_symbol)
        entry_price = float(entry_price)
        
        # ═══ FILTRO: PARES PAUSADOS ═══
        if symbol in PAUSED_SYMBOLS:
            print(f"🚫 {symbol} está PAUSADO. Señal ignorada.")
            return
        
        # ═══ FILTRO: DIRECCIÓN ═══
        if TRADE_DIRECTION != 'BOTH':
            if (TRADE_DIRECTION == 'LONG' and action == 'SHORT') or \
               (TRADE_DIRECTION == 'SHORT' and action == 'LONG'):
                print(f"🚫 Señal {action} rechazada: TRADE_DIRECTION={TRADE_DIRECTION}")
                return
        
        # ═══ SL DEL WEBHOOK (borde de mecha) ═══
        sl_final = safe_float(sl_raw)
        if sl_final is None:
            print("❌ SL inválido del webhook. Orden abortada."); return
        
        if action == 'LONG' and sl_final >= entry_price:
            print(f"❌ SL {sl_final} >= entry {entry_price} para LONG. Abortada.")
            return
        if action == 'SHORT' and sl_final <= entry_price:
            print(f"❌ SL {sl_final} <= entry {entry_price} para SHORT. Abortada.")
            return
        
        print(f"📊 SL (borde de mecha): {sl_final}")
        
        # ═══ TP1 DEL WEBHOOK (dinámico) ═══
        tp1_price = safe_float(tp_raw)
        if tp1_price is None:
            print("❌ TP inválido del webhook. Orden abortada."); return
        
        # Validar dirección del TP
        if action == 'LONG' and tp1_price <= entry_price:
            print(f"❌ TP {tp1_price} <= entry {entry_price} para LONG. Abortada.")
            return
        if action == 'SHORT' and tp1_price >= entry_price:
            print(f"❌ TP {tp1_price} >= entry {entry_price} para SHORT. Abortada.")
            return
        # === TP2 y TP3 DEL WEBHOOK (niveles de liquidez) ===
        tp1_distance = tp1_price - entry_price
        tp2_price = safe_float(tp2_raw) if tp2_raw else (entry_price + 2 * (tp1_price - entry_price))
        tp3_price = safe_float(tp3_raw) if tp3_raw else (entry_price + 3 * (tp1_price - entry_price))
        # Validar que TP2 y TP3 tengan sentido
        if action == 'LONG':
            if tp2_price <= tp1_price:
                tp2_price = entry_price + 2 * (tp1_price - entry_price)
            if tp3_price <= tp2_price:
                tp3_price = entry_price + 3 * (tp1_price - entry_price)
        else:
            if tp2_price >= tp1_price:
                tp2_price = entry_price + 2 * (tp1_price - entry_price)
            if tp3_price >= tp2_price:
                tp3_price = entry_price + 3 * (tp1_price - entry_price)
    # === TP SAFETY: Red de seguridad (1% más allá de TP3) ===
        tp_safety = tp3_price * (1.01 if action == 'LONG' else 0.99)
        tp1_distance_pct = abs(tp1_distance) / entry_price * 100
        tp2_distance_pct = abs(tp2_price - entry_price) / entry_price * 100
        print(f"📈 TP1: {tp1_price:.6f} ({tp1_distance_pct:.2f}%) | TP2: {tp2_price:.6f} ({tp2_distance_pct:.2f}%)")
        print(f"🛡️ TP Safety: {tp_safety:.6f} (1% más allá de TP2)")
        
        # ═══ CLASIFICACIÓN DE VOLATILIDAD (informativa) ═══
        vol_class = get_volatility_class(symbol)
        print(f"📊 Capitalización: {vol_class.upper()}")

        existing_pos_id, existing_qty = get_position_id(symbol)
        if existing_pos_id is not None and existing_qty > 0:
            print(f"⚠️ Ya existe posición para {symbol} ({existing_qty})"); return

        balance = get_balance()
        if balance <= 0:
            print("❌ Balance 0"); return

        set_leverage(symbol, LEVERAGE)
        quantity = calculate_quantity(balance, entry_price, POSITION_SIZE_PERCENT, LEVERAGE)
        print(f"💰 Cantidad: {quantity}")

        # ═══ FILTRO DE SIZING ═══
        notional = quantity * entry_price
        risk_usd = notional * (abs(entry_price - sl_final) / entry_price)
        risk_pct = (risk_usd / balance) * 100

        print(f"📊 Riesgo real: {risk_usd:.2f} USDT ({risk_pct:.2f}% del balance)")

        if risk_pct > MAX_RISK_PCT:
            print(f"⚠️ Sizing excede {MAX_RISK_PCT}%: riesgo real={risk_pct:.2f}%. Señal rechazada.")
            return

        side = 'BUY' if action == 'LONG' else 'SELL'

        # ═══ COLOCAR ENTRADA ═══
        order_result, used_symbol = place_order(symbol, side, quantity)
        if not order_result:
            print("❌ Orden NO ejecutada"); return

        actual_symbol = used_symbol or symbol

        # ═══ ESPERAR REGISTRO DE POSICIÓN ═══
        print("⏳ Esperando 3s para registrar posición...")
        time.sleep(3)
        position_id, position_qty = get_position_id(actual_symbol)
        if not position_id:
            print("⚠️ Sin positionId. Reintentando en 5s...")
            time.sleep(5)
            position_id, position_qty = get_position_id(actual_symbol)
            if not position_id:
                print("❌ No se pudo obtener positionId. Trade sin SL/TP."); return

        print(f"✅ Position ID: {position_id} | Qty: {position_qty}")

        # ═══ COLOCAR SL INICIAL + TP SAFETY (red lejana) ═══
        place_tp_sl_combined(actual_symbol, position_id, sl_final, tp_safety)
    
    # === COLOCAR 3 ORDENES PARCIALES NATIVAS ===
        place_partial_orders(actual_symbol, action, position_qty, tp1_price, tp2_price, tp3_price)

        # ═══ VERIFICACIÓN ═══
        sl_ok, tp_ok = verify_sltp_placed(actual_symbol, position_id, sl_final, tp_safety)

        # ═══ INICIAR MONITOR ROBUSTO CON TP ESCALONADO ═══
        threading.Thread(
            target=monitor_trade,
            args=(actual_symbol, entry_price, action, position_id, sl_final, tp1_price, tp2_price, vol_class, tp_safety),
            daemon=True
        ).start()

        print(f"{'='*60}\n")
        if sl_ok and tp_ok:
            print(f"✅✅ TRADE INICIADO: {action} {symbol} | Entry: {entry_price} | SL: {sl_final} | TP1: {tp1_price} | TP2: {tp2_price}")
        else:
            print(f"⚠️ TRADE INICIADO PERO SL/TP NO VERIFICADOS: {action} {symbol}")
        print("Cerrando posicion de emergencia (sin SL verificado)...")
        try:
            close_side = 'SELL' if action == 'LONG' else 'BUY'
            place_order(actual_symbol, close_side, position_qty, reduce_only=True)
        except Exception as e:
            print(f"Fallo cierre de emergencia: {e}")
        return

    except Exception as e:
        print(f"❌ Error execute_order: {e}")
        import traceback
        traceback.print_exc()

def process_order(action, symbol, price, sl_raw, tp_raw, tp2_raw=None, tp3_raw=None):
    """Punto de entrada del webhook. Valida y encola la orden."""
    print(f"⚠️ Process: {action} {symbol} {price} SL={sl_raw} TP1={tp_raw} TP2={tp2_raw} TP3={tp3_raw}")

    if not BITUNIX_API_KEY:
        print("❌ Faltan API Keys")
        return

        # Limpiar sufijo .P/.D de TradingView
    if symbol.endswith('.P') or symbol.endswith('.D'):
        symbol = symbol[:-2]  # Solo quitar el sufijo
    # Si no termina en USDT, agregarlo
    if not symbol.endswith('USDT'):
        symbol = symbol + 'USDT''

    try:
        price_f = float(price)
    except (ValueError, TypeError):
        print(f"❌ Precio inválido: {price}")
        return

    threading.Thread(
        target=_execute_with_lock,
        args=(action, symbol, price_f, sl_raw, tp_raw, tp2_raw, tp3_raw),
        daemon=True
    ).start()


def _execute_with_lock(action, symbol, price, sl_raw, tp_raw, tp2_raw=None, tp3_raw=None):
    """Wrapper que serializa la ejecución con SIGNAL_LOCK."""
    with SIGNAL_LOCK:
        execute_order(action, symbol, price, sl_raw, tp_raw, tp2_raw, tp3_raw)

# ════════════════════════════════════════════════════════════════════════════
# WEBHOOKS
# ════════════════════════════════════════════════════════════════════════════
@app.route('/', methods=['GET'])
def index():
    return 'SFP Bot v4.2.1 running!'

@app.route('/health', methods=['GET'])
def health():
    return jsonify({'status': 'ok'}), 200

@app.route('/debug/tpsl', methods=['GET'])
def debug_tpsl():
    sym = request.args.get('symbol', '')
    result = bitunix_request('GET', '/api/v1/futures/tpsl/get_pending_orders',
                             params={'symbol': sym}, auth=True)
    return jsonify(result), 200

@app.route('/webhook', methods=['POST'])
def webhook():
    try:
        message = request.get_data(as_text=True).strip()
        print(f"[{time.strftime('%H:%M:%S')}] Webhook: recibido {message}")
        parts = message.split('|')

        if len(parts) >= 3 and parts[0].upper() == 'SFP':
            sfp_type = parts[1].upper()
            action = parts[2].upper()

            if len(parts) >= 9:
                symbol = parts[3].strip()
                price = parts[4].strip()
                sl_raw = parts[5].strip()
                tp_raw = parts[6].strip()
                tp2_raw = parts[7].strip()
                tp3_raw = parts[8].strip()
                print(f"SFP {sfp_type} {action} {symbol} @{price} SL={sl_raw} TP1={tp_raw} TP2={tp2_raw} TP3={tp3_raw}")
            elif len(parts) >= 7:
                symbol = parts[3].strip()
                price = parts[4].strip()
                sl_raw = parts[5].strip()
                tp_raw = parts[6].strip()
                tp2_raw = None
                tp3_raw = None
                print(f"SFP {sfp_type} {action} {symbol} @{price} SL={sl_raw} TP1={tp_raw} (sin TP2/TP3)")
            elif len(parts) >= 5:
                symbol = parts[3].strip()
                price = parts[4].strip()
                sl_raw = parts[5].strip() if len(parts) >= 6 else None
                tp_raw = None
                tp2_raw = None
                tp3_raw = None
                print(f"SFP {sfp_type} formato antiguo {action} {symbol} @{price}")
            else:
                print(f"Formato SFP incompleto: {message}")
                return jsonify({'status': 'error', 'message': 'Formato incompleto'}), 400

            if SFP_ALERT_MODE == 'BOTH' or SFP_ALERT_MODE == sfp_type:
                threading.Thread(target=process_order, args=(action, symbol, price, sl_raw, tp_raw, tp2_raw, tp3_raw)).start()
                return jsonify({'status': 'success', 'type': sfp_type}), 200
            print(f"SFP {sfp_type} ignorado")
            return jsonify({'status': 'ignored', 'type': sfp_type}), 200

        elif len(parts) >= 3 and parts[0].upper() in ['LONG', 'SHORT']:
            action = parts[0].upper()
            symbol = parts[1].strip()
            price = parts[2].strip()
            print(f"AcciM-3n legacy: {action}")
            threading.Thread(target=process_order, args=(action, symbol, price, None, None)).start()
            return jsonify({'status': 'success'}), 200

        return jsonify({'status': 'error', 'message': 'Formato no reconocido'}), 400

    except Exception as e:
        print(f"Error webhook: {e}")
        return jsonify({'status': 'error', 'message': str(e)}), 500
    except Exception as e:
        print(f"❌ Error webhook: {e}")
        return jsonify({'status': 'error', 'message': str(e)}), 500

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 10000))
    print(f"🚀 SFP Bot v4.2.1 iniciando en puerto {port}")
    print(f"📊 Dirección: {TRADE_DIRECTION} | BE: {BE_ACTIVATION_PCT}% | Riesgo máx: {MAX_RISK_PCT}%")
    print(f"🚫 Pares pausados: {PAUSED_SYMBOLS}")
    
    # ═══ WATCHDOG: Escanear posiciones huérfanas al arrancar ═══
    startup_watchdog()
    
    app.run(host='0.0.0.0', port=port, debug=False, threaded=True)
