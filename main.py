from flask import Flask, request, jsonify
import threading
import os
import time
import hashlib
import requests
import secrets
import json
import logging
import sys

# ════════════════════════════════════════════════════════════════════════════
# LOGS (compatible con Render: stdout; en VPS añade archivo si existe el dir)
# ════════════════════════════════════════════════════════════════════════════
handlers = [logging.StreamHandler(sys.stdout)]
if os.path.isdir('/var/log/sfp-bot'):
    try:
        handlers.append(logging.FileHandler('/var/log/sfp-bot/bot.log'))
    except Exception:
        pass
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=handlers
)
logger = logging.getLogger(__name__)

app = Flask(__name__)

# ════════════════════════════════════════════════════════════════════════════
# CONFIGURACIÓN PRINCIPAL
# ════════════════════════════════════════════════════════════════════════════
BITUNIX_API_KEY = os.environ.get('BITUNIX_API_KEY', '')
BITUNIX_SECRET_KEY = os.environ.get('BITUNIX_SECRET_KEY', '')
BITUNIX_BASE_URL = 'https://fapi.bitunix.com'

POSITION_SIZE_PERCENT = float(os.environ.get('POSITION_SIZE_PERCENT', '1.0'))
LEVERAGE = int(os.environ.get('LEVERAGE', '20'))

USE_LIMIT_ORDERS = os.environ.get('USE_LIMIT_ORDERS', 'true').lower() == 'true'
LIMIT_TIMEOUT_MINUTES = int(os.environ.get('LIMIT_TIMEOUT_MINUTES', '15'))
SFP_ALERT_MODE = os.environ.get('SFP_ALERT_MODE', 'CONFIRMATION')

# ════════════════════════════════════════════════════════════════════════════
# LISTA DE BIG CAPS (SL/TP 1% / 1.1%) — EDITABLE
# El resto usa SL/TP 2% / 2.2% (solo como FALLBACK si el webhook no trae SL/TP)
# ════════════════════════════════════════════════════════════════════════════
BIG_CAP_LIST = [
    'BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'ADA', 'DOGE', 'AVAX',
    'DOT', 'LINK', 'MATIC', 'LTC', 'BCH', 'UNI', 'ATOM', 'NEAR',
    'APT', 'ARB', 'OP', 'FIL', 'TRX', 'TON', 'SUI', 'PEPE', 'SHIB',
    'TAO', 'ENS', 'WLD', 'THETA', 'RAY', 'LDO', 'TIA'
]

# Fallback porcentual (solo si el webhook NO envía SL/TP válidos)
RISK_CONFIG = {
    'big_cap': {'sl_pct': 0.010, 'tp_pct': 0.011},   # 1% / 1.1%
    'default': {'sl_pct': 0.020, 'tp_pct': 0.022},   # 2% / 2.2%
}

# Filtro de mecha en Python (red de seguridad; el Pine ya lo aplica)
MAX_WICK_PCT = float(os.environ.get('MAX_WICK_PCT', '1.0'))

# ════════════════════════════════════════════════════════════════════════════
# GESTIÓN DE TRADES (umbrales derivados del recorrido SL→TP del webhook)
# ════════════════════════════════════════════════════════════════════════════
TRADE_MANAGEMENT = {
    'be_fraction': 0.6,          # BE cuando avanza 60% del riesgo
    'tp1_fraction': 0.5,         # TP1 parcial al 50% del reward
    'tp1_close_pct': 50.0,       # cierra 50% de la posición en TP1
    'fee_buffer_pct': 0.15,      # margen de fees para BE
    'trailing_distance_pct': 0.6, # trailing tras TP1
    'check_interval': 10,
}

# ════════════════════════════════════════════════════════════════════════════
# AUTENTICACIÓN BITUNIX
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
            logger.error(f"bitunix_request error: {e}")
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

