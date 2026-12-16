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
import math

# ════════════════════════════════════════════════════════════════════════════
# LOGS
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

ENTRY_ORDER_TYPE = os.environ.get('ENTRY_ORDER_TYPE', 'LIMIT')
LIMIT_TIMEOUT_MINUTES = int(os.environ.get('LIMIT_TIMEOUT_MINUTES', '15'))
SFP_ALERT_MODE = os.environ.get('SFP_ALERT_MODE', 'CONFIRMATION')
MAX_WICK_PCT = float(os.environ.get('MAX_WICK_PCT', '1.0'))

# Verificación de SL/TP
VERIFY_RETRIES = int(os.environ.get('VERIFY_RETRIES', '3'))
VERIFY_WAIT_SECONDS = int(os.environ.get('VERIFY_WAIT_SECONDS', '2'))

# ════════════════════════════════════════════════════════════════════════════
# LISTA DE BIG CAPS
# ════════════════════════════════════════════════════════════════════════════
BIG_CAP_LIST = [
    'BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'ADA', 'DOGE', 'AVAX',
    'DOT', 'LINK', 'MATIC', 'LTC', 'BCH', 'UNI', 'ATOM', 'NEAR',
    'APT', 'ARB', 'OP', 'FIL', 'TRX', 'TON', 'SUI', 'PEPE', 'SHIB',
    'TAO', 'ENS', 'WLD', 'THETA', 'RAY', 'LDO', 'TIA', 'COMP', 'AAVE'
]

RISK_CONFIG = {
    'big_cap': {'sl_pct': 0.010, 'tp_pct': 0.011},
    'default': {'sl_pct': 0.020, 'tp_pct': 0.022},
}

# ════════════════════════════════════════════════════════════════════════════
# CACHÉ DE FILTROS DE SÍMBOLO
# ════════════════════════════════════════════════════════════════════════════
_symbol_filters_cache = {}

def get_symbol_filters(symbol):
    if symbol in _symbol_filters_cache:
        return _symbol_filters_cache[symbol]
    result = bitunix_request('GET', '/api/v1/futures/market/symbol',
                             params={'symbol': symbol}, auth=False, max_retries=1)
    step_size, min_qty, price_step = 0.001, 0.001, 0.01
    if result and result.get('code') == 0:
        data = result.get('data', {})
        if isinstance(data, list) and len(data) > 0:
            data = data[0]
        if isinstance(data, dict):
            step_size = float(data.get('stepSize') or data.get('quantityStep') or 0.001) or 0.001
            min_qty = float(data.get('minQty') or data.get('minQuantity') or 0.001) or 0.001
            price_scale = data.get('priceScale')
            tick = data.get('tickSize') or data.get('priceStep')
            if price_scale is not None:
                try:
                    price_step = 10 ** (-int(price_scale))
                except (ValueError, TypeError):
                    price_step = float(tick) if tick else 0.01
            elif tick:
                price_step = float(tick)
    _symbol_filters_cache[symbol] = {'step_size': step_size, 'min_qty': min_qty, 'price_step': price_step}
    logger.info(f"📊 Filtros {symbol}: qtyStep={step_size}, minQty={min_qty}, priceTick={price_step}")
    return _symbol_filters_cache[symbol]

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

def set_leverage(symbol, leverage):
    result = bitunix_request('POST', '/api/v1/futures/account/change_leverage', data={
        'symbol': symbol, 'leverage': leverage, 'marginCoin': 'USDT'}, auth=True)
    return result and result.get('code') == 0

def get_price_precision(price):
    if price >= 1000: return 2
    elif price >= 100: return 2
    elif price >= 10: return 3
    elif price >= 1: return 4
    elif price >= 0.1: return 5
    elif price >= 0.01: return 6
    elif price >= 0.001: return 7
    else: return 8

