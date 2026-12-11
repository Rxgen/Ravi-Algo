"""
FastAPI Server & Real-Time Dashboard Backend.
Serves REST API and WebSockets for the Indian Option Algo Dashboard.
"""

import os
import json
import asyncio
import subprocess
import tempfile
from datetime import datetime
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse
from pydantic import BaseModel

from alice_client import AliceClient
from engine import TradingEngine
from report_generator import generate_html_report, generate_decision_journal_html

app = FastAPI(title="Ravi VWAP Indian Option Algo Dashboard")

alice_client = AliceClient()
engine = TradingEngine(alice_client)

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
if not os.path.exists(STATIC_DIR):
    os.makedirs(STATIC_DIR, exist_ok=True)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

@app.get("/")
def get_dashboard():
    index_file = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return {"message": "Algo Dashboard Server running. Static index.html not found."}

@app.get("/dhan-backtest")
def get_dhan_backtest_page():
    page = os.path.join(STATIC_DIR, "dhan_backtest.html")
    if os.path.exists(page):
        return FileResponse(page)
    return JSONResponse(status_code=404, content={"message": "Dhan backtest page not found."})

@app.get("/playbook")
def get_playbook_page():
    page = os.path.join(STATIC_DIR, "playbook.html")
    if os.path.exists(page):
        return FileResponse(page)
    return JSONResponse(status_code=404, content={"message": "Playbook page not found."})

@app.get("/api/dhan-backtest/data")
def get_dhan_backtest_data():
    dhan_dir = os.path.join(os.path.dirname(__file__), "data", "archive", "dhan")
    sc_path = os.path.join(dhan_dir, "dhan_3m_v36_scorecard.json")
    tr_path = os.path.join(dhan_dir, "dhan_3m_v36_trades.json")
    scorecard, trades = {}, []
    if os.path.isfile(sc_path):
        with open(sc_path, "r", encoding="utf-8") as f:
            scorecard = json.load(f)
    if os.path.isfile(tr_path):
        with open(tr_path, "r", encoding="utf-8") as f:
            trades = json.load(f)
    return {"scorecard": scorecard, "trades": trades}

@app.get("/api/status")
def get_status():
    win_rate = 0.0
    total_closed = len(engine.trades)
    if total_closed > 0:
        win_rate = round((engine.win_trades / total_closed) * 100, 1)

    return {
        "connected": alice_client.is_connected,
        "user_id": alice_client.user_id,
        "balance": alice_client.balance,
        "engine_running": engine.is_running,
        "paper_trading": engine.config["paper_trading"],
        "signal_only": bool(engine.config.get("signal_only", False)),
        "instrument_name": engine.instrument_name,
        "ltp": engine.current_ltp,
        "active_position": engine.active_position,
        "active_pending_order": engine.active_pending_order,
        "live_signal": engine.live_signal,
        "signal_seq": engine.signal_seq,
        "total_pnl": round(engine.total_pnl, 2),
        "win_rate": win_rate,
        "total_trades": total_closed,
        "win_trades": engine.win_trades,
        "loss_trades": engine.loss_trades,
        "config": engine.config
    }

class ConnectRequest(BaseModel):
    user_id: str
    api_key: str
    app_key: str = ""
    auth_code: str = ""

@app.post("/api/connect/save-keys")
def save_connect_keys(req: ConnectRequest):
    """Saves User ID, App Key, and App Secret prior to OAuth redirect callback."""
    if req.user_id.strip():
        engine.config["user_id"] = req.user_id.strip().upper()
    if req.app_key.strip():
        engine.config["app_key"] = req.app_key.strip()
    if req.api_key.strip():
        engine.config["api_key"] = req.api_key.strip()
    engine.save_config()
    return {"status": "success"}

@app.post("/api/connect")
def connect_alice(req: ConnectRequest):
    if req.auth_code.strip():
        res = alice_client.connect_with_auth_code(
            user_id=req.user_id,
            api_secret=req.api_key,
            auth_code_or_url=req.auth_code,
            app_key=req.app_key
        )
    else:
        res = alice_client.connect(user_id=req.user_id, api_key=req.api_key)

    if res.get("status") == "success":
        engine.config["user_id"] = req.user_id.strip().upper()
        engine.config["api_key"] = req.api_key.strip()
        if req.app_key.strip():
            engine.config["app_key"] = req.app_key.strip()
        if res.get("session_id"):
            engine.config["session_id"] = res["session_id"]
        engine.save_config()
        engine.resolve_instrument()
        engine.log_audit(f"Connected to Alice Blue account: {req.user_id.upper()}", "AUTH")
    return res

