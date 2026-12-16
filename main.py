from flask import Flask, request, jsonify
import threading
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

# ═══ FIX #1: Entrada MARKET (como el discord bot) ═══
# MARKET elimina el "Parameter error" de precio (TIA/AAVE/AVAX/ENS)
ENTRY_ORDER_TYPE = os.environ.get('ENTRY_ORDER_TYPE', 'MARKET')  # 'MARKET' o 'LIMIT'
LIMIT_TIMEOUT_MINUTES = int(os.environ.get('LIMIT_TIMEOUT_MINUTES', '15'))

# ═══ BE opcional (desactivado para test de ratio fijo SFP) ═══
ENABLE_BE = os.environ.get('ENABLE_BE', 'false').lower() == 'true'
BE_ACTIVATION_PCT = float(os.environ.get('BE_ACTIVATION_PCT', '0.4'))
FEE_BUFFER_PCT = float(os.environ.get('FEE_BUFFER_PCT', '0.2'))

# ════════════════════════════════════════════════════════════════════════════
# LISTA DE BIG CAPS (para fallback de SL/TP si el webhook no trae)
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

def get_price_precision(price):
    # ═══ Versión del discord bot (la que funcionaba) ═══
    if price >= 1000: return 2
    elif price >= 100: return 2
    elif price >= 10: return 2
    elif price >= 1: return 3
    elif price >= 0.1: return 4
    elif price >= 0.01: return 5
    elif price >= 0.001: return 6
    else: return 7

def place_order(symbol, side, qty, price=None):
    """Entrada. MARKET por defecto (como discord bot). LIMIT opcional."""
    order_type = 'MARKET' if price is None else 'LIMIT'
    print(f"📤 Colocando orden {order_type} {side} de {qty} {symbol}" +
          (f" @ {price}" if price else " (mercado)"))

    symbol_variations = [symbol, symbol.replace('USDT', '-USDT'), symbol.replace('USDT', '_USDT')]

    if price is not None:
        price = round(price, get_price_precision(price))

    # ═══ FIX #3: Brute-force de cantidad (como discord bot) ═══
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
                'tradeSide': 'OPEN',
                'orderType': order_type
            }
            if order_type == 'LIMIT':
                data['price'] = str(price)
                data['timeInForce'] = 'GTC'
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
        if isinstance(data, list):
            for order in data:
                if str(order.get('positionId')) == str(position_id):
                    return order
    return None

def cancel_tpsl_order(symbol, order_id):
    result = bitunix_request('POST', '/api/v1/futures/tpsl/cancel_order', data={
        'symbol': symbol, 'orderId': str(order_id)}, auth=True)
    return result and result.get('code') == 0

def place_stop_loss_limit(symbol, position_qty, sl_price, position_side):
    """SL como orden LIMIT reduceOnly (visible en gráfico, ejecuta al tocar)."""
    print(f"🛡️ Colocando SL LIMIT @ {sl_price} para {symbol} ({position_side})")
    
    # Determinar el lado de cierre (opuesto a la posición)
    close_side = 'SELL' if position_side == 'LONG' else 'BUY'
    
    # Redondear precio
    sl_rounded = round(sl_price, get_price_precision(sl_price))
    
    # Formatear cantidad
    qty_str = f"{position_qty:.10f}".rstrip('0').rstrip('.')
    
    data = {
        'symbol': symbol,
        'qty': qty_str,
        'side': close_side,
        'tradeSide': 'CLOSE',
        'orderType': 'LIMIT',
        'price': str(sl_rounded),
        'timeInForce': 'GTC',
        'reduceOnly': True
    }
    
    result = bitunix_request('POST', '/api/v1/futures/trade/place_order', data=data, auth=True)
    
    if result and result.get('code') == 0:
        order_id = result.get('data', {}).get('orderId') if isinstance(result.get('data'), dict) else result.get('data')
        print(f"✅ SL LIMIT colocado: {order_id} @ {sl_rounded}")
        return order_id
    
    print(f"❌ Error SL LIMIT: {result}")
    return None
    