def place_order(symbol, side, qty, price=None, time_in_force='GTC', reduce_only=False):
    order_type = 'MARKET' if price is None else 'LIMIT'
    filters = get_symbol_filters(symbol)
    step_size = filters['step_size']
    min_qty = filters['min_qty']
    price_step = filters['price_step']

    qty = round(qty / step_size) * step_size
    qty = round(qty, 10)
    if qty < min_qty:
        qty = min_qty
    if qty <= 0:
        logger.error(f"❌ Cantidad inválida: {qty}")
        return None, None
    qty_str = f"{qty:.10f}".rstrip('0').rstrip('.')

    if price is not None:
        price = round(price / price_step) * price_step
        price = round(price, 10)
        if price <= 0:
            logger.error(f"❌ Precio inválido: {price}")
            return None, None
        price_str = f"{price:.10f}".rstrip('0').rstrip('.')
        logger.info(f"📤 Orden {order_type} {side} {qty_str} {symbol} @ {price_str}")
    else:
        price_str = None
        logger.info(f"📤 Orden MARKET {side} {qty_str} {symbol}")

    data = {
        'symbol': symbol, 'qty': qty_str, 'side': side,
        'tradeSide': 'CLOSE' if reduce_only else 'OPEN', 'orderType': order_type
    }
    if order_type == 'LIMIT':
        data['price'] = price_str
        data['timeInForce'] = time_in_force
    if reduce_only:
        data['reduceOnly'] = True

    result = bitunix_request('POST', '/api/v1/futures/trade/place_order',
                             data=data, auth=True, max_retries=1)
    if result and result.get('code') == 0:
        logger.info(f"✅ Orden {order_type} colocada: {qty_str} {symbol}" +
                    (f" @ {price_str}" if price_str else ""))
        return result.get('data'), symbol
    logger.error(f"❌ {symbol}: {result.get('msg') if result else 'Sin respuesta'}")
    return None, None

def cancel_order(symbol, order_id):
    logger.info(f"🗑️ Cancelando orden {order_id} en {symbol}")
    result = bitunix_request('POST', '/api/v1/futures/trade/cancel_order',
                             data={'symbol': symbol, 'orderId': str(order_id)}, auth=True)
    if result and result.get('code') == 0:
        logger.info(f"✅ Orden {order_id} cancelada"); return True
    if result and result.get('code') == 404:
        logger.info(f"ℹ️ Orden {order_id} ya no existe"); return True
    logger.warning(f"⚠️ Error cancelando: {result}")
    return False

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
                return position_id, position_qty
    return None, 0

def get_open_orders(symbol):
    """Consulta órdenes abiertas del símbolo (para verificar SL LIMIT reduceOnly)."""
    result = bitunix_request('GET', '/api/v1/futures/trade/open_orders',
                             params={'symbol': symbol}, auth=True, max_retries=1)
    if result and result.get('code') == 0:
        data = result.get('data', [])
        if isinstance(data, dict):
            data = data.get('list', data.get('orders', []))
        return data if isinstance(data, list) else []
    return []

def get_pending_tpsl_orders(symbol):
    """Consulta órdenes TP/SL nativas pendientes."""
    result = bitunix_request('GET', '/api/v1/futures/tpsl/get_pending_orders',
                             params={'symbol': symbol}, auth=True, max_retries=1)
    if result and result.get('code') == 0:
        data = result.get('data', [])
        if isinstance(data, dict):
            data = data.get('list', data.get('orders', []))
        return data if isinstance(data, list) else []
    return []

def _price_matches(found, expected, tol=0.0006):
    """Compara precios con tolerancia de 0.06%."""
    try:
        found = float(found); expected = float(expected)
    except (ValueError, TypeError):
        return False
    if expected == 0:
        return False
    return abs(found - expected) / expected <= tol

def place_stop_loss_native(symbol, position_id, sl_price, position_side):
    """SL nativo con Mark Price trigger (como Neptune/3K)."""
    logger.info(f"🛡️ SL nativo @ {sl_price} para {symbol} ({position_side})")
    
    sl_rounded = round(sl_price, get_price_precision(sl_price))
    
    data = {
        'symbol': symbol,
        'positionId': str(position_id),
        'slPrice': str(sl_rounded),
        'slOrderType': 'MARKET',
        'slTriggerType': 'MARK_PRICE',  # ← CAMBIO: Mark Price en lugar de Contract Price
        'slTriggerPrice': str(sl_rounded),  # ← NUEVO: precio de trigger explícito
        'side': position_side
    }
    
    logger.info(f"📤 Payload SL: {json.dumps(data, indent=2)}")
    
    result = bitunix_request('POST', '/api/v1/futures/tpsl/position/place_order', 
                             data=data, auth=True)
    
    logger.info(f"📦 Respuesta SL completa: {json.dumps(result, indent=2)}")
    
    if result and result.get('code') == 0:
        raw_data = result.get('data')
        order_id = None
        if isinstance(raw_data, dict):
            order_id = (raw_data.get('orderId') or raw_data.get('id') or 
                       raw_data.get('entrustId') or raw_data.get('slOrderId'))
        elif isinstance(raw_data, (int, str)):
            order_id = raw_data
        
        if order_id:
            logger.info(f"✅ SL nativo colocado: {order_id} @ {sl_rounded}")
        else:
            logger.warning(f"⚠️ SL aceptado pero sin orderId: {raw_data}")
        
        return order_id
    
    logger.error(f"❌ Error SL nativo: {result}")
    return None