@app.get("/api/alice/callback")
def alice_oauth_callback(request: Request):
    """Auto-handles redirect if user sets Redirect URL to http://127.0.0.1:8000/api/alice/callback."""
    qp = {k.lower(): v for k, v in request.query_params.items()}
    auth_code = (qp.get("authcode") or qp.get("code") or "").strip()
    user_id = (qp.get("userid") or qp.get("clientid") or "").strip()
    engine.log_audit(f"OAuth callback received (params={list(request.query_params.keys())})", "AUTH")

    uid = user_id.upper() or engine.config.get("user_id", "")
    secret = engine.config.get("api_key", "")
    if not auth_code or not uid or not secret:
        return HTMLResponse(f"<h3>Missing authCode / saved App Secret.</h3><p>Params received: {list(request.query_params.keys())}</p>")
    res = alice_client.connect_with_auth_code(uid, secret, auth_code, engine.config.get("app_key", ""))
    if res.get("status") == "success":
        engine.config["session_id"] = res.get("session_id")
        engine.save_config()
        engine.resolve_instrument()
        engine.log_audit(f"Connected to Alice Blue via OAuth callback ({uid})", "AUTH")
        return HTMLResponse("<html><body style='font-family:sans-serif;background:#020617;color:#34d399;padding:40px;'><h2>Alice Blue Connected!</h2><p>You can close this tab and return to the dashboard.</p><script>setTimeout(()=>window.location.href='/',1200)</script></body></html>")
    return HTMLResponse(f"<html><body style='font-family:sans-serif;background:#020617;color:#fb7185;padding:40px;'><h2>Connection Error</h2><p>{res.get('message')}</p></body></html>")

@app.post("/api/engine/start")
def start_engine():
    return engine.start()

@app.post("/api/engine/stop")
def stop_engine():
    return engine.stop()

@app.post("/api/engine/exit")
def manual_exit():
    return engine.manual_exit_position(reason="Manual Dashboard Exit")

@app.post("/api/simulate")
def run_simulation():
    """Runs a 1-day historical simulation test."""
    return engine.run_replay_simulation()

@app.post("/api/backtest/alice")
def run_alice_backtest():
    """Fetches real Alice Blue candles and runs the strategy backtest."""
    return engine.run_alice_backtest(days_back=7)

class DynamicBacktestReq(BaseModel):
    date: str | None = None
    clear: bool = True
    include_itm: bool = True

class WeeklyBacktestReq(BaseModel):
    days: int = 5
    include_itm: bool = True

class ArchiveExpiryReq(BaseModel):
    days_back: int = 20
    strike_range: int = 400

@app.post("/api/backtest/alice-dynamic")
def run_alice_dynamic_backtest(req: DynamicBacktestReq = DynamicBacktestReq()):
    """Simulates the dynamic ATM/ITM strike selection on the latest real Alice Blue day."""
    return engine.run_alice_dynamic_day_test(target_date=req.date, clear_existing=req.clear, include_itm=req.include_itm)

@app.post("/api/backtest/alice-weekly")
def run_alice_weekly_backtest(req: WeeklyBacktestReq = WeeklyBacktestReq()):
    """Runs day-by-day dynamic backtest across the last N available real trading days."""
    return engine.run_alice_weekly_backtest(days=req.days, include_itm=req.include_itm)

@app.post("/api/archive/alice-expiry")
def archive_alice_expiry(req: ArchiveExpiryReq = ArchiveExpiryReq()):
    """Saves 1-min NIFTY Spot + active expiry ATM+/-range CE/PE candles to data/archive/."""
    return engine.archive_alice_expiry(days_back=req.days_back, strike_range=req.strike_range)

@app.get("/api/archive/list")
def list_archives():
    return {"archives": engine.list_archives()}

@app.post("/api/alerts/test")
def test_live_alert():
    """Fires a test Live Signal Banner + browser chime + optional Telegram delivery check."""
    return engine.trigger_test_alert()

@app.post("/api/trades/clear")
def clear_trades():
    engine.clear_trades()
    return {"status": "success", "message": "Trades cleared"}

class ConfigUpdate(BaseModel):
    paper_trading: bool | None = None
    signal_only: bool | None = None
    sound_alerts: bool | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    symbol: str | None = None
    strike: int | None = None
    option_type: str | None = None
    lots: int | None = None
    lot_size: int | None = None
    exit_mode: str | None = None
    entry_mode: str | None = None
    max_risk: float | None = None
    min_vol_ratio: float | None = None
    min_adx: float | None = None
    allow_early: bool | None = None
    weekend_sim_mode: bool | None = None
    max_daily_trades: int | None = None
    max_daily_sl: int | None = None
    spot_bos_filter: bool | None = None
    spot_or_breakout_filter: bool | None = None
    entry_cutoff_hm: str | None = None
    max_option_price: float | None = None