def place_take_profit(symbol, position_id, tp_price):
    """TP nativo con payload MÍNIMO (3 campos) — simétrico al SL."""
    print(f"🎯 Colocando TP en {tp_price} para {symbol}...")
    tp_price_rounded = round(tp_price, get_price_precision(tp_price))
    data = {
        'symbol': symbol,
        'positionId': str(position_id),
        'tpPrice': str(tp_price_rounded)
    }
    result = bitunix_request('POST', '/api/v1/futures/tpsl/position/place_order',
                             data=data, auth=True)
    if result and result.get('code') == 0:
        print(f"✅ Take Profit colocado: {tp_price_rounded}")
        return result.get('data')
    print(f"⚠️ Error colocando TP: {result}")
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
# VERIFICACIÓN POST-COLOCACIÓN (confirmación con Bitunix)
# ════════════════════════════════════════════════════════════════════════════
def verify_sltp_placed(symbol, position_id, sl_price, tp_price):
    """Confirma que SL y TP existen como órdenes pendientes en Bitunix."""
    for attempt in range(3):
        time.sleep(2)
        order = get_pending_tpsl_orders(symbol, position_id)
        if order:
            has_sl = order.get('slPrice') is not None
            has_tp = order.get('tpPrice') is not None
            if has_sl and has_tp:
                print(f"✅ VERIFICADO: SL y TP activos en Bitunix (intento {attempt+1})")
                return True, True
            elif has_sl:
                print(f"⚠️ VERIFICADO: solo SL activo (intento {attempt+1})")
                return True, False
            elif has_tp:
                print(f"⚠️ VERIFICADO: solo TP activo (intento {attempt+1})")
                return False, True
        print(f"🔍 SL/TP aún no confirmados (intento {attempt+1}/3)...")
    print(f"❌ SL/TP NO confirmados en Bitunix")
    return False, False

# ════════════════════════════════════════════════════════════════════════════
# MONITOREO DE BE (opcional)
# ════════════════════════════════════════════════════════════════════════════
def monitor_be(symbol, entry_price, action, position_id):
    """Mueve el SL a break-even cuando el PnL supera BE_ACTIVATION_PCT."""
    fee_buffer = FEE_BUFFER_PCT / 100
    be_price = entry_price * (1 + fee_buffer) if action == 'LONG' else entry_price * (1 - fee_buffer)
    print(f"👁️ Monitor BE iniciado: {symbol} (BE en {be_price:.6f})")
    be_done = False
    errors = 0
    while not be_done and errors < 3:
        try:
            pos_id, pos_qty = get_position_id(symbol)
            if pos_id is None:
                print(f"✅ {symbol} cerrada. Monitor BE finalizado.")
                break
            price = get_current_price(symbol)
            if not price:
                errors += 1; time.sleep(10); continue
            errors = 0
            pnl = ((price - entry_price) / entry_price * 100) if action == 'LONG' \
                  else ((entry_price - price) / entry_price * 100)
            if pnl >= BE_ACTIVATION_PCT:
                print(f"🛡️ BE ACTIVADO (PnL {pnl:.2f}%). Moviendo SL a {be_price:.6f}")
                if place_stop_loss(symbol, pos_id, be_price):
                    be_done = True
            time.sleep(10)
        except Exception as e:
            print(f"⚠️ Error monitor BE: {e}")
            errors += 1
            time.sleep(10)
    print(f"🏁 Monitor BE finalizado {symbol}")

# ════════════════════════════════════════════════════════════════════════════
# RIESGO (mejoras del SFP)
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
    """Prioriza SL/TP del webhook; valida dirección y NaN; fallback big_cap."""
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