def place_take_profit_native(symbol, position_id, tp_price, position_side):
    """TP nativo con Mark Price trigger (como Neptune/3K)."""
    logger.info(f"🎯 TP nativo @ {tp_price} para {symbol} ({position_side})")
    
    tp_rounded = round(tp_price, get_price_precision(tp_price))
    
    data = {
        'symbol': symbol,
        'positionId': str(position_id),
        'tpPrice': str(tp_rounded),
        'tpOrderType': 'MARKET',
        'tpTriggerType': 'MARK_PRICE',  # ← CAMBIO: Mark Price en lugar de Contract Price
        'tpTriggerPrice': str(tp_rounded),  # ← NUEVO: precio de trigger explícito
        'side': position_side
    }
    
    logger.info(f"📤 Payload TP: {json.dumps(data, indent=2)}")
    
    result = bitunix_request('POST', '/api/v1/futures/tpsl/position/place_order', 
                             data=data, auth=True)
    
    logger.info(f"📦 Respuesta TP completa: {json.dumps(result, indent=2)}")
    
    if result and result.get('code') == 0:
        raw_data = result.get('data')
        order_id = None
        if isinstance(raw_data, dict):
            order_id = (raw_data.get('orderId') or raw_data.get('id') or 
                       raw_data.get('entrustId') or raw_data.get('tpOrderId'))
        elif isinstance(raw_data, (int, str)):
            order_id = raw_data
        
        if order_id:
            logger.info(f"✅ TP nativo colocado: {order_id} @ {tp_rounded}")
        else:
            logger.warning(f"⚠️ TP aceptado pero sin orderId: {raw_data}")
        
        return order_id
    
    logger.error(f"❌ Error TP nativo: {result}")
    return None

# ════════════════════════════════════════════════════════════════════════════
# VERIFICACIÓN POST-COLOCACIÓN (CONFIRMACIÓN DE BITUNIX)
# ════════════════════════════════════════════════════════════════════════════
def verify_sl_placed(symbol, sl_price, position_side):
    """Confirma que el SL LIMIT reduceOnly existe en órdenes abiertas de Bitunix."""
    close_side = 'SELL' if position_side == 'LONG' else 'BUY'
    for attempt in range(VERIFY_RETRIES):
        time.sleep(VERIFY_WAIT_SECONDS)
        open_orders = get_open_orders(symbol)
        for o in open_orders:
            o_side = (o.get('side') or '').upper()
            o_price = o.get('price') or o.get('avgPrice') or o.get('orderPrice')
            is_close = o.get('tradeSide') == 'CLOSE' or o.get('reduceOnly') in (True, 'true', 'True')
            if o_side == close_side and is_close and _price_matches(o_price, sl_price):
                logger.info(f"✅ SL VERIFICADO en Bitunix @ {sl_price} (intentos: {attempt+1})")
                return True
        logger.info(f"🔍 SL no confirmado aún (intento {attempt+1}/{VERIFY_RETRIES}). Reintentando colocación...")
        if attempt < VERIFY_RETRIES - 1:
            _, sl_rounded = place_stop_loss_limit(symbol, get_position_id(symbol)[1], sl_price, position_side)
            sl_price = sl_rounded
    logger.error(f"❌ SL NO CONFIRMADO en Bitunix después de {VERIFY_RETRIES} intentos @ {sl_price}")
    return False

