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

# ═══ Entrada MARKET (como el discord bot) ═══
ENTRY_ORDER_TYPE = os.environ.get('ENTRY_ORDER_TYPE', 'MARKET')  # 'MARKET' o 'LIMIT'
LIMIT_TIMEOUT_MINUTES = int(os.environ.get('LIMIT_TIMEOUT_MINUTES', '15'))

# ═══ BE + TRAILING STOP (activados para proteger ganancias) ═══
ENABLE_BE = os.environ.get('ENABLE_BE', 'true').lower() == 'true'
BE_ACTIVATION_PCT = float(os.environ.get('BE_ACTIVATION_PCT', '0.75'))
FEE_BUFFER_PCT = float(os.environ.get('FEE_BUFFER_PCT', '0.2'))
TRAILING_DISTANCE_PCT = float(os.environ.get('TRAILING_DISTANCE_PCT', '1.5'))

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

    # ═══ Brute-force de cantidad (como discord bot) ═══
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

# ═══ retorna TODAS las órdenes TP/SL del positionId (lista) ═══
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

# ═══ SL + TP en UNA SOLA llamada (Bitunix los maneja como config única) ═══
def place_tp_sl_combined(symbol, position_id, sl_price, tp_price):
    """
    Coloca SL y TP JUNTOS en una sola solicitud.
    Bitunix trata /tpsl/position/place_order como un SET de la configuración:
    enviar SL y TP por separado hace que el 2º sobrescriba y borre el 1º.
    """
    print(f"🛡️🎯 Colocando SL={sl_price} + TP={tp_price} para {symbol}...")

    sl_rounded = round(sl_price, get_price_precision(sl_price))
    tp_rounded = round(tp_price, get_price_precision(tp_price))

    # Cancelar cualquier TP/SL previo de esta posición
    for o in get_pending_tpsl_orders(symbol, position_id):
        oid = o.get('orderId')
        if oid:
            cancel_tpsl_order(symbol, oid)
            time.sleep(0.5)

    # Payload mínimo con AMBOS precios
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

# ════════════════════════════════════════════════════════════════════════════
# VERIFICACIÓN POST-COLOCACIÓN (escanea TODA la lista)
# ════════════════════════════════════════════════════════════════════════════
def _price_matches(found, expected, tol=0.0008):
    """Compara precios con tolerancia de 0.08%."""
    try:
        found = float(found); expected = float(expected)
    except (ValueError, TypeError):
        return False
    if expected == 0:
        return False
    return abs(found - expected) / expected <= tol

def verify_sltp_placed(symbol, position_id, sl_price, tp_price):
    """Confirma que SL y TP existen como órdenes pendientes en Bitunix."""
    has_sl = has_tp = False
    for attempt in range(3):
        time.sleep(2)
        orders = get_pending_tpsl_orders(symbol, position_id)
        has_sl = any(o.get('slPrice') and _price_matches(o.get('slPrice'), sl_price) for o in orders)
        has_tp = any(o.get('tpPrice') and _price_matches(o.get('tpPrice'), tp_price) for o in orders)
        if has_sl and has_tp:
            print(f"✅ VERIFICADO: SL y TP activos en Bitunix (intento {attempt+1})")
            return True, True
        print(f"🔍 SL={has_sl} TP={has_tp} (intento {attempt+1}/3)...")
    print(f"❌ NO confirmados en Bitunix (SL={has_sl}, TP={has_tp})")
    return has_sl, has_tp