def execute_order(action, raw_symbol, entry_price, sl_raw=None, tp_raw=None):
    try:
        print(f"\n{'='*60}")
        print(f"🚀 Ejecución: {action} {raw_symbol} @ {entry_price} | Entrada: {ENTRY_ORDER_TYPE}")
        print(f"{'='*60}\n")

        symbol = convert_symbol(raw_symbol)
        entry_price = float(entry_price)

        sl_final, tp_final = resolve_sl_tp(action, entry_price, symbol, sl_raw, tp_raw)
        if sl_final is None or tp_final is None:
            print("❌ SL/TP inválido. Orden abortada."); return
        print(f"📊 SL final: {sl_final} | TP final: {tp_final}")

        existing_pos_id, existing_qty = get_position_id(symbol)
        if existing_pos_id is not None and existing_qty > 0:
            print(f"⚠️ Ya existe posición para {symbol} ({existing_qty})"); return

        balance = get_balance()
        if balance <= 0:
            print("❌ Balance 0"); return

        set_leverage(symbol, LEVERAGE)
        quantity = calculate_quantity(balance, entry_price, POSITION_SIZE_PERCENT, LEVERAGE)
        print(f"💰 Cantidad: {quantity}")
        side = 'BUY' if action == 'LONG' else 'SELL'

        # ═══ COLOCAR ENTRADA (MARKET por defecto) ═══
        price_for_limit = entry_price if ENTRY_ORDER_TYPE == 'LIMIT' else None
        order_result, used_symbol = place_order(symbol, side, quantity, price=price_for_limit)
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

        # ═══ COLOCAR SL COMO LIMIT reduceOnly ═══
        position_side = 'LONG' if action == 'LONG' else 'SHORT'
        sl_order_id = place_stop_loss_limit(actual_symbol, position_qty, sl_final, position_side)

        # ═══ COLOCAR TP NATIVO (funciona bien) ═══
        tp_result = place_take_profit(actual_symbol, position_id, tp_final)

        # ═══ VERIFICACIÓN CON BITUNIX ═══
        sl_ok, tp_ok = verify_sltp_placed(actual_symbol, position_id, sl_final, tp_final)

        # ═══ MONITOR BE (opcional) ═══
        if ENABLE_BE:
            threading.Thread(
                target=monitor_be,
                args=(actual_symbol, entry_price, action, position_id),
                daemon=True
            ).start()

        print(f"{'='*60}\n")
        if sl_ok and tp_ok:
            print(f"✅✅ TRADE COMPLETO Y VERIFICADO: {action} {symbol} | "
                  f"Entry: {entry_price} | SL: {sl_final} | TP: {tp_final}")
        else:
            print(f"⚠️ TRADE ABIERTO PERO SL/TP NO VERIFICADOS: {action} {symbol} | "
                  f"Entry: {entry_price} | SL: {sl_final} | TP: {tp_final}")

    except Exception as e:
        print(f"❌ Error execute_order: {e}")
        import traceback
        traceback.print_exc()

def process_order(action, symbol, price, sl_raw=None, tp_raw=None):
    print(f"\n🔔 Process: {action} {symbol} {price} SL={sl_raw} TP={tp_raw}")
    if not BITUNIX_API_KEY:
        print("❌ Faltan API Keys"); return
    threading.Thread(
        target=execute_order,
        args=(action, symbol, float(price), sl_raw, tp_raw),
        daemon=True
    ).start()

# ════════════════════════════════════════════════════════════════════════════
# WEBHOOKS
# ════════════════════════════════════════════════════════════════════════════
@app.route('/', methods=['GET'])
def index():
    return 'SFP Bot v3.0 running!'

@app.route('/health', methods=['GET'])
def health():
    return jsonify({'status': 'ok'}), 200

@app.route('/webhook', methods=['POST'])
def webhook():
    try:
        message = request.get_data(as_text=True).strip()
        print(f"📨 Webhook: {message}")
        parts = message.split('|')

        if len(parts) >= 3 and parts[0].upper() == 'SFP':
            sfp_type = parts[1].upper()
            action = parts[2].upper()
            if len(parts) >= 7:
                symbol = parts[3].strip()
                price = parts[4].strip()
                sl_raw = parts[5].strip()
                tp_raw = parts[6].strip()
                print(f"✅ SFP {sfp_type} {action} {symbol} @{price} SL={sl_raw} TP={tp_raw}")
            elif len(parts) >= 5:
                symbol = parts[3].strip()
                price = parts[4].strip()
                sl_raw = parts[5].strip() if len(parts) >= 6 else None
                tp_raw = None
                print(f"⚠️ SFP {sfp_type} formato antiguo {action} {symbol} @{price}")
            else:
                print(f"⚠️ Formato SFP incompleto: {message}")
                return jsonify({'status': 'error', 'message': 'Formato incompleto'}), 400

            if SFP_ALERT_MODE == 'BOTH' or SFP_ALERT_MODE == sfp_type:
                threading.Thread(target=process_order,
                                 args=(action, symbol, price, sl_raw, tp_raw)).start()
                return jsonify({'status': 'success', 'type': sfp_type}), 200
            print(f"ℹ️ SFP {sfp_type} ignorado")
            return jsonify({'status': 'ignored', 'type': sfp_type}), 200

        elif len(parts) >= 3 and parts[0].upper() in ['LONG', 'SHORT']:
            action = parts[0].upper()
            symbol = parts[1].strip()
            price = parts[2].strip()
            print(f"✅ Acción legacy: {action}")
            threading.Thread(target=process_order,
                             args=(action, symbol, price, None, None)).start()
            return jsonify({'status': 'success'}), 200

        return jsonify({'status': 'error', 'message': 'Formato no reconocido'}), 400
    except Exception as e:
        print(f"❌ Error webhook: {e}")
        return jsonify({'status': 'error', 'message': str(e)}), 500

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 10000))
    print(f"🚀 SFP Bot v3.0 iniciando en puerto {port}")
    app.run(host='0.0.0.0', port=port, debug=False)