def get_klines(symbol, interval='15m', limit=20):
    result = bitunix_request('GET', '/api/v1/futures/market/kline', params={
        'symbol': symbol, 'interval': interval, 'limit': limit})
    if result and result.get('code') == 0:
        return result.get('data', [])
    return []

def set_leverage(symbol, leverage):
    result = bitunix_request('POST', '/api/v1/futures/account/change_leverage', data={
        'symbol': symbol, 'leverage': leverage, 'marginCoin': 'USDT'}, auth=True)
    return result and result.get('code') == 0

def get_price_precision(price):
    if price >= 1000: return 2
    elif price >= 100: return 2
    elif price >= 10: return 2
    elif price >= 1: return 3
    elif price >= 0.1: return 4
    elif price >= 0.01: return 5
    elif price >= 0.001: return 6
    else: return 7

def place_order(symbol, side, qty, price=None, time_in_force='GTC'):
    order_type = 'MARKET' if price is None else 'LIMIT'
    logger.info(f"📤 Orden {order_type} {side} {qty} {symbol}" +
                (f" @ {price}" if price else " (mercado)"))
    symbol_variations = [symbol, symbol.replace('USDT', '-USDT'), symbol.replace('USDT', '_USDT')]
    qty_variations = [str(qty), f"{qty:.2f}", f"{qty:.3f}", f"{qty:.4f}",
                      str(round(qty, 2)), str(int(qty)), str(int(qty) + 1),
                      str(int(qty) + 2), str(int(qty) + 3), str(int(qty) + 5), str(int(qty) + 10)]
    if price is not None:
        price = round(price, get_price_precision(price))
    for sym in symbol_variations:
        for qty_str in qty_variations:
            if float(qty_str) <= 0:
                continue
            data = {'symbol': sym, 'qty': qty_str, 'side': side,
                    'tradeSide': 'OPEN', 'orderType': order_type}
            if order_type == 'LIMIT':
                data['price'] = str(price)
                data['timeInForce'] = time_in_force
            result = bitunix_request('POST', '/api/v1/futures/trade/place_order',
                                     data=data, auth=True, max_retries=1)
            if result and result.get('code') == 0:
                logger.info(f"✅ Orden {order_type} colocada: {sym} qty={qty_str}" +
                            (f" @ {price}" if price else ""))
                return result.get('data'), sym
            else:
                error_msg = result.get('msg', 'Unknown') if result else 'Sin respuesta'
                logger.info(f"   ❌ {error_msg}")
                if 'not allowed to trade' in error_msg:
                    break
    logger.info("❌ Ninguna combinación funcionó")
    return None, None

def get_order_status(symbol, order_id):
    result = bitunix_request('GET', '/api/v1/futures/trade/order',
                             params={'symbol': symbol, 'orderId': str(order_id)}, auth=True)
    if result and result.get('code') == 0:
        data = result.get('data', {})
        return data.get('status', ''), float(data.get('filledQty', 0) or 0)
    return None, 0

def cancel_order(symbol, order_id):
    logger.info(f"🗑️ Cancelando orden {order_id} en {symbol}")
    result = bitunix_request('POST', '/api/v1/futures/trade/cancel_order',
                             data={'symbol': symbol, 'orderId': str(order_id)}, auth=True)
    if result and result.get('code') == 0:
        logger.info(f"✅ Orden {order_id} cancelada")
        return True
    logger.warning(f"⚠️ Error cancelando: {result}")
    return False