@app.post("/api/config")
def update_config(cfg: ConfigUpdate):
    for key, val in cfg.dict(exclude_unset=True).items():
        engine.config[key] = val
    engine.instrument_name = f"{engine.config['symbol']} {engine.config['strike']} {engine.config['option_type']}"
    engine.save_config()
    engine.resolve_instrument()

    if cfg.entry_mode:
        engine.strategy.mode = cfg.entry_mode
        engine.strategy.pullback_mode = cfg.entry_mode in ("Signal then pullback", "Follow-up then pullback")
    if cfg.max_risk is not None:
        engine.strategy.max_risk = float(cfg.max_risk)
    if cfg.min_vol_ratio is not None:
        engine.strategy.min_vol_ratio = float(cfg.min_vol_ratio)
    if cfg.min_adx is not None:
        engine.strategy.min_adx = float(cfg.min_adx)
    if cfg.exit_mode:
        engine.strategy.exit_mode = cfg.exit_mode
    if cfg.allow_early is not None:
        engine.strategy.allow_early = bool(cfg.allow_early)
    if cfg.max_daily_trades is not None:
        engine.strategy.max_daily_trades = int(cfg.max_daily_trades)
    if cfg.max_daily_sl is not None:
        engine.strategy.max_daily_sl = int(cfg.max_daily_sl)

    engine.log_audit("Configuration updated by user", "CONFIG")
    return {"status": "success", "config": engine.config}

@app.get("/api/trades")
def get_trades():
    return engine.trades

@app.get("/api/market-map")
def get_market_map():
    return engine.last_market_map or {}

@app.get("/api/weekly-scorecard")
def get_weekly_scorecard():
    return engine.last_weekly_scorecard or {}

@app.get("/api/live-chart")
def get_live_chart(side: str = "AUTO"):
    """Returns live 3-min option candlesticks + Ravi Algo Indicator overlays for auto-selected ATM strike."""
    return engine.get_live_indicator_chart(side=side)

@app.get("/api/report")
def get_trade_report(download: int = 0):
    html_content = generate_html_report(engine.trades, engine.config, engine.last_market_map)
    headers = {}
    if download:
        headers["Content-Disposition"] = 'attachment; filename="ravi_vwap_trade_report.html"'
    return HTMLResponse(content=html_content, headers=headers)

def _find_headless_browser() -> str | None:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None

@app.get("/api/report/decision-pdf")
def get_decision_journal_pdf():
    """Generates and downloads a clean A4 PDF detailing how the algo made every trade decision."""
    browser = _find_headless_browser()
    if not browser:
        return JSONResponse(status_code=500, content={"status": "error", "message": "Chrome/Edge not found for PDF generation."})

    reports_dir = os.path.join(os.path.dirname(__file__), "data", "reports")
    os.makedirs(reports_dir, exist_ok=True)

    dates = sorted({str(t.get("entry_time") or "")[:10] for t in engine.trades if str(t.get("entry_time") or "")[:10]})
    if len(dates) == 1:
        tag = dates[0]
    elif len(dates) > 1:
        tag = f"{dates[0]}_to_{dates[-1]}"
    else:
        tag = (engine.last_market_map or {}).get("date") or datetime.now().strftime("%Y-%m-%d")

    html_path = os.path.join(reports_dir, f"Algo_Decision_Journal_{tag}.html")
    pdf_path = os.path.join(reports_dir, f"Algo_Decision_Journal_{tag}.pdf")

    html_content = generate_decision_journal_html(engine.trades, engine.config, engine.last_market_map)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_content)

    profile_dir = os.path.join(tempfile.gettempdir(), "ravi_vwap_pdf_profile")
    os.makedirs(profile_dir, exist_ok=True)
    file_url = "file:///" + html_path.replace("\\", "/")

    try:
        subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-pdf-header-footer",
                f"--user-data-dir={profile_dir}",
                f"--print-to-pdf={pdf_path}",
                file_url,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=35,
        )
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": f"PDF render failed: {e}"})

    if not os.path.isfile(pdf_path):
        return JSONResponse(status_code=500, content={"status": "error", "message": "PDF file was not created."})

    engine.log_audit(f"Generated Algo Decision Journal PDF -> data/reports/Algo_Decision_Journal_{tag}.pdf", "SYSTEM")
    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=f"Algo_Decision_Journal_{tag}.pdf",
    )

@app.get("/api/logs")
def get_logs():
    return engine.audit_logs

connected_websockets = set()

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    connected_websockets.add(websocket)
    try:
        while True:
            status = get_status()
            await websocket.send_text(json.dumps(status))
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        connected_websockets.remove(websocket)
    except Exception:
        if websocket in connected_websockets:
            connected_websockets.remove(websocket)

if __name__ == "__main__":
    import uvicorn
    uid = engine.config.get("user_id", "")
    key = engine.config.get("api_key", "")
    sess = engine.config.get("session_id", "")
    if uid and sess:
        res = alice_client.connect_with_session(uid, key, sess)
        if res.get("status") != "success" and key:
            alice_client.connect(user_id=uid, api_key=key)
    elif uid and key:
        alice_client.connect(user_id=uid, api_key=key)
    engine.resolve_instrument()

    uvicorn.run(app, host="127.0.0.1", port=8000)