def verify_tp_placed(symbol, tp_price, position_id):
    """Confirma que el TP nativo existe en órdenes pendientes de Bitunix."""
    for attempt in range(VERIFY_RETRIES):
        time.sleep(VERIFY_WAIT_SECONDS)
        tpsl = get_pending_tpsl_orders(symbol)
        for o in tpsl:
            o_tp = o.get('tpPrice') or o.get('price')
            if _price_matches(o_tp, tp_price):
                logger.info(f"✅ TP VERIFICADO en Bitunix @ {tp_price} (intentos: {attempt+1})")
                return True
        logger.info(f"🔍 TP no confirmado aún (intento {attempt+1}/{VERIFY_RETRIES}). Reintentando colocación...")
        if attempt < VERIFY_RETRIES - 1:
            _, tp_rounded = place_take_profit_native(symbol, position_id, tp_price, '')
            tp_price = tp_rounded
    logger.error(f"❌ TP NO CONFIRMADO en Bitunix después de {VERIFY_RETRIES} intentos @ {tp_price}")
    return False

# ════════════════════════════════════════════════════════════════════════════
# RIESGO
# ════════════════════════════════════════════════════════════════════════════
def is_big_cap(symbol):
    base = symbol.replace('USDT', '').replace('-USDT', '').replace('_USDT', '').replace('.P', '')
    return base in BIG_CAP_LIST

def safe_float(value):
    try:
        f = float(value)
        if f != f or f <= 0:
            return None
        return f
    except (ValueError, TypeError):
        return None

def fallback_sl_tp(action, entry_price, symbol):
    cfg = RISK_CONFIG['big_cap'] if is_big_cap(symbol) else RISK_CONFIG['default']
    if action == 'LONG':
        return entry_price * (1 - cfg['sl_pct']), entry_price * (1 + cfg['tp_pct'])
    return entry_price * (1 + cfg['sl_pct']), entry_price * (1 - cfg['tp_pct'])

def resolve_sl_tp(action, entry_price, symbol, sl_raw, tp_raw):
    sl = safe_float(sl_raw)
    tp = safe_float(tp_raw)
    if sl is not None:
        if action == 'LONG' and sl >= entry_price: sl = None
        if action == 'SHORT' and sl <= entry_price: sl = None
    if tp is not None:
        if action == 'LONG' and tp <= entry_price: tp = None
        if action == 'SHORT' and tp >= entry_price: tp = None
    if sl is None or tp is None:
        f_sl, f_tp = fallback_sl_tp(action, entry_price, symbol)
        sl = sl if sl is not None else f_sl
        tp = tp if tp is not None else f_tp
    if sl is None or tp is None:
        return None, None
    return round(sl, 8), round(tp, 8)

def check_wick_filter(action, entry_price, high_price, low_price):
    if not high_price or not low_price:
        return True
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
    return round((usdt_to_use * leverage) / entry_price, 6)