def close_partial_position(symbol, side, qty):
    logger.info(f"📤 Cierre parcial: {qty} {symbol} ({side})")
    current_pos_id, current_qty = get_position_id(symbol)
    if current_pos_id is None or current_qty <= 0:
        logger.info("⚠️ No hay posición activa para cerrar")
        return None
    if current_qty < qty:
        qty = current_qty
    qty_variations = [str(qty), f"{qty:.2f}", f"{qty:.3f}",
                      str(int(qty)) if qty >= 1 else str(qty)]
    for qty_str in qty_variations:
        if float(qty_str) <= 0:
            continue
        data = {'symbol': symbol, 'qty': qty_str, 'side': side, 'tradeSide': 'CLOSE',
                'orderType': 'MARKET', 'positionId': str(current_pos_id), 'reduceOnly': True}
        result = bitunix_request('POST', '/api/v1/futures/trade/place_order',
                                 data=data, auth=True, max_retries=1)
        if result and result.get('code') == 0:
            logger.info(f"✅ Cierre parcial ejecutado: {qty_str}")
            return result.get('data')
        error_msg = result.get('msg', 'Unknown') if result else 'Sin respuesta'
        logger.info(f"   ❌ {error_msg}")
        if 'not allowed to trade' in error_msg:
            break
    logger.info("❌ Ninguna combinación de cierre funcionó")
    return None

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
            position_qty = float(pos.get('positionQty') or pos.get('qty') or
                                 pos.get('size') or pos.get('holdQty') or
                                 pos.get('positionSize') or 0)
            if position_qty > 0:
                logger.info(f"✅ Position ID: {position_id} (qty: {position_qty})")
                return position_id, position_qty
    logger.info(f"⚠️ Sin posición activa para {symbol}")
    return None, 0

def get_pending_tpsl_orders(symbol, position_id):
    result = bitunix_request('GET', '/api/v1/futures/tpsl/get_pending_orders',
                             params={'symbol': symbol}, auth=True)
    if result and result.get('code') == 0:
        data = result.get('data', [])
        if isinstance(data, list):
            for order in data:
                if str(order.get('positionId')) == str(position_id):
                    return order
    return None

def cancel_tpsl_order(symbol, order_id):
    result = bitunix_request('POST', '/api/v1/futures/tpsl/cancel_order',
                             data={'symbol': symbol, 'orderId': str(order_id)}, auth=True)
    return result and result.get('code') == 0

def place_stop_loss(symbol, position_id, sl_price):
    logger.info(f"🛡️ SL en {sl_price} para {symbol}")
    sl_price_rounded = round(sl_price, get_price_precision(sl_price))
    existing = get_pending_tpsl_orders(symbol, position_id)
    if existing:
        order_id = existing.get('orderId')
        if order_id:
            cancel_tpsl_order(symbol, order_id)
            time.sleep(1)
    data = {'symbol': symbol, 'positionId': str(position_id), 'slPrice': str(sl_price_rounded)}
    result = bitunix_request('POST', '/api/v1/futures/tpsl/position/place_order',
                             data=data, auth=True)
    if result and result.get('code') == 0:
        logger.info(f"✅ SL colocado: {sl_price_rounded}")
        return result.get('data')
    logger.warning(f"⚠️ Error colocando SL: {result}")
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

# ════════════════════════════════════════════════════════════════════════════
# RIESGO: BIG CAP + FALLBACK + VALIDACIÓN NaN
# ════════════════════════════════════════════════════════════════════════════
def is_big_cap(symbol):
    base = symbol.replace('USDT', '').replace('-USDT', '').replace('_USDT', '').replace('.P', '')
    return base in BIG_CAP_LIST

def safe_float(value):
    try:
        f = float(value)
        if f != f or f <= 0:  # NaN o <=0
            return None
        return f
    except (ValueError, TypeError):
        return None

def fallback_sl_tp(action, entry_price, symbol):
    cfg = RISK_CONFIG['big_cap'] if is_big_cap(symbol) else RISK_CONFIG['default']
    if action == 'LONG':
        sl = entry_price * (1 - cfg['sl_pct'])
        tp = entry_price * (1 + cfg['tp_pct'])
    else:
        sl = entry_price * (1 + cfg['sl_pct'])
        tp = entry_price * (1 - cfg['tp_pct'])
    logger.info(f"📐 Fallback {'big_cap' if is_big_cap(symbol) else 'default'}: "
                f"SL={round(sl,6)} TP={round(tp,6)}")
    return sl, tp

