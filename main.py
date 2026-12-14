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
# LISTA DE BIG CAPS (editable)
# ════════════════════════════════════════════════════════════════════════════
BIG_CAP_LIST = [
    'BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'ADA', 'DOGE', 'AVAX',
    'DOT', 'LINK', 'MATIC', 'LTC', 'BCH', 'UNI', 'ATOM', 'NEAR',
    'APT', 'ARB', 'OP', 'FIL', 'TRX', 'TON', 'SUI', 'PEPE', 'SHIB',
    'TAO', 'ENS', 'WLD', 'THETA', 'RAY', 'LDO', 'TIA'
]

# ════════════════════════════════════════════════════════════════════════════
# PARÁMETROS DE RIESGO DINÁMICO
# ════════════════════════════════════════════════════════════════════════════
RISK_CONFIG = {
    'big_cap': {
        'sl_pct': 0.010,    # 1% SL
        'tp_pct': 0.011,    # 1.1% TP (ratio 1.1:1)
    },
    'default': {
        'sl_pct': 0.020,    # 2% SL
        'tp_pct': 0.022,    # 2.2% TP (ratio 1.1:1)
    }
}

# ════════════════════════════════════════════════════════════════════════════
# CONFIGURACIÓN DE ÓRDENES LIMIT
# ════════════════════════════════════════════════════════════════════════════
USE_IMMEDIATE_SLTP = os.environ.get('USE_IMMEDIATE_SLTP', 'true').lower() == 'true'  # ← FIX #4
MAX_WICK_PCT = float(os.environ.get('MAX_WICK_PCT', '1.0'))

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
    """
    Coloca orden LIMIT (si price dado) o MARKET (si price=None).
    reduce_only: True para SL/TP (cierra posición existente)
    """
    order_type = 'MARKET' if price is None else 'LIMIT'
    logger.info(f"📤 Orden {order_type} {side} {qty} {symbol}" +
                (f" @ {price}" if price else " (mercado)") +
                (" [REDUCE_ONLY]" if reduce_only else ""))
    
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
                    'tradeSide': 'CLOSE' if reduce_only else 'OPEN', 'orderType': order_type}
            if order_type == 'LIMIT':
                data['price'] = str(price)
                data['timeInForce'] = time_in_force
            if reduce_only:
                data['reduceOnly'] = True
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
# TRADING — FIX #2 y #4: SL/TP INMEDIATOS COMO LIMIT
# ════════════════════════════════════════════════════════════════════════════
def execute_order(action, raw_symbol, entry_price, sl_raw=None, tp_raw=None,
                  high_price=None, low_price=None, order_type=None):
    try:
        logger.info(f"\n{'='*60}")
        logger.info(f"🚀 Ejecución: {action} {raw_symbol} @ {entry_price}")
        logger.info(f"   SL webhook={sl_raw} | TP webhook={tp_raw}")
        logger.info(f"{'='*60}\n")

        if order_type is None:
            order_type = 'LIMIT' if USE_LIMIT_ORDERS else 'MARKET'

        symbol = raw_symbol.replace('.P', '')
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

        # ═══ COLOCAR ORDEN DE ENTRADA ═══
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

                # ═══ FIX #4: COLOCAR SL Y TP USANDO ENDPOINT NATIVO DE BITUNIX ═══
        logger.info("⏳ Esperando 3s para que Bitunix registre la posición...")
        time.sleep(3)  # ← Aumentado de 2s a 3s
        
        position_id, position_qty = get_position_id(actual_symbol)
        if not position_id:
            logger.error("⚠️ Sin positionId tras ejecución. SL/TP NO colocados.")
            # Intentar una vez más después de 5s
            time.sleep(5)
            position_id, position_qty = get_position_id(actual_symbol)
            if not position_id:
                logger.error("❌ No se pudo obtener positionId. Trade sin SL/TP.")
                return
        
        logger.info(f"✅ Position ID: {position_id} | Qty: {position_qty}")
        
        # ═══ COLOCAR SL USANDO ENDPOINT NATIVO ═══
        logger.info(f"🛡️ Colocando SL nativo @ {sl_final}...")
        sl_data = {
            'symbol': actual_symbol,
            'positionId': str(position_id),
            'slPrice': str(round(sl_final, get_price_precision(sl_final)))
        }
        sl_result = bitunix_request('POST', '/api/v1/futures/tpsl/position/place_order', 
                                    data=sl_data, auth=True)
        
        if sl_result and sl_result.get('code') == 0:
            sl_order_id = sl_result.get('data', {}).get('orderId')
            logger.info(f"✅ SL nativo colocado: {sl_order_id} @ {sl_final}")
        else:
            logger.error(f"❌ No se pudo colocar SL: {sl_result}")
        
        # ═══ COLOCAR TP USANDO ENDPOINT NATIVO ═══
        logger.info(f"🎯 Colocando TP nativo @ {tp_final}...")
        tp_data = {
            'symbol': actual_symbol,
            'positionId': str(position_id),
            'tpPrice': str(round(tp_final, get_price_precision(tp_final)))
        }
        tp_result = bitunix_request('POST', '/api/v1/futures/tpsl/position/place_order', 
                                    data=tp_data, auth=True)
        
        if tp_result and tp_result.get('code') == 0:
            tp_order_id = tp_result.get('data', {}).get('orderId')
            logger.info(f"✅ TP nativo colocado: {tp_order_id} @ {tp_final}")
        else:
            logger.error(f"❌ No se pudo colocar TP: {tp_result}")
        
        logger.info(f"{'='*60}\n")
        logger.info(f"✅ Trade completo: {action} {symbol} | Entry: {entry_price} | SL: {sl_final} | TP: {tp_final}")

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
    return 'SFP Bot v2.1 running!'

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
    logger.info(f"🚀 SFP Bot v2.1 iniciando en puerto {port}")
    app.run(host='0.0.0.0', port=port, debug=False)