# ════════════════════════════════════════════════════════════════════════════
# TRADING
# ════════════════════════════════════════════════════════════════════════════
def execute_order(action, raw_symbol, entry_price, sl_raw=None, tp_raw=None,
                  high_price=None, low_price=None):
    try:
        logger.info(f"\n{'='*60}")
        logger.info(f"🚀 Ejecución: {action} {raw_symbol} @ {entry_price} | Tipo: {ENTRY_ORDER_TYPE}")
        logger.info(f"{'='*60}\n")

        symbol = raw_symbol.replace('.P', '')
        entry_price = float(entry_price)

        if not check_wick_filter(action, entry_price, high_price, low_price):
            return

        sl_final, tp_final = resolve_sl_tp(action, entry_price, symbol, sl_raw, tp_raw)
        if sl_final is None or tp_final is None:
            logger.error("❌ SL/TP inválido. Orden abortada."); return
        logger.info(f"📊 SL final: {sl_final} | TP final: {tp_final}")

        existing_pos_id, existing_qty = get_position_id(symbol)
        if existing_pos_id is not None and existing_qty > 0:
            logger.warning(f"⚠️ Ya existe posición para {symbol} ({existing_qty})"); return

        balance = get_balance()
        if balance <= 0:
            logger.error("❌ Balance 0"); return

        set_leverage(symbol, LEVERAGE)
        quantity = calculate_quantity(balance, entry_price, POSITION_SIZE_PERCENT, LEVERAGE)
        logger.info(f"💰 Cantidad: {quantity}")
        side = 'BUY' if action == 'LONG' else 'SELL'
        position_side = 'LONG' if action == 'LONG' else 'SHORT'

        position_id = None
        position_qty = 0
        actual_symbol = symbol

        if ENTRY_ORDER_TYPE == 'MARKET':
            logger.info(f"🚀 ORDEN MARKET {side} {symbol}")
            order_result, used_symbol = place_order(symbol, side, quantity)
            if not order_result:
                logger.error("❌ Orden MARKET NO ejecutada"); return
            actual_symbol = used_symbol or symbol
            time.sleep(3)
            position_id, position_qty = get_position_id(actual_symbol)
        else:
            logger.info(f"⏳ LIMIT @ {entry_price} (timeout {LIMIT_TIMEOUT_MINUTES} min)")
            order_result, used_symbol = place_order(symbol, side, quantity, price=entry_price)
            if not order_result:
                logger.error("❌ No se pudo colocar LIMIT"); return
            order_id = order_result.get('orderId') or order_result.get('id')
            logger.info(f"📋 Order ID: {order_id}")
            actual_symbol = used_symbol or symbol
            timeout_seconds = LIMIT_TIMEOUT_MINUTES * 60
            start_time = time.time()
            while (time.time() - start_time) < timeout_seconds:
                position_id, position_qty = get_position_id(actual_symbol)
                if position_id is not None and position_qty > 0:
                    logger.info(f"✅ ¡Orden LIMIT LLENADA! Position: {position_id}, Qty: {position_qty}")
                    break
                time.sleep(10)
                logger.info(f"⏳ Esperando fill... {int(time.time()-start_time)}s")
            if position_id is None:
                logger.info("⏰ Timeout sin fill. Cancelando orden...")
                cancel_order(actual_symbol, order_id)
                logger.info("❌ Señal no operada (precio no alcanzado)")
                return

        if position_id is None:
            logger.error("❌ No se pudo obtener positionId. Trade sin SL/TP."); return
        logger.info(f"✅ Position ID: {position_id} | Qty: {position_qty}")

        # ═══ COLOCAR SL (LIMIT reduceOnly) ═══
        sl_order_id, sl_rounded = place_stop_loss_limit(actual_symbol, position_qty, sl_final, position_side)
        # ═══ COLOCAR TP (nativo) ═══
        tp_order_id, tp_rounded = place_take_profit_native(actual_symbol, position_id, tp_final, position_side)

        # ═══ VERIFICACIÓN CON BITUNIX (CONFIRMACIÓN) ═══
        logger.info(f"\n🔐 VERIFICANDO colocación con Bitunix...")
        sl_ok = verify_sl_placed(actual_symbol, sl_rounded, position_side)
        tp_ok = verify_tp_placed(actual_symbol, tp_rounded, position_id)

        logger.info(f"{'='*60}\n")
        if sl_ok and tp_ok:
            logger.info(f"✅✅ TRADE COMPLETO Y VERIFICADO: {action} {symbol} | "
                        f"Entry: {entry_price} | SL: {sl_rounded} | TP: {tp_rounded}")
        elif sl_ok and not tp_ok:
            logger.warning(f"⚠️ TRADE: SL verificado, TP NO. {action} {symbol} | "
                           f"Entry: {entry_price} | SL: {sl_rounded} | TP: {tp_rounded}")
        elif not sl_ok and tp_ok:
            logger.warning(f"⚠️ TRADE: TP verificado, SL NO. {action} {symbol} | "
                           f"Entry: {entry_price} | SL: {sl_rounded} | TP: {tp_rounded}")
        else:
            logger.error(f"❌❌ TRADE SIN PROTECCIÓN: ni SL ni TP verificados. {action} {symbol} | "
                         f"Entry: {entry_price} | SL: {sl_rounded} | TP: {tp_rounded}")

    except Exception as e:
        logger.error(f"❌ Error execute_order: {e}")
        import traceback
        traceback.print_exc()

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
    return 'SFP Bot v2.6 running!'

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
            if len(parts) >= 7:
                symbol, price = parts[3].strip(), parts[4].strip()
                sl_raw, tp_raw = parts[5].strip(), parts[6].strip()
                logger.info(f"✅ SFP {sfp_type} {action} {symbol} @{price} SL={sl_raw} TP={tp_raw}")
            elif len(parts) >= 5:
                symbol, price = parts[3].strip(), parts[4].strip()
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
    logger.info(f"🚀 SFP Bot v2.6 iniciando en puerto {port}")
    app.run(host='0.0.0.0', port=port, debug=False)