# ════════════════════════════════════════════════════════════════════════════
# MONITOREO BE + TRAILING STOP (reemplaza monitor_be)
# ════════════════════════════════════════════════════════════════════════════
def monitor_trade(symbol, entry_price, action, position_id, tp_price):
    """
    Monitoreo de BE + Trailing Stop.
    - BE: cuando PnL >= BE_ACTIVATION_PCT (0.75%)
    - Trailing: después del BE, SL sigue el máximo con TRAILING_DISTANCE_PCT (1%)
    - TP nunca se mueve
    """
    fee_buffer = FEE_BUFFER_PCT / 100
    be_price = entry_price * (1 + fee_buffer) if action == 'LONG' else entry_price * (1 - fee_buffer)

    print(f"👁️ Monitor iniciado: {symbol}")
    print(f"   Entry: {entry_price} | BE en: {be_price:.6f} | TP: {tp_price}")
    print(f"   BE activación: {BE_ACTIVATION_PCT}% | Trailing distancia: {TRAILING_DISTANCE_PCT}%")

    be_activated = False
    trailing_activated = False
    highest_price = entry_price
    lowest_price = entry_price
    errors = 0

    while errors < 3:
        try:
            pos_id, pos_qty = get_position_id(symbol)
            if pos_id is None:
                print(f"✅ {symbol} cerrada. Monitor finalizado.")
                break

            current_price = get_current_price(symbol)
            if not current_price:
                errors += 1
                time.sleep(10)
                continue
            errors = 0

            # Calcular PnL %
            if action == 'LONG':
                pnl_pct = ((current_price - entry_price) / entry_price) * 100
                if current_price > highest_price:
                    highest_price = current_price
            else:  # SHORT
                pnl_pct = ((entry_price - current_price) / entry_price) * 100
                if current_price < lowest_price:
                    lowest_price = current_price

            # ═══ FASE 1: BREAK EVEN ═══
            if not be_activated and pnl_pct >= BE_ACTIVATION_PCT:
                print(f"\n🛡️ BE ACTIVADO (PnL {pnl_pct:.2f}%). Moviendo SL a {be_price:.6f}")
                if place_tp_sl_combined(symbol, pos_id, be_price, tp_price):
                    be_activated = True
                    print(f"   ✅ SL movido a BE: {be_price:.6f}")
                else:
                    print(f"   ❌ Error moviendo SL a BE")

            # ═══ FASE 2: TRAILING STOP (solo después del BE) ═══
            if be_activated and not trailing_activated:
                trailing_activated = True
                print(f"   🎯 Trailing activado. Distancia: {TRAILING_DISTANCE_PCT}%")

            if trailing_activated:
                # Calcular nuevo SL basado en máximo/mínimo alcanzado
                if action == 'LONG':
                    new_sl = highest_price * (1 - TRAILING_DISTANCE_PCT / 100)
                    # Solo mover si es mejor que el SL actual (BE)
                    if new_sl > be_price:
                        print(f"   📈 Trailing: SL de {be_price:.6f} → {new_sl:.6f} (máximo: {highest_price:.6f})")
                        if place_tp_sl_combined(symbol, pos_id, new_sl, tp_price):
                            be_price = new_sl  # Actualizar referencia
                        else:
                            print(f"   ❌ Error actualizando trailing")
                else:  # SHORT
                    new_sl = lowest_price * (1 + TRAILING_DISTANCE_PCT / 100)
                    if new_sl < be_price:
                        print(f"   📉 Trailing: SL de {be_price:.6f} → {new_sl:.6f} (mínimo: {lowest_price:.6f})")
                        if place_tp_sl_combined(symbol, pos_id, new_sl, tp_price):
                            be_price = new_sl
                        else:
                            print(f"   ❌ Error actualizando trailing")

            time.sleep(10)

        except Exception as e:
            print(f"⚠️ Error monitor: {e}")
            errors += 1
            time.sleep(10)

    print(f"🏁 Monitor finalizado {symbol}")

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

        # ═══ FILTRO DE SIZING (riesgo real por trade) ═══
        max_risk_pct = float(os.environ.get('MAX_RISK_PCT', '2.0'))
        notional = quantity * entry_price
        risk_usd = notional * (abs(entry_price - sl_final) / entry_price)
        risk_pct = (risk_usd / balance) * 100

        print(f"📊 Riesgo real: {risk_usd:.2f} USDT ({risk_pct:.2f}% del balance)")

        if risk_pct > max_risk_pct:
            print(f"⚠️ Sizing excede {max_risk_pct}%: riesgo real={risk_pct:.2f}%. Señal rechazada.")
            return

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

        # ═══ COLOCAR SL + TP EN UNA SOLA LLAMADA ═══
        combined_result = place_tp_sl_combined(actual_symbol, position_id, sl_final, tp_final)

        # ═══ VERIFICACIÓN CON BITUNIX ═══
        sl_ok, tp_ok = verify_sltp_placed(actual_symbol, position_id, sl_final, tp_final)

        # ═══ MONITOR BE + TRAILING (opcional) ═══
        if ENABLE_BE:
            threading.Thread(
                target=monitor_trade,
                args=(actual_symbol, entry_price, action, position_id, tp_final),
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
    return 'SFP Bot v3.2 running!'

@app.route('/health', methods=['GET'])
def health():
    return jsonify({'status': 'ok'}), 200

# ═══ Endpoint de diagnóstico (temporal): muestra órdenes TP/SL crudas ═══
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
    print(f"🚀 SFP Bot v3.2 iniciando en puerto {port}")
    app.run(host='0.0.0.0', port=port, debug=False)