def resolve_sl_tp(action, entry_price, symbol, sl_raw, tp_raw):
    """
    Prioriza SL/TP del webhook (borde de mecha + ratio híbrido).
    Valida dirección y NaN. Si inválidos → fallback big_cap/default.
    """
    sl = safe_float(sl_raw)
    tp = safe_float(tp_raw)
    # Validar dirección
    if sl is not None:
        if action == 'LONG' and sl >= entry_price:
            logger.warning(f"⚠️ SL LONG >= entry, descartado"); sl = None
        if action == 'SHORT' and sl <= entry_price:
            logger.warning(f"⚠️ SL SHORT <= entry, descartado"); sl = None
    if tp is not None:
        if action == 'LONG' and tp <= entry_price:
            logger.warning(f"⚠️ TP LONG <= entry, descartado"); tp = None
        if action == 'SHORT' and tp >= entry_price:
            logger.warning(f"⚠️ TP SHORT >= entry, descartado"); tp = None
    # Fallback si falta alguno
    if sl is None or tp is None:
        f_sl, f_tp = fallback_sl_tp(action, entry_price, symbol)
        sl = sl if sl is not None else f_sl
        tp = tp if tp is not None else f_tp
    # Validación final anti-NaN
    if sl is None or tp is None:
        return None, None
    return round(sl, 8), round(tp, 8)

def check_wick_filter(action, entry_price, high_price, low_price):
    if not high_price or not low_price:
        return True  # sin datos de mecha, no bloquear
    if action == 'SHORT':
        wick = ((high_price - entry_price) / entry_price) * 100
    else:
        wick = ((entry_price - low_price) / entry_price) * 100
    if wick > MAX_WICK_PCT:
        logger.warning(f"🚫 Mecha {wick:.2f}% > {MAX_WICK_PCT}%, señal rechazada")
        return False
    return True

def calculate_quantity(balance, entry_price, percent, leverage):
    usdt_to_use = balance * (percent / 100)
    buying_power = usdt_to_use * leverage
    return round(buying_power / entry_price, 6)

