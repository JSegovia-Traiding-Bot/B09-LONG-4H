import os, json, math, requests
import pandas as pd
import numpy as np

ACTIVOS = ["ETHUSDT", "BTCUSDT", "SOLUSDT", "BNBUSDT", "NEARUSDT"]
REGLAS = {
    "ETHUSDT":  {"step": 0.001, "min_q": 0.001, "min_n": 20.0},
    "BTCUSDT":  {"step": 0.001, "min_q": 0.001, "min_n": 100.0},
    "SOLUSDT":  {"step": 0.01,  "min_q": 0.01,  "min_n": 5.0},
    "BNBUSDT":  {"step": 0.01,  "min_q": 0.01,  "min_n": 5.0},
    "NEARUSDT": {"step": 0.1,   "min_q": 0.1,   "min_n": 5.0}
}
PROTO = "https" + ":" + "//"

def enviar_telegram(msg):
    tk = os.getenv("TELEGRAM_TOKEN", "").strip()
    cid = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if tk and cid:
        url = PROTO + "/".join(["api.telegram.org", "bot" + tk, "sendMessage"])
        try:
            requests.post(url, json={"chat_id": cid, "text": msg, "parse_mode": "Markdown"}, timeout=15)
        except Exception as e:
            print("Error Telegram:", e)

def cargar_estado():
    if os.path.exists("estado_bot.json"):
        try:
            with open("estado_bot.json", "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {"balance": 60.00, "ultimas_velas": {}, "posiciones": {}, "historial": []}

def guardar_estado(st):
    with open("estado_bot.json", "w") as f:
        json.dump(st, f, indent=2)
    if st["historial"]:
        pd.DataFrame(st["historial"]).to_csv("historial_trades.csv", index=False)

def ajustar_lote(sym, qty_t, precio):
    r = REGLAS[sym]
    qty = round(math.floor(qty_t / r["step"]) * r["step"], 6)
    return qty if (qty >= r["min_q"] and (qty * precio) >= r["min_n"]) else 0.0

def descargar_futuros_4h(sym, limite=260):
    try:
        url_b = PROTO + "/".join(["bybit.com", "v5", "market", "kline"])
        r = requests.get(url_b, params={"category": "linear", "symbol": sym, "interval": "240", "limit": min(limite, 1000)}, timeout=15)
        if r.status_code == 200:
            lista = r.json().get("result", {}).get("list", [])
            if lista:
                df = pd.DataFrame(list(reversed(lista)), columns=["ot","o","h","l","c","v","to"])[["ot","o","h","l","c","v"]].iloc[:-1].reset_index(drop=True)
                for col in ["o","h","l","c","v"]: df[col] = df[col].astype(float)
                df["ot"] = df["ot"].astype(np.int64)
                return preparar_4h(df)
    except Exception:
        pass
    try:
        url_o = PROTO + "/".join(["okx.com", "api", "v5", "market", "candles"])
        r = requests.get(url_o, params={"instId": sym.replace("USDT", "-USDT-SWAP"), "bar": "4H", "limit": 260}, timeout=15)
        if r.status_code == 200:
            lista = r.json().get("data", [])
            if lista:
                df = pd.DataFrame(list(reversed(lista))).iloc[:-1, :6].reset_index(drop=True)
                df.columns = ["ot","o","h","l","c","v"]
                for col in ["o","h","l","c","v"]: df[col] = df[col].astype(float)
                df["ot"] = df["ot"].astype(np.int64)
                return preparar_4h(df)
    except Exception:
        pass
    return pd.DataFrame()

def preparar_4h(df):
    df["dt_vet"] = pd.to_datetime(df["ot"], unit="ms", utc=True).dt.tz_convert("Etc/GMT+4")
    tr = np.maximum(df["h"]-df["l"], np.maximum(abs(df["h"]-df["c"].shift(1)), abs(df["l"]-df["c"].shift(1))))
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()
    df["ema200"] = df["c"].ewm(span=200, adjust=False).mean()
    df["don_h"] = df["h"].rolling(48).max().shift(1)
    return df.dropna().reset_index(drop=True)

def ejecutar_ciclo():
    st = cargar_estado()
    for sym in ACTIVOS:
        df = descargar_futuros_4h(sym, 260)
        if df.empty or len(df) < 10: continue
        ult_ms = int(df["ot"].iloc[-1])
        if ult_ms <= st.get("ultimas_velas", {}).get(sym, 0): continue
        vela = df.iloc[-1]
        h_vet = vela["dt_vet"].strftime("%Y-%m-%d %H:%M")
        h_tv = (vela["dt_vet"] + pd.Timedelta(hours=4)).strftime("%Y-%m-%d %H:%M")

        if sym in st["posiciones"]:
            p = st["posiciones"][sym]
            p["max_h"] = max(p["max_h"], float(vela["h"]))
            p["sl"] = round(max(p["sl"], p["max_h"] - float(vela["atr"]) * 4.0), 4)
            if float(vela["l"]) <= p["sl"]:
                xp = p["sl"]
                neto = ((xp - p["ep"]) * p["qty"]) - ((p["qty"] * p["ep"] + p["qty"] * xp) * 0.0005)
                st["balance"] = round(st["balance"] + neto, 2)
                st["historial"].append({"Activo": sym, "Dir": "LONG", "Entrada": p["tin"], "Salida": h_vet, "Motivo": "TRAIL_SL", "PyG": round(neto, 2), "Balance": st["balance"]})
                del st["posiciones"][sym]
                enviar_telegram(f"[CIERRE] *BOT 09 LONG 4H ({sym})*\nMotivo: `TRAIL_SL` | PyG: `${neto:+.2f}`\nBalance: `${st['balance']:.2f}` | VET: `{h_vet}`")

        if sym not in st["posiciones"] and st["balance"] > 10.0:
            c, atr, ema, dh = float(vela["c"]), float(vela["atr"]), float(vela["ema200"]), float(vela["don_h"])
            if c > dh and c > ema:
                dist = atr * 2.5
                if dist > 0 and (dist / c) <= 0.12:
                    sl = round(c - dist, 4)
                    qty = ajustar_lote(sym, min((st["balance"] * 0.0050) / dist, (st["balance"] * 10.0) / c), c)
                    if qty > 0:
                        st["posiciones"][sym] = {"dir": "LONG", "ep": c, "sl": sl, "max_h": float(vela["h"]), "qty": qty, "tin": h_vet}
                        enviar_telegram(f"[ENTRADA] *BOT 09 LONG 4H - {sym}*\nLado: *LONG* (`Donchian 48 + EMA200`)\nPrecio: `{c:.4f}` | SL Ini: `{sl:.4f}` (`Trail 4.0 ATR`)\nVET: `{h_vet}` | *TV 4H: `{h_tv}`*")

        st.setdefault("ultimas_velas", {})[sym] = ult_ms
    guardar_estado(st)
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
        enviar_telegram(f"[B09-LONG-4H] Prueba Shadow exitosa. Balance: `${st['balance']:.2f}`.")

if __name__ == "__main__":
    ejecutar_ciclo()