# ════════════════════════════════════════════════════════════════════════════
# MONITOREO (BE + TP1 parcial + trailing), umbrales derivados del recorrido
# ════════════════════════════════════════════════════════════════════════════
def monitor_position(symbol, entry_price, action, initial_sl, position_id,
                     initial_qty, target_tp):
    logger.info(f"\n👁️ Monitoreo: {symbol} {action}")
    logger.info(f"   Entry={entry_price} SL={initial_sl} TP={target_tp} Qty={initial_qty}")

    if initial_qty <= 0:
        time.sleep(5)
        _, initial_qty = get_position_id(symbol)
        if initial_qty <= 0:
            logger.info("❌ Qty inicial 0, deteniendo monitoreo")
            return

    # Umbrales derivados del recorrido (en % respecto al entry)
    risk_pct = abs(entry_price - initial_sl) / entry_price * 100
    reward_pct = abs(target_tp - entry_price) / entry_price * 100
    be_trigger = risk_pct * TRADE_MANAGEMENT['be_fraction']
    tp1_trigger = reward_pct * TRADE_MANAGEMENT['tp1_fraction']
    tp2_trigger = reward_pct
    fee_buffer = TRADE_MANAGEMENT['fee_buffer_pct'] / 100
    be_price = entry_price * (1 + fee_buffer) if action == 'LONG' else entry_price * (1 - fee_buffer)

    logger.info(f"   📍 BE@{be_trigger:.2f}% | TP1@{tp1_trigger:.2f}% | TP2@{tp2_trigger:.2f}%")

    be_activated = tp1_activated = tp2_activated = trailing_activated = False
    highest = lowest = entry_price
    check_count = 0
    consecutive_errors = 0
    max_consecutive_errors = 3
    zero_qty_count = 0
    close_side = 'SELL' if action == 'LONG' else 'BUY'

    while True:
        try:
            current_position_id, current_qty = get_position_id(symbol)
            if current_position_id is None:
                logger.info(f"✅ {symbol} cerrada (no encontrada). Fin monitoreo.")
                break
            if current_qty <= 0:
                zero_qty_count += 1
                if zero_qty_count >= 3:
                    break
                time.sleep(TRADE_MANAGEMENT['check_interval']); continue
            zero_qty_count = 0

            current_price = get_current_price(symbol)
            if not current_price:
                consecutive_errors += 1
                if consecutive_errors >= max_consecutive_errors:
                    break
                time.sleep(TRADE_MANAGEMENT['check_interval']); continue
            consecutive_errors = 0

            if action == 'LONG':
                pnl_pct = ((current_price - entry_price) / entry_price) * 100
                if current_price > highest: highest = current_price
            else:
                pnl_pct = ((entry_price - current_price) / entry_price) * 100
                if current_price < lowest: lowest = current_price

            check_count += 1
            if check_count % 3 == 0:
                logger.info(f"📊 [{check_count}] {current_price} PnL:{pnl_pct:.2f}% Qty:{current_qty}")

            # BE
            if pnl_pct >= be_trigger and not be_activated:
                logger.info(f"\n🛡️ BE ACTIVADO PnL:{pnl_pct:.2f}%")
                if place_stop_loss(symbol, current_position_id, be_price):
                    logger.info(f"   ✅ BE en {be_price}")
                be_activated = True

            # TP1 parcial (50% del recorrido)
            if pnl_pct >= tp1_trigger and be_activated and not tp1_activated:
                logger.info(f"\n🎯 TP1 ACTIVADO PnL:{pnl_pct:.2f}%")
                qty_to_close = initial_qty * (TRADE_MANAGEMENT['tp1_close_pct'] / 100)
                qty_to_close = round(qty_to_close, get_price_precision(current_price))
                if close_partial_position(symbol, close_side, qty_to_close):
                    logger.info(f"   ✅ TP1 ejecutado: {qty_to_close} {symbol}")
                tp1_activated = True

            # TP2 final (objetivo del webhook)
            if pnl_pct >= tp2_trigger and tp1_activated and not tp2_activated:
                logger.info(f"\n🎯 TP2 FINAL ACTIVADO PnL:{pnl_pct:.2f}%")
                _, cur_qty = get_position_id(symbol)
                if cur_qty > 0:
                    qty_to_close = round(cur_qty, get_price_precision(current_price))
                    close_partial_position(symbol, close_side, qty_to_close)
                tp2_activated = True
                trailing_activated = True

            # Trailing tras TP1
            if trailing_activated and not tp2_activated:
                dist = TRADE_MANAGEMENT['trailing_distance_pct'] / 100
                if action == 'LONG':
                    new_sl = highest * (1 - dist)
                    if new_sl > be_price:
                        place_stop_loss(symbol, current_position_id, new_sl)
                else:
                    new_sl = lowest * (1 + dist)
                    if new_sl < be_price:
                        place_stop_loss(symbol, current_position_id, new_sl)

            time.sleep(TRADE_MANAGEMENT['check_interval'])

        except Exception as e:
            logger.warning(f"⚠️ Error monitoreo: {e}")
            consecutive_errors += 1
            if consecutive_errors >= max_consecutive_errors:
                break
            time.sleep(TRADE_MANAGEMENT['check_interval'])

    logger.info(f"🏁 Monitoreo finalizado {symbol}")

# ════════════════════════════════════════════════════════════════════════════
# TRADING
# ════════════════════════════════════════════════════════════════════════════
def convert_symbol(symbol):
    if '.P' in symbol:
        symbol = symbol.replace('.P', '')
    symbol_map = {'ZAMAUSDT': 'ZAMALUSDT'}
    return symbol_map.get(symbol, symbol)

def execute_order(action, raw_symbol, entry_price, sl_raw=None, tp_raw=None,
                  high_price=None, low_price=None, order_type=None):
    try:
        logger.info(f"\n{'='*60}")
        logger.info(f"🚀 Ejecución: {action} {raw_symbol} @ {entry_price}")
        logger.info(f"   SL webhook={sl_raw} | TP webhook={tp_raw}")
        logger.info(f"{'='*60}\n")

        if order_type is None:
            order_type = 'LIMIT' if USE_LIMIT_ORDERS else 'MARKET'

        symbol = convert_symbol(raw_symbol)
        entry_price = float(entry_price)

        # Filtro de mecha (red de seguridad)
        if not check_wick_filter(action, entry_price, high_price, low_price):
            return

        # Resolver SL/TP (webhook > fallback)
        sl_final, tp_final = resolve_sl_tp(action, entry_price, symbol, sl_raw, tp_raw)
        if sl_final is None or tp_final is None:
            logger.error("❌ No se pudo determinar SL/TP válido. Orden abortada.")
            return
        logger.info(f"📊 SL final: {sl_final} | TP final: {tp_final}")

        # Posición existente
        existing_pos_id, existing_qty = get_position_id(symbol)
        if existing_pos_id is not None and existing_qty > 0:
            logger.warning(f"⚠️ Ya existe posición para {symbol} ({existing_qty})")
            return

        balance = get_balance()
        if balance <= 0:
            logger.error("❌ Balance 0"); return

        set_leverage(symbol, LEVERAGE)
        quantity = calculate_quantity(balance, entry_price, POSITION_SIZE_PERCENT, LEVERAGE)
        logger.info(f"💰 Cantidad: {quantity}")
        side = 'BUY' if action == 'LONG' else 'SELL'

        if order_type == 'LIMIT':
            logger.info(f"⏳ LIMIT @ {entry_price} (timeout {LIMIT_TIMEOUT_MINUTES} min)")
            order_result, used_symbol = place_order(symbol, side, quantity, price=entry_price)
            if not order_result:
                logger.error("❌ No se pudo colocar LIMIT"); return
            order_id = order_result.get('orderId') or order_result.get('id')
            logger.info(f"📋 Order ID: {order_id}")
            timeout_seconds = LIMIT_TIMEOUT_MINUTES * 60
            start_time = time.time()
            filled = False
            while (time.time() - start_time) < timeout_seconds:
                status, filled_qty = get_order_status(used_symbol or symbol, order_id)
                if status in ['FILLED', 'PARTIALLY_FILLED'] and filled_qty > 0:
                    logger.info(f"✅ LIMIT llenada! Qty: {filled_qty}"); filled = True; break
                elif status == 'CANCELED':
                    logger.warning("⚠️ Orden cancelada por exchange"); return
                elif status == 'REJECTED':
                    logger.error("❌ Orden rechazada"); return
                time.sleep(30)
                logger.info(f"⏳ Esperando... {int(time.time()-start_time)}s")
            if not filled:
                logger.info(f"⏰ Timeout. Verificando fill...")
                pos_id, pos_qty = get_position_id(used_symbol or symbol)
                if pos_id is not None and pos_qty > 0:
                    logger.info(f"✅ SÍ se llenó. Position: {pos_id}"); filled = True; order_id = None
                else:
                    logger.info("🗑️ Cancelando LIMIT no ejecutada")
                    cancel_order(used_symbol or symbol, order_id)
                    logger.info("❌ Señal no operada (precio no alcanzado)"); return
            actual_symbol = used_symbol or symbol
        else:
            logger.info("🚀 ORDEN MARKET...")
            order_result, used_symbol = place_order(symbol, side, quantity)
            if not order_result:
                logger.error("❌ Orden NO ejecutada"); return
            actual_symbol = used_symbol or symbol

        logger.info("⏳ Esperando 2s registro de posición...")
        time.sleep(2)
        position_id, position_qty = get_position_id(actual_symbol)
        if not position_id:
            logger.warning("⚠️ Sin positionId tras ejecución"); return
        logger.info(f"✅ Position ID: {position_id} | Qty: {position_qty}")

        # SL de protección dura (exchange)
        place_stop_loss(actual_symbol, position_id, sl_final)

        # Monitor (BE + TP1 parcial + trailing; TP2 = objetivo del webhook)
        logger.info("👁️ Iniciando monitoreo...")
        threading.Thread(
            target=monitor_position,
            args=(actual_symbol, entry_price, action, sl_final,
                  position_id, position_qty, tp_final),
            daemon=True
        ).start()

        logger.info(f"{'='*60}\n")
    except Exception as e:
        logger.error(f"❌ Error execute_order: {e}")
        import traceback; traceback.print_exc()

def process_order(action, symbol, price, sl_raw=None, tp_raw=None,
                  high_price=None, low_price=None):
    logger.info(f"\n🔔 Process: {action} {symbol} {price} SL={sl_raw} TP={tp_raw}")
    if not BITUNIX_API_KEY:
        logger.error("❌ Faltan API Keys"); return
    threading.Thread(
        target=execute_order,
        args=(action, symbol, float(price), sl_raw, tp_raw, high_price, low_price),
        daemon=True
    ).start()

# ════════════════════════════════════════════════════════════════════════════
# WEBHOOKS
# ════════════════════════════════════════════════════════════════════════════
@app.route('/', methods=['GET'])
def index():
    return 'Bot running!'

@app.route('/health', methods=['GET'])
def health():
    return jsonify({'status': 'ok'}), 200

@app.route('/webhook', methods=['POST'])
def webhook():
    try:
        message = request.get_data(as_text=True).strip()
        logger.info(f"📨 Webhook: {message}")
        parts = message.split('|')

        if len(parts) >= 3 and parts[0].upper() == 'SFP':
            sfp_type = parts[1].upper()
            action = parts[2].upper()

            # Formato NUEVO (7 campos): SFP|CONFIRMATION|SIDE|SYMBOL|ENTRY|SL|TP
            if len(parts) >= 7:
                symbol = parts[3].strip()
                price = parts[4].strip()
                sl_raw = parts[5].strip()
                tp_raw = parts[6].strip()
                logger.info(f"✅ SFP {sfp_type} {action} {symbol} @{price} SL={sl_raw} TP={tp_raw}")
            # Formato ANTIGUO (5-6 campos): SFP|CONFIRMATION|SIDE|SYMBOL|ENTRY[|swing]
            elif len(parts) >= 5:
                symbol = parts[3].strip()
                price = parts[4].strip()
                sl_raw = parts[5].strip() if len(parts) >= 6 else None
                tp_raw = None
                logger.info(f"⚠️ SFP {sfp_type} formato antiguo {action} {symbol} @{price}")
            else:
                logger.warning(f"⚠️ Formato SFP incompleto: {message}")
                return jsonify({'status': 'error', 'message': 'Formato incompleto'}), 400

            if SFP_ALERT_MODE == 'BOTH' or SFP_ALERT_MODE == sfp_type:
                threading.Thread(target=process_order,
                                 args=(action, symbol, price, sl_raw, tp_raw)).start()
                return jsonify({'status': 'success', 'type': sfp_type}), 200
            logger.info(f"ℹ️ SFP {sfp_type} ignorado")
            return jsonify({'status': 'ignored', 'type': sfp_type}), 200

        elif len(parts) >= 3 and parts[0].upper() in ['LONG', 'SHORT']:
            action, symbol, price = parts[0].upper(), parts[1].strip(), parts[2].strip()
            logger.info(f"✅ Acción legacy: {action}")
            threading.Thread(target=process_order,
                             args=(action, symbol, price, None, None)).start()
            return jsonify({'status': 'success'}), 200

        return jsonify({'status': 'error', 'message': 'Formato no reconocido'}), 400
    except Exception as e:
        logger.error(f"❌ Error webhook: {e}")
        return jsonify({'status': 'error', 'message': str(e)}), 500

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 10000))
    logger.info(f"🚀 SFP Bot v2.0 iniciando en puerto {port}")
    app.run(host='0.0.0.0', port=port, debug=False)
