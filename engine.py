"""
Automated Execution Engine for Ravi VWAP Strategy.
Coordinates market data polling, strategy logic, paper/live execution, and P&L tracking.
Includes Weekend Market Replay / Simulation capability.
"""

import json
import os
import time
import threading
import logging
from datetime import datetime, timedelta
import pytz
import pandas as pd
import numpy as np

from strategy import RaviVWAPStrategy
from alice_client import AliceClient
from market_map import compute_spot_market_map, evaluate_spot_entry_context, evaluate_trade_autopsy
from notifier import send_telegram_message, send_telegram_photo
from report_generator import render_signal_chart_png

IST = pytz.timezone('Asia/Kolkata')
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("Engine")

TRADES_FILE = os.path.join(os.path.dirname(__file__), "trades_history.json")
CONFIG_FILE = os.path.join(os.path.dirname(__file__), "config.json")
MARKET_MAP_FILE = os.path.join(os.path.dirname(__file__), "market_map_latest.json")
WEEKLY_FILE = os.path.join(os.path.dirname(__file__), "weekly_scorecard.json")

class TradingEngine:
    def __init__(self, alice_client: AliceClient):
        self.client = alice_client
        self.strategy = RaviVWAPStrategy()
        self.is_running = False
        self.thread = None
        self._stop_event = threading.Event()

        self.config = {
            "paper_trading": True,
            "signal_only": False,
            "sound_alerts": True,
            "telegram_bot_token": "",
            "telegram_chat_id": "",
            "symbol": "NIFTY",
            "strike": 25850,
            "option_type": "CE",
            "lot_size": 65,
            "lots": 1,
            "exit_mode": "Combined: Trend (ADX>=23) + Aligned Scalp (25/15)",
            "entry_mode": "Signal close",
            "max_risk": 40.0,
            "min_vol_ratio": 1.3,
            "min_adx": 20.0,
            "allow_early": True,
            "check_interval_seconds": 10,
            "weekend_sim_mode": False,
            "max_daily_trades": 3,
            "max_daily_sl": 2,
            "spot_bos_filter": True,
            "spot_or_breakout_filter": True,
            "entry_cutoff_hm": "13:30",
            "max_option_price": 160.0
        }
        self.load_config()

        self.instrument = None
        self.instrument_name = f"{self.config['symbol']} {self.config['strike']} {self.config['option_type']}"
        self.current_ltp = 150.0
        self.live_bars = []
        self.last_trade_volume = None

        self.active_position = None
        self.active_pending_order = None
        self.last_df = pd.DataFrame()
        self.trades = []
        self.audit_logs = []
        self.last_candle_time = None
        self.total_pnl = 0.0
        self.win_trades = 0
        self.loss_trades = 0
        self.last_market_map = {}
        self.last_weekly_scorecard = {}
        self.signal_seq = 0
        self.live_signal = {
            "state": "IDLE",
            "instrument": self.instrument_name,
            "message": "Click START ALGO to scan live 3m candles and display real-time Entry / SL / Target alerts.",
            "updated_at": datetime.now(IST).strftime("%H:%M:%S IST"),
        }
        self._last_be_notified_entry = None
        self._live_day_str = None
        self._live_day_trades = 0
        self._live_day_sls = 0
        self._live_strats = {}
        self._live_inst_cache = {}
        self._active_ckey = None
        self._active_inst = None

        self.load_trades()
        self.load_market_map()
        self.load_weekly_scorecard()
        self.resolve_instrument()

    def resolve_instrument(self):
        """Resolves active NFO option contract from NFO.csv and refreshes live LTP if connected."""
        inst, display_name, lot_sz = self.client.resolve_nfo_instrument(
            symbol=self.config.get("symbol", "NIFTY"),
            strike=self.config.get("strike", 25850),
            option_type=self.config.get("option_type", "CE"),
        )
        self.instrument = inst
        if display_name:
            self.instrument_name = display_name
        if lot_sz and lot_sz != self.config.get("lot_size"):
            self.config["lot_size"] = lot_sz
            self.save_config()

        if self.client.is_connected and self.instrument:
            info = self.client.get_scrip_info(self.instrument)
            if info and info.get("LTP"):
                try:
                    self.current_ltp = float(info["LTP"])
                except Exception:
                    pass
        return self.instrument

    def load_config(self):
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, 'r') as f:
                    saved = json.load(f)
                    self.config.update(saved)
            except Exception as e:
                logger.error(f"Error loading config: {e}")

    def save_config(self):
        try:
            with open(CONFIG_FILE, 'w') as f:
                json.dump(self.config, f, indent=2)
        except Exception as e:
            logger.error(f"Error saving config: {e}")

    def load_trades(self):
        if os.path.exists(TRADES_FILE):
            try:
                with open(TRADES_FILE, 'r') as f:
                    self.trades = json.load(f)
                    self.recompute_metrics()
            except Exception as e:
                logger.error(f"Error loading trades: {e}")

    def save_trades(self):
        try:
            with open(TRADES_FILE, 'w') as f:
                json.dump(self.trades, f, indent=2)
        except Exception as e:
            logger.error(f"Error saving trades: {e}")

    def load_market_map(self):
        if os.path.exists(MARKET_MAP_FILE):
            try:
                with open(MARKET_MAP_FILE, 'r') as f:
                    self.last_market_map = json.load(f)
            except Exception as e:
                logger.error(f"Error loading market map: {e}")

    def save_market_map(self):
        try:
            with open(MARKET_MAP_FILE, 'w') as f:
                json.dump(self.last_market_map or {}, f, indent=2)
        except Exception as e:
            logger.error(f"Error saving market map: {e}")

    def load_weekly_scorecard(self):
        if os.path.exists(WEEKLY_FILE):
            try:
                with open(WEEKLY_FILE, 'r') as f:
                    self.last_weekly_scorecard = json.load(f)
            except Exception as e:
                logger.error(f"Error loading weekly scorecard: {e}")

    def save_weekly_scorecard(self):
        try:
            with open(WEEKLY_FILE, 'w') as f:
                json.dump(self.last_weekly_scorecard or {}, f, indent=2)
        except Exception as e:
            logger.error(f"Error saving weekly scorecard: {e}")

    def recompute_metrics(self):
        self.total_pnl = sum(t.get("pnl_rupees", 0.0) for t in self.trades)
        wins = [t for t in self.trades if t.get("pnl_rupees", 0.0) > 0]
        losses = [t for t in self.trades if t.get("pnl_rupees", 0.0) < 0]
        self.win_trades = len(wins)
        self.loss_trades = len(losses)

    def log_audit(self, message: str, category: str = "INFO"):
        entry = {
            "timestamp": datetime.now(IST).strftime("%H:%M:%S"),
            "category": category,
            "message": message
        }
        self.audit_logs.insert(0, entry)
        if len(self.audit_logs) > 200:
            self.audit_logs.pop()
        logger.info(f"[{category}] {message}")

    def clear_trades(self):
        self.trades = []
        self.audit_logs = []
        self.active_position = None
        self.active_pending_order = None
        self.total_pnl = 0.0
        self.win_trades = 0
        self.loss_trades = 0
        self.last_market_map = {}
        self.last_weekly_scorecard = {}
        self.save_trades()
        self.save_market_map()
        self.save_weekly_scorecard()
        self.log_audit("Trade history and logs reset", "SYSTEM")

    def _build_strategy(self, max_daily_override: int | None = None, max_sl_override: int | None = None) -> RaviVWAPStrategy:
        return RaviVWAPStrategy(
            mode=self.config["entry_mode"],
            max_risk=float(self.config.get("max_risk", 40.0)),
            exit_mode=self.config["exit_mode"],
            allow_early=bool(self.config["allow_early"]),
            max_daily_trades=int(max_daily_override if max_daily_override is not None else self.config.get("max_daily_trades", 3)),
            max_daily_sl=int(max_sl_override if max_sl_override is not None else self.config.get("max_daily_sl", 2)),
            min_vol_ratio=float(self.config.get("min_vol_ratio", 1.3)),
            min_adx=float(self.config.get("min_adx", 20.0)),
        )

    def start(self):
        if self.is_running:
            return {"status": "info", "message": "Engine is already running"}

        self.strategy = self._build_strategy()

        self.is_running = True
        self._stop_event.clear()
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        mode_str = "PAPER TRADING" if self.config["paper_trading"] else "LIVE REAL MONEY"
        self.log_audit(f"Engine STARTED in {mode_str} mode on 3m timeframe", "SYSTEM")
        return {"status": "success", "message": f"Engine started in {mode_str} mode"}

    def stop(self):
        if not self.is_running:
            return {"status": "info", "message": "Engine is not running"}

        self.is_running = False
        self._stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)
        self.log_audit("Engine STOPPED by user", "SYSTEM")
        return {"status": "success", "message": "Engine stopped"}

    def _extract_chart_bars(self, df: pd.DataFrame, entry_time_str: str, exit_time_str: str):
        """Extracts OHLC + VWAP + EMA bars around entry and exit for visual trade reporting."""
        if df is None or df.empty:
            return []
        try:
            entry_dt = pd.to_datetime(entry_time_str)
            exit_dt = pd.to_datetime(exit_time_str)
            if entry_dt.tzinfo is None:
                entry_dt = entry_dt.tz_localize(IST)
            if exit_dt.tzinfo is None:
                exit_dt = exit_dt.tz_localize(IST)

            # Include ~25 candles (75 min) before entry and ~6 candles (18 min) after exit
            window_start = entry_dt - timedelta(minutes=75)
            window_end = exit_dt + timedelta(minutes=18)
            sub = df[(df['datetime'] >= window_start) & (df['datetime'] <= window_end)]
            if sub.empty:
                sub = df.tail(50)

            bars = []
            for _, r in sub.iterrows():
                bars.append({
                    "time": r['datetime'].strftime("%H:%M"),
                    "full_time": r['datetime'].strftime("%Y-%m-%d %H:%M:%S"),
                    "open": round(float(r['open']), 2),
                    "high": round(float(r['high']), 2),
                    "low": round(float(r['low']), 2),
                    "close": round(float(r['close']), 2),
                    "volume": int(float(r['volume'])) if 'volume' in r and pd.notna(r['volume']) else 0,
                    "vwap": round(float(r['vwap']), 2) if 'vwap' in r and pd.notna(r['vwap']) else None,
                    "ema3": round(float(r['ema3']), 2) if 'ema3' in r and pd.notna(r['ema3']) else None,
                    "ema9": round(float(r['ema9']), 2) if 'ema9' in r and pd.notna(r['ema9']) else None,
                    "ema20": round(float(r['ema20']), 2) if 'ema20' in r and pd.notna(r['ema20']) else None,
                })
            return bars
        except Exception as e:
            logger.warning(f"Failed extracting chart bars: {e}")
            return []

    def manual_exit_position(self, reason: str = "Manual User Square-Off"):
        if not self.active_position:
            return {"status": "error", "message": "No active position to close"}

        exit_price = self.current_ltp if self.current_ltp > 0 else self.active_position["entry_price"]
        pnl_pts = round(exit_price - self.active_position["entry_price"], 2)
        qty = self.active_position["quantity"]
        pnl_rupees = round(pnl_pts * qty, 2)
        exit_time_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")

        trade_record = {
            "id": len(self.trades) + 1,
            "instrument": self.instrument_name,
            "entry_time": self.active_position["entry_time"],
            "exit_time": exit_time_str,
            "entry_price": self.active_position["entry_price"],
            "exit_price": exit_price,
            "sl": self.active_position.get("sl"),
            "target": self.active_position.get("target"),
            "entry_reason": self.active_position.get("entry_reason", "ENTRY"),
            "quantity": qty,
            "pnl_points": pnl_pts,
            "pnl_rupees": pnl_rupees,
            "exit_reason": reason,
            "mode": "PAPER" if self.config["paper_trading"] else "LIVE",
            "chart_bars": self._extract_chart_bars(self.last_df, self.active_position["entry_time"], exit_time_str)
        }

        if not self.config["paper_trading"] and self.client.is_connected and self.instrument:
            self.client.place_order(self.instrument, action="SELL", price=0.0, qty=qty, order_type="MARKET")

        self.trades.insert(0, trade_record)
        self.save_trades()
        self.recompute_metrics()

        self.log_audit(f"Position CLOSED: {trade_record['exit_reason']} @ {exit_price} (P&L: ₹{pnl_rupees:+.2f})", "TRADE")
        self.active_position = None
        self.strategy.position = 0
        self.strategy.entry_price = None
        self.strategy.active_sl = None
        self.strategy.active_target = None
        return {"status": "success", "message": f"Closed position @ {exit_price}"}

    def run_replay_simulation(self):
        """Runs a synthetic 1-day market replay (09:15-15:30 IST) step-by-step."""
        self.log_audit("Starting Weekend Market Replay Simulation...", "SIMULATION")
        test_df = self._generate_full_day_session()
        return self._run_backtest_dataframe(test_df, mode_label="PAPER_REPLAY")

    def run_alice_backtest(self, days_back: int = 7):
        """Fetches real historical 1m candles from Alice Blue, resamples to 3m, and backtests."""
        if not self.client.is_connected:
            return {"status": "error", "message": "Connect your Alice Blue account first to pull real market candles."}

        self.resolve_instrument()
        if not self.instrument:
            return {"status": "error", "message": f"Could not find active NFO contract for {self.instrument_name} in NFO.csv."}

        now_ist = datetime.now(IST)
        from_dt = now_ist - timedelta(days=days_back)
        self.log_audit(f"Fetching real Alice Blue 3m candles for {self.instrument.name}...", "SIMULATION")

        real_df = self.client.get_historical_candles(self.instrument, from_dt=from_dt, to_dt=now_ist, interval="3")
        if real_df.empty:
            return {
                "status": "error",
                "message": f"Alice Blue returned no historical candles for {self.instrument.name} in the last {days_back} days."
            }

        first_day = real_df["datetime"].min().strftime("%Y-%m-%d")
        last_day = real_df["datetime"].max().strftime("%Y-%m-%d %H:%M")
        self.log_audit(f"Loaded {len(real_df)} real 3m candles ({first_day} to {last_day}) for {self.instrument.name}", "SIMULATION")
        return self._run_backtest_dataframe(real_df, mode_label="ALICE_BACKTEST", extra_info={"candles": len(real_df), "from": first_day, "to": last_day, "contract": self.instrument.name})

    def run_alice_dynamic_day_test(
        self,
        target_date: str | None = None,
        clear_existing: bool = True,
        include_itm: bool = True,
        spot_all_cache: pd.DataFrame | None = None,
    ):
        """
        Simulates the real-time dynamic ATM/ITM workflow from 09:15 to 15:30 IST on real Alice Blue data:
        Tracks NIFTY Spot bar-by-bar, selects ATM (and 1-step ITM) CE/PE strikes at that spot price,
        and enters whenever the Ravi VWAP 3m setup triggers (up to max_daily_trades).
        """
        if not self.client.is_connected:
            return {"status": "error", "message": "Connect your Alice Blue account first."}

        if spot_all_cache is not None and not spot_all_cache.empty:
            spot_all = spot_all_cache.copy()
        else:
            from pya3 import Instrument
            now_ist = datetime.now(IST)
            idx_inst = Instrument(exchange="NSE", token=26000, symbol="NIFTY", name="Nifty 50", expiry="", lot_size=1)
            spot_all = self.client.get_historical_candles(idx_inst, from_dt=now_ist - timedelta(days=25), to_dt=now_ist, interval="3", indices=True)
        if spot_all.empty:
            return {"status": "error", "message": "No NIFTY spot historical data returned by Alice Blue."}

        spot_all["day_str"] = spot_all["datetime"].dt.strftime("%Y-%m-%d")
        avail_days = sorted(spot_all["day_str"].unique())
        if target_date and target_date.strip():
            req_day = target_date.strip()
            if req_day not in avail_days:
                return {
                    "status": "error",
                    "message": f"Data for {req_day} is not yet available on Alice Blue's historical API. Currently available dates: {', '.join(avail_days)}"
                }
            chosen_day = req_day
        else:
            chosen_day = avail_days[-1]

        if clear_existing:
            self.clear_trades()

        idx_df = spot_all[spot_all["day_str"] == chosen_day].reset_index(drop=True)
        day_pos = avail_days.index(chosen_day)
        prev_df = spot_all[spot_all["day_str"] == avail_days[day_pos - 1]].reset_index(drop=True) if day_pos > 0 else None
        market_map = compute_spot_market_map(idx_df, prev_df)
        day_start = IST.localize(datetime.strptime(chosen_day, "%Y-%m-%d").replace(hour=9, minute=15))
        day_end = IST.localize(datetime.strptime(chosen_day, "%Y-%m-%d").replace(hour=15, minute=30))

        self.log_audit(f"Scanning real {chosen_day} session (09:15-15:30) | NIFTY Spot {idx_df['low'].min():.1f}-{idx_df['high'].max():.1f} | {market_map.get('regime_label', '')}", "SIMULATION")

        strikes = sorted(set(int(round(p / 50.0) * 50) for p in idx_df["close"]))
        all_strikes = sorted(set(strikes + [min(strikes) - 50, max(strikes) + 50]))

        contracts = {}
        lot_size = self.config.get("lot_size", 65)
        for stk in all_strikes:
            for opt_t in ("CE", "PE"):
                inst, disp, lsz = self.client.resolve_nfo_instrument(symbol="NIFTY", strike=stk, option_type=opt_t)
                if inst is None:
                    continue
                if lsz:
                    lot_size = lsz
                odf = self.client.get_historical_candles(inst, from_dt=day_start - timedelta(days=4), to_dt=day_end, interval="3")
                if odf.empty:
                    continue
                strat = self._build_strategy(max_daily_override=99, max_sl_override=99)
                odf = strat.calculate_indicators(odf)
                odf = odf[odf["datetime"].dt.strftime("%Y-%m-%d") == chosen_day].reset_index(drop=True)
                if odf.empty:
                    continue
                dt_map = {row["datetime"]: i for i, row in odf.iterrows()}
                contracts[(stk, opt_t)] = {"df": odf, "strat": strat, "dt_map": dt_map, "sym": disp, "tsym": inst.name}

        if not contracts:
            return {"status": "error", "message": f"No option candles returned by Alice Blue for {chosen_day}."}

        qty = lot_size * int(self.config.get("lots", 1))
        max_daily = int(self.config.get("max_daily_trades", 3))
        max_daily_sl = int(self.config.get("max_daily_sl", 2))
        use_spot_bos = bool(self.config.get("spot_bos_filter", True))
        portfolio_sls = 0
        active = None
        new_trades = []

        for spot_idx, idx_row in idx_df.iterrows():
            dt = idx_row["datetime"]
            spot = float(idx_row["close"])
            atm = int(round(spot / 50.0) * 50)
            time_hm = dt.strftime("%H:%M")

            bar_events = {}
            for key, info in contracts.items():
                b_idx = info["dt_map"].get(dt)
                if b_idx is not None:
                    odf = info["df"]
                    bar_events[key] = info["strat"].evaluate_bar(odf.iloc[b_idx], odf.iloc[b_idx - 1] if b_idx > 0 else odf.iloc[b_idx], b_idx, odf)

            if active is not None:
                akey, aentry = active
                ares = bar_events.get(akey)
                if ares and ares["action"] in ("EXIT_SL", "EXIT_TARGET", "EXIT_TRAIL", "EXIT_VWAP_CLOSE", "EXIT_SESSION"):
                    exit_price = float(ares["fill"])
                    pts = round(float(ares["pnl_points"]), 2)
                    rupees = round(pts * qty, 2)
                    exit_time_str = dt.strftime("%Y-%m-%d %H:%M:%S")
                    self.current_ltp = exit_price
                    autopsy = evaluate_trade_autopsy(
                        contracts[akey]["df"], exit_time_str, exit_price, pts, ares["reason"], aentry.get("spot_ctx")
                    )
                    record = {
                        "id": len(self.trades) + len(new_trades) + 1,
                        "instrument": aentry["sym"],
                        "entry_time": aentry["entry_time"],
                        "exit_time": exit_time_str,
                        "entry_price": aentry["fill"],
                        "exit_price": exit_price,
                        "sl": aentry["sl"],
                        "target": aentry["target"],
                        "entry_reason": f"{aentry['reason']} (Spot {aentry['spot']:.0f})",
                        "quantity": qty,
                        "pnl_points": pts,
                        "pnl_rupees": rupees,
                        "exit_reason": ares["reason"],
                        "mode": "ALICE_DYNAMIC",
                        "spot_context": aentry.get("spot_ctx"),
                        "autopsy": autopsy,
                        "chart_bars": self._extract_chart_bars(contracts[akey]["df"], aentry["entry_time"], exit_time_str),
                    }
                    new_trades.insert(0, record)
                    if pts <= 0:
                        portfolio_sls += 1
                    self.log_audit(f"[{time_hm}] EXIT {aentry['sym']} @ ₹{exit_price:.2f} | {ares['reason']} | P&L: ₹{rupees:+.2f} | {autopsy['tag']}", "TRADE")
                    active = None
            elif len(new_trades) < max_daily and portfolio_sls < max_daily_sl and time_hm <= str(self.config.get("entry_cutoff_hm") or "15:00"):
                use_or_break = bool(self.config.get("spot_or_breakout_filter", True))
                max_opt_px = float(self.config.get("max_option_price") or 0.0)
                orh_val = market_map.get("orh")
                orl_val = market_map.get("orl")
                candidates = [(atm, "CE"), (atm, "PE")]
                if include_itm:
                    candidates.extend([(atm - 50, "CE"), (atm + 50, "PE")])
                for ckey in candidates:
                    cres = bar_events.get(ckey)
                    if cres and cres["action"] in ("BUY_MARKET", "FILL"):
                        cinfo = contracts[ckey]
                        spot_ctx = evaluate_spot_entry_context(idx_df, spot_idx, ckey[1] == "CE", market_map)
                        if use_spot_bos and not spot_ctx["bos_ok"]:
                            cinfo["strat"]._clear_active_trade()
                            continue
                        if use_or_break:
                            if ckey[1] == "CE" and orh_val is not None and spot <= float(orh_val):
                                cinfo["strat"]._clear_active_trade()
                                continue
                            if ckey[1] == "PE" and orl_val is not None and spot >= float(orl_val):
                                cinfo["strat"]._clear_active_trade()
                                continue
                        fill_price = float(cres["fill"])
                        if max_opt_px > 0 and fill_price > max_opt_px:
                            cinfo["strat"]._clear_active_trade()
                            continue
                        self.current_ltp = fill_price
                        active = (ckey, {
                            "sym": cinfo["sym"],
                            "spot": spot,
                            "spot_ctx": spot_ctx,
                            "entry_time": dt.strftime("%Y-%m-%d %H:%M:%S"),
                            "fill": fill_price,
                            "sl": cres["sl"],
                            "target": cres["target"],
                            "reason": cres["reason"],
                        })
                        self.log_audit(f"[{time_hm}] NIFTY={spot:.1f} -> ENTRY {cinfo['sym']} @ ₹{fill_price:.2f} | SL ₹{cres['sl']} | Tgt ₹{cres['target']} ({cres['reason']})", "TRADE")
                        break

            # Reset any non-active contract's simulated position so it remains ready to track future bars cleanly
            for ckey, info in contracts.items():
                if active is None or ckey != active[0]:
                    if info["strat"].position > 0:
                        info["strat"]._clear_active_trade()

        for t in new_trades:
            self.trades.insert(0, t)

        self.last_market_map = market_map
        self.save_market_map()
        self.save_trades()
        self.recompute_metrics()
        sl_hits = sum(1 for t in new_trades if "SL Hit" in t["exit_reason"])
        tgt_hits = sum(1 for t in new_trades if "Target Hit" in t["exit_reason"])
        self.log_audit(f"Dynamic ATM/ITM Test Complete ({chosen_day}): {len(new_trades)} trades ({tgt_hits} Target, {sl_hits} SL) | Net P&L: ₹{self.total_pnl:+.2f}", "SYSTEM")

        day_pnl = round(sum(float(t.get("pnl_rupees") or 0) for t in new_trades), 2)
        day_pts = round(sum(float(t.get("pnl_points") or 0) for t in new_trades), 2)
        day_wins = sum(1 for t in new_trades if float(t.get("pnl_rupees") or 0) > 0)
        day_losses = sum(1 for t in new_trades if float(t.get("pnl_rupees") or 0) <= 0)

        return {
            "status": "success",
            "date": chosen_day,
            "available_dates": avail_days,
            "contracts_scanned": len(contracts),
            "new_trades_count": len(new_trades),
            "target_hits": tgt_hits,
            "sl_hits": sl_hits,
            "day_pnl": day_pnl,
            "day_pts": day_pts,
            "day_wins": day_wins,
            "day_losses": day_losses,
            "regime_label": market_map.get("regime_label", ""),
            "day_range": market_map.get("day_range", 0.0),
            "total_pnl": float(self.total_pnl),
        }

    def run_alice_weekly_backtest(self, days: int = 5, include_itm: bool = True):
        """Runs the active strategy day-by-day across the last N available real trading days."""
        if not self.client.is_connected:
            return {"status": "error", "message": "Connect your Alice Blue account first."}

        from pya3 import Instrument
        now_ist = datetime.now(IST)
        idx_inst = Instrument(exchange="NSE", token=26000, symbol="NIFTY", name="Nifty 50", expiry="", lot_size=1)
        spot_all = self.client.get_historical_candles(idx_inst, from_dt=now_ist - timedelta(days=25), to_dt=now_ist, interval="3", indices=True)
        if spot_all.empty:
            return {"status": "error", "message": "No NIFTY spot historical data returned by Alice Blue."}

        spot_all["day_str"] = spot_all["datetime"].dt.strftime("%Y-%m-%d")
        avail_days = sorted(spot_all["day_str"].unique())
        n_days = max(1, min(int(days or 5), len(avail_days)))
        target_days = avail_days[-n_days:]

        self.clear_trades()
        self.log_audit(f"Starting Weekly Day-by-Day Backtest across {len(target_days)} sessions ({target_days[0]} to {target_days[-1]})...", "SIMULATION")

        day_rows = []
        cum_pnl = 0.0
        for dstr in target_days:
            res = self.run_alice_dynamic_day_test(
                target_date=dstr,
                clear_existing=False,
                include_itm=include_itm,
                spot_all_cache=spot_all,
            )
            if res.get("status") != "success":
                continue
            dpnl = round(float(res.get("day_pnl") or 0.0), 2)
            cum_pnl = round(cum_pnl + dpnl, 2)
            wd = datetime.strptime(dstr, "%Y-%m-%d").strftime("%a")
            day_rows.append({
                "date": dstr,
                "weekday": wd,
                "regime": res.get("regime_label", "-"),
                "spot_range": round(float(res.get("day_range") or 0.0), 1),
                "trades": int(res.get("new_trades_count") or 0),
                "wins": int(res.get("day_wins") or 0),
                "losses": int(res.get("day_losses") or 0),
                "points": round(float(res.get("day_pts") or 0.0), 2),
                "pnl_rupees": dpnl,
                "cum_pnl_rupees": cum_pnl,
            })

        # Re-number combined trades chronologically (id 1..N)
        ordered_trades = sorted(self.trades, key=lambda x: (str(x.get("entry_time") or ""), int(x.get("id") or 0)))
        for idx, t in enumerate(ordered_trades, 1):
            t["id"] = idx
        self.trades = ordered_trades
        self.save_trades()
        self.recompute_metrics()

        tot_trades = len(ordered_trades)
        gross_win = sum(float(t.get("pnl_rupees") or 0) for t in ordered_trades if float(t.get("pnl_rupees") or 0) > 0)
        gross_loss = abs(sum(float(t.get("pnl_rupees") or 0) for t in ordered_trades if float(t.get("pnl_rupees") or 0) <= 0))
        pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (9.99 if gross_win > 0 else 0.0)
        eq = 0.0
        peak = 0.0
        max_dd = 0.0
        for t in ordered_trades:
            eq += float(t.get("pnl_rupees") or 0)
            peak = max(peak, eq)
            max_dd = max(max_dd, peak - eq)

        gross_pnl = round(float(self.total_pnl), 2)
        est_charges = round(tot_trades * 60.0, 2)
        net_pnl = round(gross_pnl - est_charges, 2)
        win_rate = round((self.win_trades / tot_trades * 100.0), 1) if tot_trades else 0.0

        scorecard = {
            "status": "success",
            "strategy_mode": self.config.get("exit_mode", ""),
            "spot_bos_filter": bool(self.config.get("spot_bos_filter", True)),
            "from_date": day_rows[0]["date"] if day_rows else "",
            "to_date": day_rows[-1]["date"] if day_rows else "",
            "days_count": len(day_rows),
            "days": day_rows,
            "total_trades": tot_trades,
            "wins": self.win_trades,
            "losses": self.loss_trades,
            "win_rate": win_rate,
            "profit_factor": pf,
            "gross_pnl": gross_pnl,
            "est_charges": est_charges,
            "net_pnl": net_pnl,
            "max_drawdown": round(max_dd, 2),
            "green_days": sum(1 for r in day_rows if r["pnl_rupees"] > 0),
            "red_days": sum(1 for r in day_rows if r["pnl_rupees"] < 0),
            "flat_days": sum(1 for r in day_rows if r["pnl_rupees"] == 0),
        }
        self.last_weekly_scorecard = scorecard
        self.save_weekly_scorecard()
        self.log_audit(f"Weekly Scorecard Complete ({len(day_rows)} days): {tot_trades} trades ({self.win_trades}W/{self.loss_trades}L) | Gross ₹{gross_pnl:+.2f} | Est. Net ₹{net_pnl:+.2f}", "SYSTEM")
        return scorecard

    def _run_backtest_dataframe(self, raw_df: pd.DataFrame, mode_label: str = "PAPER_REPLAY", extra_info: dict | None = None):
        """Shared bar-by-bar backtest runner for both replay and real Alice Blue candle data."""
        test_df = self.strategy.calculate_indicators(raw_df)

        sim_strategy = self._build_strategy()

        qty = self.config["lot_size"] * self.config["lots"]
        new_trades = []
        active_pos = None

        for idx in range(len(test_df)):
            row = test_df.iloc[idx]
            prev_row = test_df.iloc[idx - 1] if idx > 0 else row
            res = sim_strategy.evaluate_bar(row, prev_row, idx, test_df)

            time_str = row['datetime'].strftime("%d/%m %H:%M")
            self.current_ltp = float(row['close'])

            if res['reason'] not in ("No qualifying candle", "NEW_DAY_RESET"):
                self.log_audit(f"{time_str} | C={row['close']} | VWAP={res['vwap']} | EMA={res['ema3']}/{res['ema9']} | {res['reason']}", "STRATEGY")

            action = res.get("action")
            if action == "BUY_LIMIT":
                self.log_audit(f"[{time_str}] Buy Limit Placed @ {res['limit_price']} | SL: {res['sl']} | Target: {res['target']}", "ORDER")

            elif action in ("BUY_MARKET", "FILL"):
                fill_price = res.get("fill", row['close'])
                active_pos = {
                    "entry_time": row['datetime'].strftime("%Y-%m-%d %H:%M:%S"),
                    "entry_price": fill_price,
                    "sl": res["sl"],
                    "target": res["target"],
                    "entry_reason": res.get("reason", "ENTRY"),
                    "quantity": qty
                }
                self.log_audit(f"[{time_str}] Trade Entered Long @ ₹{fill_price} | SL: ₹{res['sl']} | Target: ₹{res['target']}", "TRADE")

            elif action in ("EXIT_SL", "EXIT_TARGET", "EXIT_TRAIL", "EXIT_VWAP_CLOSE", "EXIT_SESSION"):
                if active_pos:
                    exit_price = res.get("fill", row['close'])
                    pts = res.get("pnl_points", round(exit_price - active_pos["entry_price"], 2))
                    rupees = round(pts * qty, 2)
                    exit_time_str = row['datetime'].strftime("%Y-%m-%d %H:%M:%S")

                    record = {
                        "id": len(self.trades) + len(new_trades) + 1,
                        "instrument": self.instrument_name,
                        "entry_time": active_pos["entry_time"],
                        "exit_time": exit_time_str,
                        "entry_price": active_pos["entry_price"],
                        "exit_price": exit_price,
                        "sl": active_pos["sl"],
                        "target": active_pos["target"],
                        "entry_reason": active_pos.get("entry_reason", "ENTRY"),
                        "quantity": qty,
                        "pnl_points": pts,
                        "pnl_rupees": rupees,
                        "exit_reason": res["reason"],
                        "mode": mode_label,
                        "chart_bars": self._extract_chart_bars(test_df, active_pos["entry_time"], exit_time_str)
                    }
                    new_trades.insert(0, record)
                    self.log_audit(f"[{time_str}] Trade Exit: {res['reason']} @ ₹{exit_price} (P&L: ₹{rupees:+.2f})", "TRADE")
                    active_pos = None

        for t in new_trades:
            self.trades.insert(0, t)

        self.last_market_map = market_map
        self.save_market_map()
        self.save_trades()
        self.recompute_metrics()
        self.log_audit(f"{mode_label} complete! Generated {len(new_trades)} trades. Net P&L: ₹{self.total_pnl:+.2f}", "SYSTEM")
        out = {"status": "success", "new_trades_count": len(new_trades), "total_pnl": float(self.total_pnl)}
        if extra_info:
            out.update(extra_info)
        return out

    def _generate_full_day_session(self) -> pd.DataFrame:
        today = datetime.now(IST).date()
        start_time = datetime(today.year, today.month, today.day, 9, 15, tzinfo=IST)

        candles = []
        price = 135.0

        for i in range(125):
            t = start_time + timedelta(minutes=3 * i)
            # Morning swing low below VWAP
            if i < 15:
                o = price
                c = price - 0.45
                h = o + 0.1
                l = c - 0.2
            # Strong Expansion Candle (Breakout with 75% body & small wick)
            elif i in (18, 19):
                o = price
                c = price + 4.8
                h = c + 0.3
                l = o - 0.2
            # Pullback candle that dips into VWAP entry zone to fill limit order!
            elif i == 20:
                o = price
                c = price - 0.8
                h = o + 0.1
                l = 133.0  # Dips into zone to guarantee pullback limit fill!
            # Trending run above VWAP (hits target +25)
            elif 21 <= i < 32:
                o = price
                c = price + 3.0
                h = c + 0.4
                l = o - 0.2
            # Pullback to test EMA9 (re-arms strategy)
            elif 32 <= i < 48:
                o = price
                c = price - 1.5
                h = o + 0.2
                l = c - 0.3
            # Afternoon expansion breakout
            elif i in (55, 56):
                o = price
                c = price + 4.2
                h = c + 0.3
                l = o - 0.2
            elif i == 57:
                o = price
                c = price - 0.5
                h = o + 0.1
                l = 142.0 # Pullback fill
            # Afternoon trend run
            elif 58 <= i < 70:
                o = price
                c = price + 2.5
                h = c + 0.4
                l = o - 0.2
            # Late consolidation & 15:24 exit
            else:
                o = price
                c = price - 0.2
                h = max(o, c) + 0.3
                l = min(o, c) - 0.3

            price = c
            candles.append({
                "datetime": t,
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(c, 2),
                "volume": 2500
            })

        return pd.DataFrame(candles)

    def _run_loop(self):
        logger.info("Trading engine background loop initialized.")
        while self.is_running and not self._stop_event.is_set():
            try:
                now_ist = datetime.now(IST)
                bar_minute = now_ist.hour * 60 + now_ist.minute
                is_market_hours = (bar_minute >= 555 and bar_minute <= 930)

                if is_market_hours or self.config.get("weekend_sim_mode", False):
                    self._process_cycle(now_ist)
                else:
                    if now_ist.second == 0 and now_ist.minute % 15 == 0:
                        self.log_audit("Market is closed. Use 'REPLAY 1-DAY TEST' on dashboard to test.", "INFO")
            except Exception as e:
                logger.error(f"Error in engine cycle: {e}", exc_info=True)
                self.log_audit(f"Engine error: {str(e)}", "ERROR")

            self._stop_event.wait(self.config.get("check_interval_seconds", 10))

    def _update_live_candle_buffer(self, info: dict, now_ist: datetime):
        """Aggregates real-time get_scrip_info quotes into 3-minute OHLCV candles."""
        try:
            ltp = float(info.get("LTP") or 0)
            if ltp <= 0:
                return
            cum_vol = float(info.get("TradeVolume") or 0)
            vol_delta = max(0.0, cum_vol - self.last_trade_volume) if self.last_trade_volume is not None else 0.0
            self.last_trade_volume = cum_vol

            bucket_min = (now_ist.minute // 3) * 3
            bar_dt = now_ist.replace(minute=bucket_min, second=0, microsecond=0)

            if self.live_bars and self.live_bars[-1]["datetime"] == bar_dt:
                b = self.live_bars[-1]
                b["high"] = max(b["high"], ltp)
                b["low"] = min(b["low"], ltp)
                b["close"] = ltp
                b["volume"] += vol_delta
            else:
                self.live_bars.append({
                    "datetime": bar_dt,
                    "open": ltp,
                    "high": ltp,
                    "low": ltp,
                    "close": ltp,
                    "volume": max(vol_delta, 1.0)
                })
                if len(self.live_bars) > 250:
                    self.live_bars = self.live_bars[-250:]
        except Exception as e:
            logger.warning(f"Live candle aggregation error: {e}")

    def _make_live_strategy(self) -> RaviVWAPStrategy:
        return RaviVWAPStrategy(
            mode=self.config.get("entry_mode", "Signal close"),
            exit_mode=self.config.get("exit_mode", "Combined: Trend (ADX>=23) + Aligned Scalp (25/15)"),
            max_risk=float(self.config.get("max_risk", 40.0)),
            min_vol_ratio=float(self.config.get("min_vol_ratio", 1.3)),
            min_adx=float(self.config.get("min_adx", 20.0)),
            allow_early=bool(self.config.get("allow_early", True)),
            max_daily_trades=int(self.config.get("max_daily_trades", 3)),
            max_daily_sl=int(self.config.get("max_daily_sl", 2)),
        )

    def _process_dynamic_live_cycle(self, now_ist: datetime):
        """
        Live Dynamic ATM/ITM CE + PE + Spot 5-Bar BOS engine.
        Mirrors the verified 10-day backtester in real time, updating LTP every cycle
        and evaluating closed 3-minute candles on ATM CE/PE & ITM-1 CE/PE.
        """
        from pya3 import Instrument

        qty = int(self.config.get("lot_size", 65)) * int(self.config.get("lots", 1))
        is_signal_only = bool(self.config.get("signal_only", False))
        exec_mode = "SIGNAL" if is_signal_only else ("PAPER" if self.config["paper_trading"] else "LIVE")
        use_spot_bos = bool(self.config.get("spot_bos_filter", True))
        max_daily = int(self.config.get("max_daily_trades", 3))
        max_daily_sl = int(self.config.get("max_daily_sl", 2))

        # 1. Fast LTP refresh for any open position on every 10s cycle
        if self.active_position and self._active_inst is not None:
            info = self.client.get_scrip_info(self._active_inst)
            if info:
                try:
                    ltp = float(info.get("LTP") or info.get("ltp") or self.current_ltp)
                    if ltp > 0:
                        self.current_ltp = ltp
                        pts_now = round(ltp - float(self.active_position["entry_price"]), 2)
                        rs_now = round(pts_now * int(self.active_position["quantity"]), 2)
                        self.active_position["current_price"] = ltp
                        self.active_position["unrealized_pnl"] = rs_now
                        self.live_signal.update({
                            "state": "ACTIVE",
                            "current_ltp": round(ltp, 2),
                            "live_pnl_pts": pts_now,
                            "live_pnl_rupees": rs_now,
                            "updated_at": now_ist.strftime("%H:%M:%S IST"),
                        })
                except Exception:
                    pass

        # 2. Fetch NIFTY 50 Spot 3m candles (5 days for accurate PDH/PDL/ORH/ORL)
        idx_inst = Instrument(exchange="NSE", token=26000, symbol="NIFTY", name="Nifty 50", expiry="", lot_size=1)
        spot_all = self.client.get_historical_candles(idx_inst, from_dt=now_ist - timedelta(days=5), to_dt=now_ist, interval="3", indices=True)
        if spot_all.empty or len(spot_all) < 6:
            return

        spot_all["day_str"] = spot_all["datetime"].dt.strftime("%Y-%m-%d")
        today_str = spot_all["day_str"].iloc[-1]
        idx_df = spot_all[spot_all["day_str"] == today_str].reset_index(drop=True)
        if idx_df.empty:
            return

        # Select the latest CLOSED 3-minute bar (avoid triggering on half-formed bar)
        last_bar_dt = idx_df["datetime"].iloc[-1]
        if now_ist < last_bar_dt + timedelta(minutes=3) and len(idx_df) >= 2:
            spot_idx = len(idx_df) - 2
        else:
            spot_idx = len(idx_df) - 1

        closed_dt = idx_df["datetime"].iloc[spot_idx]
        spot_price = float(idx_df["close"].iloc[spot_idx])
        atm = int(round(spot_price / 50.0) * 50)

        # Reset daily live trackers on a new trading day
        if self._live_day_str != today_str:
            self._live_day_str = today_str
            self._live_day_trades = 0
            self._live_day_sls = 0
            self._live_strats = {}
            self._live_inst_cache = {}
            self.last_candle_time = None

        # Only run full 4-contract evaluation when a new 3-minute bar closes
        if self.last_candle_time == closed_dt:
            return
        self.last_candle_time = closed_dt

        spot_days = sorted(spot_all["day_str"].unique())
        prev_spot_df = spot_all[spot_all["day_str"] == spot_days[-2]].reset_index(drop=True) if len(spot_days) >= 2 else None
        market_map = compute_spot_market_map(idx_df, prev_spot_df)
        self.last_market_map = market_map
        self.save_market_map()

        candidates = [(atm, "CE"), (atm, "PE"), (atm - 50, "CE"), (atm + 50, "PE")]
        scan_keys = list(candidates)
        if self.active_position and self._active_ckey:
            akey = self._active_ckey
            if akey not in scan_keys:
                scan_keys.insert(0, akey)

        time_hm = closed_dt.strftime("%H:%M")

        # Helper to fetch & hydrate a contract's 3m indicators + strategy state up to closed_dt
        def _eval_contract(ckey):
            stk, opt = ckey
            cached = self._live_inst_cache.get(ckey)
            if not cached:
                inst, disp, _ = self.client.resolve_nfo_instrument("NIFTY", stk, opt)
                if not inst:
                    return None
                cached = (inst, disp or f"NIFTY {stk} {opt}")
                self._live_inst_cache[ckey] = cached
            inst, disp = cached
            cdf = self.client.get_historical_candles(inst, from_dt=now_ist - timedelta(days=4), to_dt=now_ist, interval="3")
            if cdf.empty or len(cdf) < 5:
                return None
            cdf = cdf[cdf["datetime"] <= closed_dt].reset_index(drop=True)
            if len(cdf) < 5:
                return None

            strat = self._live_strats.get(ckey)
            if strat is None:
                strat = self._make_live_strategy()
                self._live_strats[ckey] = strat
                # Warm up strategy on prior bars of today so swing pivots & re-arm state match backtester
                cdf_calc = strat.calculate_indicators(cdf)
                today_bars = cdf_calc[cdf_calc["datetime"].dt.strftime("%Y-%m-%d") == today_str]
                if len(today_bars) > 1:
                    for bi in today_bars.index[:-1]:
                        if bi > 0:
                            strat.evaluate_bar(cdf_calc.iloc[bi], cdf_calc.iloc[bi - 1], bi, cdf_calc)
                    # Clear any simulated warm-up position unless this is our real active_position
                    if not (self.active_position and self._active_ckey == ckey):
                        strat._clear_active_trade()
            else:
                cdf_calc = strat.calculate_indicators(cdf)

            bi = len(cdf_calc) - 1
            res = strat.evaluate_bar(cdf_calc.iloc[bi], cdf_calc.iloc[bi - 1], bi, cdf_calc)
            return {"inst": inst, "sym": disp, "df": cdf_calc, "strat": strat, "res": res}

        # 3. If in an active position, manage SL trail & exit on its contract
        if self.active_position and self._active_ckey:
            akey = self._active_ckey
            info = _eval_contract(akey)
            if not info:
                return
            self.last_df = info["df"]
            self.current_ltp = float(info["df"]["close"].iloc[-1])
            ares = info["res"]

            if ares.get("sl") is not None:
                prev_sl = self.active_position.get("sl")
                new_sl = ares["sl"]
                self.active_position["sl"] = new_sl
                if (
                    prev_sl is not None
                    and float(new_sl) > float(prev_sl)
                    and float(new_sl) >= float(self.active_position["entry_price"])
                    and self._last_be_notified_entry != self.active_position["entry_time"]
                ):
                    self._last_be_notified_entry = self.active_position["entry_time"]
                    self._emit_signal_alert(
                        state="ACTIVE",
                        title="SL MOVED TO BREAKEVEN+2",
                        instrument=info["sym"],
                        entry_price=self.active_position["entry_price"],
                        current_ltp=self.current_ltp,
                        sl=new_sl,
                        target=self.active_position["target"],
                        reason="Trade gained +25 pts — SL trailed to BE+2 (Risk-Free!)",
                        mode=exec_mode,
                        entry_time=self.active_position["entry_time"],
                    )

            if ares["action"] in ("EXIT_SL", "EXIT_TARGET", "EXIT_TRAIL", "EXIT_VWAP_CLOSE", "EXIT_SESSION"):
                exit_price = float(ares.get("fill", self.current_ltp))
                pnl_pts = round(float(ares.get("pnl_points", exit_price - float(self.active_position["entry_price"]))), 2)
                pnl_rupees = round(pnl_pts * int(self.active_position["quantity"]), 2)
                exit_time_str = closed_dt.strftime("%Y-%m-%d %H:%M:%S")

                autopsy = evaluate_trade_autopsy(
                    info["df"], exit_time_str, exit_price, pnl_pts, ares["reason"], self.active_position.get("spot_ctx")
                )
                trade_record = {
                    "id": len(self.trades) + 1,
                    "instrument": info["sym"],
                    "entry_time": self.active_position["entry_time"],
                    "exit_time": exit_time_str,
                    "entry_price": self.active_position["entry_price"],
                    "exit_price": exit_price,
                    "sl": self.active_position.get("sl"),
                    "target": self.active_position.get("target"),
                    "entry_reason": self.active_position.get("entry_reason", "ENTRY"),
                    "quantity": self.active_position["quantity"],
                    "pnl_points": pnl_pts,
                    "pnl_rupees": pnl_rupees,
                    "exit_reason": ares["reason"],
                    "mode": exec_mode,
                    "spot_context": self.active_position.get("spot_ctx"),
                    "autopsy": autopsy,
                    "chart_bars": self._extract_chart_bars(info["df"], self.active_position["entry_time"], exit_time_str),
                }

                if (not is_signal_only) and (not self.config["paper_trading"]) and self.client.is_connected:
                    self.client.place_order(info["inst"], action="SELL", price=0.0, qty=qty, order_type="MARKET")

                self.trades.insert(0, trade_record)
                self.save_trades()
                self.recompute_metrics()
                self._live_day_trades += 1
                if pnl_pts <= 0:
                    self._live_day_sls += 1

                self._emit_signal_alert(
                    state="EXITED",
                    title=f"EXIT SIGNAL ({ares['reason']})",
                    instrument=info["sym"],
                    entry_price=self.active_position["entry_price"],
                    current_ltp=exit_price,
                    sl=self.active_position.get("sl"),
                    target=self.active_position.get("target"),
                    reason=f"{ares['reason']} | P&L: {pnl_pts:+.2f} pts (₹{pnl_rupees:+.2f})",
                    mode=exec_mode,
                    entry_time=self.active_position["entry_time"],
                    pnl_pts=pnl_pts,
                    pnl_rupees=pnl_rupees,
                )
                self.log_audit(f"[{exec_mode}] EXIT {info['sym']} @ ₹{exit_price:.2f} | {ares['reason']} | P&L: ₹{pnl_rupees:+.2f}", "TRADE")
                self.active_position = None
                self._active_ckey = None
                self._active_inst = None
            else:
                pts_now = round(self.current_ltp - float(self.active_position["entry_price"]), 2)
                rs_now = round(pts_now * int(self.active_position["quantity"]), 2)
                self.active_position["current_price"] = self.current_ltp
                self.active_position["unrealized_pnl"] = rs_now
                self.live_signal.update({
                    "state": "ACTIVE",
                    "current_ltp": round(self.current_ltp, 2),
                    "sl": self.active_position.get("sl"),
                    "target": self.active_position.get("target"),
                    "live_pnl_pts": pts_now,
                    "live_pnl_rupees": rs_now,
                    "updated_at": now_ist.strftime("%H:%M:%S IST"),
                })
            return

        # 4. Flat: scan all 4 live ATM/ITM contracts for a Spot-BOS + ORH/ORL confirmed entry
        entry_cutoff = str(self.config.get("entry_cutoff_hm") or "15:00")
        use_or_break = bool(self.config.get("spot_or_breakout_filter", True))
        max_opt_px = float(self.config.get("max_option_price") or 0.0)
        orh_val = market_map.get("orh")
        orl_val = market_map.get("orl")

        if self._live_day_trades >= max_daily or self._live_day_sls >= max_daily_sl or time_hm > entry_cutoff:
            lock_reason = (
                f"Entry cutoff reached ({entry_cutoff} IST) — managing/flat for afternoon safety."
                if time_hm > entry_cutoff
                else f"Daily limit reached ({self._live_day_trades} trades, {self._live_day_sls} SLs) — staying flat."
            )
            self.live_signal = {
                "state": "WATCHING",
                "instrument": f"NIFTY Spot {spot_price:.1f} (ATM {atm})",
                "message": lock_reason,
                "updated_at": now_ist.strftime("%H:%M:%S IST"),
            }
            return

        entered = False
        for ckey in candidates:
            info = _eval_contract(ckey)
            if not info:
                continue
            cres = info["res"]
            if cres["action"] in ("BUY_MARKET", "FILL"):
                spot_ctx = evaluate_spot_entry_context(idx_df, spot_idx, ckey[1] == "CE", market_map)
                if use_spot_bos and not spot_ctx["bos_ok"]:
                    info["strat"]._clear_active_trade()
                    self.log_audit(f"[{time_hm}] SKIPPED TRAP {info['sym']} — Spot 5-Bar BOS not confirmed (Spot {spot_price:.1f})", "STRATEGY")
                    continue
                if use_or_break:
                    if ckey[1] == "CE" and orh_val is not None and spot_price <= float(orh_val):
                        info["strat"]._clear_active_trade()
                        self.log_audit(f"[{time_hm}] SKIPPED RANGE {info['sym']} — Spot {spot_price:.1f} <= ORH {orh_val}", "STRATEGY")
                        continue
                    if ckey[1] == "PE" and orl_val is not None and spot_price >= float(orl_val):
                        info["strat"]._clear_active_trade()
                        self.log_audit(f"[{time_hm}] SKIPPED RANGE {info['sym']} — Spot {spot_price:.1f} >= ORL {orl_val}", "STRATEGY")
                        continue

                fill_price = float(cres.get("fill", info["df"]["close"].iloc[-1]))
                if max_opt_px > 0 and fill_price > max_opt_px:
                    info["strat"]._clear_active_trade()
                    self.log_audit(f"[{time_hm}] SKIPPED HIGH-PREMIUM {info['sym']} @ ₹{fill_price:.2f} (> ₹{max_opt_px:.0f})", "STRATEGY")
                    continue
                entry_ts = closed_dt.strftime("%Y-%m-%d %H:%M:%S")
                self.instrument = info["inst"]
                self.instrument_name = info["sym"]
                self.current_ltp = fill_price
                self.last_df = info["df"]
                self._active_ckey = ckey
                self._active_inst = info["inst"]
                self.active_position = {
                    "entry_time": entry_ts,
                    "entry_price": fill_price,
                    "current_price": fill_price,
                    "sl": cres["sl"],
                    "target": cres["target"],
                    "entry_reason": f"{cres['reason']} (Spot {spot_price:.0f})",
                    "spot_ctx": spot_ctx,
                    "quantity": qty,
                    "unrealized_pnl": 0.0,
                    "mode": exec_mode,
                }
                self.active_pending_order = None

                if (not is_signal_only) and (not self.config["paper_trading"]) and self.client.is_connected:
                    self.client.place_order(info["inst"], action="BUY", price=fill_price, qty=qty, order_type="MARKET")

                self._emit_signal_alert(
                    state="ACTIVE",
                    title="BUY SIGNAL TRIGGERED",
                    instrument=info["sym"],
                    entry_price=fill_price,
                    current_ltp=fill_price,
                    sl=cres["sl"],
                    target=cres["target"],
                    reason=f"{cres['reason']} · Spot {spot_price:.0f} (BOS Confirmed)",
                    mode=exec_mode,
                    entry_time=entry_ts,
                )
                self.log_audit(f"[{exec_mode}] [{time_hm}] NIFTY={spot_price:.1f} -> ENTRY {info['sym']} @ ₹{fill_price:.2f} | SL ₹{cres['sl']} | Tgt ₹{cres['target']}", "TRADE")
                entered = True
                break

        if not entered:
            regime = market_map.get("regime_label", "LIVE")
            self.live_signal = {
                "state": "WATCHING",
                "instrument": f"NIFTY {spot_price:.1f} · ATM {atm} CE/PE",
                "message": f"[{time_hm}] Scanning {atm} CE/PE & ITM {atm-50} CE / {atm+50} PE · Regime: {regime} · Spot 5-Bar BOS Active",
                "updated_at": now_ist.strftime("%H:%M:%S IST"),
            }
            self.log_audit(f"[{time_hm}] Dynamic Scan: NIFTY={spot_price:.1f} | ATM {atm} CE/PE & ITM {atm-50}CE/{atm+50}PE | No entry", "STRATEGY")

    def _process_cycle(self, now_ist: datetime):
        if self.client.is_connected:
            self._process_dynamic_live_cycle(now_ist)
            return

        df = self._generate_simulated_candles(now_ist)

        if df.empty or len(df) < 5:
            return

        df = self.strategy.calculate_indicators(df)
        self.last_df = df
        last_row = df.iloc[-1]
        self.current_ltp = float(last_row['close'])

        if self.active_position:
            unrealized_pts = round(self.current_ltp - self.active_position["entry_price"], 2)
            self.active_position["current_price"] = self.current_ltp
            self.active_position["unrealized_pnl"] = round(unrealized_pts * self.active_position["quantity"], 2)

        latest_candle_time = last_row['datetime']
        if self.last_candle_time != latest_candle_time:
            self.last_candle_time = latest_candle_time
            bar_idx = len(df) - 1
            prev_row = df.iloc[-2] if len(df) > 1 else last_row

            result = self.strategy.evaluate_bar(last_row, prev_row, bar_idx, df)

            time_str = latest_candle_time.strftime("%H:%M")
            audit_msg = f"{time_str} | C={result['close']} | VWAP={result['vwap']} | EMA={result['ema3']}/{result['ema9']} | {result['reason']}"
            self.log_audit(audit_msg, "STRATEGY")

            action = result.get("action")
            qty = self.config["lot_size"] * self.config["lots"]
            is_signal_only = bool(self.config.get("signal_only", False))
            exec_mode = "SIGNAL" if is_signal_only else ("PAPER" if self.config["paper_trading"] else "LIVE")

            if self.active_position and result.get("sl") is not None:
                prev_sl = self.active_position.get("sl")
                new_sl = result["sl"]
                self.active_position["sl"] = new_sl
                if (
                    prev_sl is not None
                    and float(new_sl) > float(prev_sl)
                    and float(new_sl) >= float(self.active_position["entry_price"])
                    and self._last_be_notified_entry != self.active_position["entry_time"]
                ):
                    self._last_be_notified_entry = self.active_position["entry_time"]
                    self._emit_signal_alert(
                        state="ACTIVE",
                        title="SL MOVED TO BREAKEVEN+2",
                        instrument=self.instrument_name,
                        entry_price=self.active_position["entry_price"],
                        current_ltp=self.current_ltp,
                        sl=new_sl,
                        target=self.active_position["target"],
                        reason="Trade gained +25 pts — SL trailed to BE+2 (Risk-Free!)",
                        mode=exec_mode,
                        entry_time=self.active_position["entry_time"],
                    )

            if action == "BUY_LIMIT":
                self.active_pending_order = {
                    "time": latest_candle_time.strftime("%H:%M:%S"),
                    "type": "BUY_LIMIT",
                    "price": result["limit_price"],
                    "sl": result["sl"],
                    "target": result["target"],
                    "quantity": qty
                }
                self.log_audit(f"BUY LIMIT Placed @ {result['limit_price']} | SL: {result['sl']} | Target: {result['target']}", "ORDER")

            elif action in ("BUY_MARKET", "FILL"):
                fill_price = result.get("fill", self.current_ltp)
                entry_ts = latest_candle_time.strftime("%Y-%m-%d %H:%M:%S")
                self.active_position = {
                    "entry_time": entry_ts,
                    "entry_price": fill_price,
                    "current_price": fill_price,
                    "sl": result["sl"],
                    "target": result["target"],
                    "entry_reason": result.get("reason", "ENTRY"),
                    "quantity": qty,
                    "unrealized_pnl": 0.0,
                    "mode": exec_mode
                }
                self.active_pending_order = None

                if (not is_signal_only) and (not self.config["paper_trading"]) and self.client.is_connected and self.instrument:
                    self.client.place_order(self.instrument, action="BUY", price=fill_price, qty=qty, order_type="MARKET")

                self._emit_signal_alert(
                    state="ACTIVE",
                    title="BUY SIGNAL TRIGGERED",
                    instrument=self.instrument_name,
                    entry_price=fill_price,
                    current_ltp=fill_price,
                    sl=result["sl"],
                    target=result["target"],
                    reason=result.get("reason", "ENTRY"),
                    mode=exec_mode,
                    entry_time=entry_ts,
                )
                self.log_audit(f"[{exec_mode}] POSITION OPENED: Long {qty} @ ₹{fill_price} | SL: ₹{result['sl']} | Target: ₹{result['target']}", "TRADE")

            elif action == "CANCEL":
                self.active_pending_order = None
                self.log_audit("Pending Buy Limit Order CANCELLED", "ORDER")

            elif action in ("EXIT_SL", "EXIT_TARGET", "EXIT_TRAIL", "EXIT_VWAP_CLOSE", "EXIT_SESSION"):
                if self.active_position:
                    exit_price = result.get("fill", self.current_ltp)
                    pnl_pts = result.get("pnl_points", round(exit_price - self.active_position["entry_price"], 2))
                    pnl_rupees = round(pnl_pts * self.active_position["quantity"], 2)
                    exit_time_str = latest_candle_time.strftime("%Y-%m-%d %H:%M:%S")

                    trade_record = {
                        "id": len(self.trades) + 1,
                        "instrument": self.instrument_name,
                        "entry_time": self.active_position["entry_time"],
                        "exit_time": exit_time_str,
                        "entry_price": self.active_position["entry_price"],
                        "exit_price": exit_price,
                        "sl": self.active_position.get("sl"),
                        "target": self.active_position.get("target"),
                        "entry_reason": self.active_position.get("entry_reason", "ENTRY"),
                        "quantity": self.active_position["quantity"],
                        "pnl_points": pnl_pts,
                        "pnl_rupees": pnl_rupees,
                        "exit_reason": result["reason"],
                        "mode": exec_mode,
                        "chart_bars": self._extract_chart_bars(df, self.active_position["entry_time"], exit_time_str)
                    }

                    if (not is_signal_only) and (not self.config["paper_trading"]) and self.client.is_connected and self.instrument:
                        self.client.place_order(self.instrument, action="SELL", price=0.0, qty=qty, order_type="MARKET")

                    self.trades.insert(0, trade_record)
                    self.save_trades()
                    self.recompute_metrics()

                    self._emit_signal_alert(
                        state="EXITED",
                        title=f"EXIT SIGNAL ({result['reason']})",
                        instrument=self.instrument_name,
                        entry_price=self.active_position["entry_price"],
                        current_ltp=exit_price,
                        sl=self.active_position.get("sl"),
                        target=self.active_position.get("target"),
                        reason=f"{result['reason']} | P&L: {pnl_pts:+.2f} pts (₹{pnl_rupees:+.2f})",
                        mode=exec_mode,
                        entry_time=self.active_position["entry_time"],
                        pnl_pts=pnl_pts,
                        pnl_rupees=pnl_rupees,
                    )
                    self.log_audit(f"[{exec_mode}] TRADE CLOSED: {result['reason']} @ ₹{exit_price} | P&L: ₹{pnl_rupees:+.2f}", "TRADE")
                    self.active_position = None
            else:
                if self.active_position:
                    ap = self.active_position
                    pts_now = round(self.current_ltp - float(ap["entry_price"]), 2)
                    self.live_signal.update({
                        "state": "ACTIVE",
                        "current_ltp": round(self.current_ltp, 2),
                        "sl": ap.get("sl"),
                        "target": ap.get("target"),
                        "live_pnl_pts": pts_now,
                        "live_pnl_rupees": round(pts_now * int(ap["quantity"]), 2),
                        "updated_at": now_ist.strftime("%H:%M:%S IST"),
                    })
                else:
                    self.live_signal = {
                        "state": "WATCHING",
                        "instrument": self.instrument_name,
                        "current_ltp": round(self.current_ltp, 2),
                        "vwap": result.get("vwap"),
                        "message": f"Watching {self.instrument_name} (LTP ₹{self.current_ltp:.2f} | VWAP ₹{result.get('vwap')}) — {result.get('reason')}",
                        "updated_at": now_ist.strftime("%H:%M:%S IST"),
                    }

    def _emit_signal_alert(
        self,
        state: str,
        title: str,
        instrument: str,
        entry_price: float,
        current_ltp: float,
        sl: float | None,
        target: float | None,
        reason: str,
        mode: str = "SIGNAL",
        entry_time: str = "",
        pnl_pts: float | None = None,
        pnl_rupees: float | None = None,
        sync_telegram: bool = False,
        chart_bars: list | None = None,
    ) -> dict:
        self.signal_seq += 1
        now_str = datetime.now(IST).strftime("%H:%M:%S IST")
        qty = int(self.config.get("lot_size", 65)) * int(self.config.get("lots", 1))
        live_pts = pnl_pts if pnl_pts is not None else round(float(current_ltp) - float(entry_price), 2)
        live_rs = pnl_rupees if pnl_rupees is not None else round(live_pts * qty, 2)

        self.live_signal = {
            "seq": self.signal_seq,
            "state": state,
            "title": title,
            "mode": mode,
            "instrument": instrument,
            "entry_price": round(float(entry_price), 2),
            "current_ltp": round(float(current_ltp), 2),
            "sl": round(float(sl), 2) if sl is not None else None,
            "target": round(float(target), 2) if target is not None else None,
            "live_pnl_pts": round(float(live_pts), 2),
            "live_pnl_rupees": round(float(live_rs), 2),
            "reason": str(reason),
            "entry_time": entry_time or now_str,
            "updated_at": now_str,
            "message": f"{title}: {instrument} @ ₹{float(entry_price):.2f} | SL ₹{sl} | Target ₹{target}",
        }

        ep_f = float(entry_price)
        ltp_f = float(current_ltp)
        sl_str = f"₹{float(sl):.2f}" if sl is not None else "—"
        tgt_str = f"₹{float(target):.2f}" if target is not None else "EMA 9 Trail"
        risk_pts = round(ep_f - float(sl), 1) if sl is not None else None
        rew_pts = round(float(target) - ep_f, 1) if target is not None else None
        sl_extra = f" (-{risk_pts:.1f} pt)" if (risk_pts is not None and risk_pts > 0) else ""
        tgt_extra = f" (+{rew_pts:.1f} pt)" if (rew_pts is not None and rew_pts > 0) else ""
        rr_txt = f" · R:R 1:{(rew_pts / risk_pts):.2f}" if (risk_pts and rew_pts and risk_pts > 0 and rew_pts > 0) else ""
        pnl_sign = "+" if live_rs >= 0 else "-"
        pnl_icon = "🟢" if live_rs >= 0 else "🔴"

        if state == "ACTIVE" and "BREAKEVEN" in title.upper():
            hdr_icon = "🛡️"
        elif state == "ACTIVE":
            hdr_icon = "🚀"
        elif state == "EXITED":
            hdr_icon = "✅" if live_rs >= 0 else "🛑"
        else:
            hdr_icon = "📡"

        tg_text = (
            f"{hdr_icon} <b>{title}</b>  <code>[{mode}]</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>{instrument}</b>\n\n"
            f"🎯 <b>Entry:</b>  <code>₹{ep_f:.2f}</code>\n"
            f"📈 <b>LTP:</b>    <code>₹{ltp_f:.2f}</code>\n"
            f"🛑 <b>SL:</b>     <code>{sl_str}</code>{sl_extra}\n"
            f"🏁 <b>Target:</b> <code>{tgt_str}</code>{tgt_extra}{rr_txt}\n\n"
            f"{pnl_icon} <b>P&amp;L:</b>    <code>{live_pts:+.2f} pts ({pnl_sign}₹{abs(live_rs):,.2f})</code>\n"
            f"🧠 <b>Setup:</b>  {reason}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🕒 <i>{now_str} · Ravi VWAP v3.4</i>"
        )
        token = self.config.get("telegram_bot_token", "")
        chat_id = self.config.get("telegram_chat_id", "")

        # Auto-extract last 35 bars from self.last_df when live chart_bars weren't passed explicitly
        snap_bars = chart_bars
        if not snap_bars and self.last_df is not None and not self.last_df.empty:
            try:
                sub = self.last_df.tail(35)
                snap_bars = [
                    {
                        "time": r["datetime"].strftime("%H:%M"),
                        "open": round(float(r["open"]), 2),
                        "high": round(float(r["high"]), 2),
                        "low": round(float(r["low"]), 2),
                        "close": round(float(r["close"]), 2),
                        "volume": int(float(r["volume"] or 0)),
                        "vwap": round(float(r["vwap"]), 2) if pd.notna(r.get("vwap")) else None,
                        "ema3": round(float(r["ema3"]), 2) if pd.notna(r.get("ema3")) else None,
                        "ema9": round(float(r["ema9"]), 2) if pd.notna(r.get("ema9")) else None,
                        "ema20": round(float(r["ema20"]), 2) if pd.notna(r.get("ema20")) else None,
                    }
                    for _, r in sub.iterrows()
                ]
            except Exception:
                snap_bars = None

        def _deliver():
            if snap_bars:
                png_path = os.path.join(os.path.dirname(__file__), "data", "reports", "tg_signal_latest.png")
                ok = render_signal_chart_png(
                    bars=snap_bars,
                    instrument=instrument,
                    entry_price=ep_f,
                    sl=sl,
                    target=target,
                    entry_time=entry_time or now_str,
                    title=title,
                    subtitle=f"{reason} · {now_str}",
                    out_png_path=png_path,
                    exit_price=ltp_f,
                    exit_time=now_str if state == "EXITED" else "",
                    pnl_points=float(live_pts),
                )
                if ok:
                    return send_telegram_photo(token, chat_id, png_path, tg_text)
            return send_telegram_message(token, chat_id, tg_text)

        if sync_telegram:
            return _deliver()
        if token and chat_id:
            threading.Thread(target=_deliver, daemon=True).start()
            return {"status": "queued", "message": "Telegram chart alert queued"}
        return {"status": "skipped", "message": "Telegram not configured"}

    def trigger_test_alert(self) -> dict:
        """Fires a sample Live Signal Banner + browser chime + live Telegram Chart Snapshot."""
        sample_bars = None
        inst = self.instrument_name or "NIFTY 8th DEC 26000 CE"
        ep, ltp, sl, tgt = 61.15, 95.80, 34.75, None
        et = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
        reason = "VWAP Breakout + Sorted EMAs + Swing Low SL Marked (Chart Preview)"

        # Use a real trade's candlesticks from history if available for an authentic visual preview
        for t in self.trades:
            if t.get("chart_bars"):
                sample_bars = t["chart_bars"]
                inst = t.get("instrument") or inst
                ep = float(t.get("entry_price") or ep)
                ltp = float(t.get("exit_price") or ltp)
                sl = t.get("sl")
                tgt = t.get("target")
                et = str(t.get("entry_time") or et)
                reason = str(t.get("entry_reason") or reason)
                break

        tg_res = self._emit_signal_alert(
            state="ACTIVE",
            title="BUY SETUP CHART ALERT",
            instrument=inst,
            entry_price=ep,
            current_ltp=ltp,
            sl=sl,
            target=tgt,
            reason=reason,
            mode="SIGNAL" if self.config.get("signal_only") else ("PAPER" if self.config.get("paper_trading") else "LIVE"),
            entry_time=et,
            sync_telegram=True,
            chart_bars=sample_bars,
        )
        self.log_audit(f"Test Live Signal Chart Alert triggered (Telegram: {tg_res.get('status')})", "SYSTEM")
        return {
            "status": "success",
            "live_signal": self.live_signal,
            "telegram": tg_res,
        }

    def _generate_simulated_candles(self, now_ist: datetime) -> pd.DataFrame:
        today_915 = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
        times = [today_915 + timedelta(minutes=3 * i) for i in range(25)]

        data = []
        price = 150.0
        for t in times:
            change = (hash(str(t)) % 21 - 10) * 0.35
            o = round(price, 2)
            c = round(price + change, 2)
            h = round(max(o, c) + abs(change) * 0.4 + 0.3, 2)
            l = round(min(o, c) - abs(change) * 0.4 - 0.2, 2)
            v = 1500 + abs(int(change * 200))
            data.append({"datetime": t, "open": o, "high": h, "low": l, "close": c, "volume": v})
            price = c

        return pd.DataFrame(data)

    def archive_alice_expiry(self, days_back: int = 20, strike_range: int = 400):
        """
        Archives 1-minute NIFTY 50 Spot + active expiry CE/PE strikes (ATM +/- strike_range)
        from Alice Blue into data/archive/alice_<expiry>/ so data is preserved permanently
        even after weekly expiry removes tokens from Alice Blue.
        """
        if not self.client.is_connected:
            return {"status": "error", "message": "Connect your Alice Blue account first."}

        from pya3 import Instrument
        now_ist = datetime.now(IST)
        from_dt = now_ist - timedelta(days=int(days_back or 20))

        idx_inst = Instrument(exchange="NSE", token=26000, symbol="NIFTY", name="Nifty 50", expiry="", lot_size=1)
        spot_1m = self.client.get_historical_candles(idx_inst, from_dt=from_dt, to_dt=now_ist, interval="1", indices=True)
        if spot_1m.empty:
            return {"status": "error", "message": "No NIFTY 50 Spot 1-min candles returned by Alice Blue."}

        latest_spot = float(spot_1m["close"].iloc[-1])
        spot_min = float(spot_1m["low"].min())
        spot_max = float(spot_1m["high"].max())
        center = int(round(latest_spot / 50.0) * 50)
        lo_strike = int(round(min(spot_min, center - strike_range) / 50.0) * 50)
        hi_strike = int(round(max(spot_max, center + strike_range) / 50.0) * 50)
        # Keep archive fast & focused (max ~21 strikes around spot range)
        lo_strike = max(lo_strike, center - max(strike_range, 500))
        hi_strike = min(hi_strike, center + max(strike_range, 500))

        # Resolve nearest active expiry date from ATM CE
        atm_inst, _, _ = self.client.resolve_nfo_instrument("NIFTY", center, "CE")
        expiry_tag = str(getattr(atm_inst, "expiry", "") or now_ist.strftime("%Y-%m-%d"))

        archive_root = os.path.join(os.path.dirname(__file__), "data", "archive")
        out_dir = os.path.join(archive_root, f"alice_{expiry_tag}")
        os.makedirs(out_dir, exist_ok=True)

        spot_path = os.path.join(out_dir, "NIFTY50_SPOT_1m.csv")
        spot_1m.to_csv(spot_path, index=False)

        avail_days = sorted(spot_1m["datetime"].dt.strftime("%Y-%m-%d").unique().tolist())
        saved_files = ["NIFTY50_SPOT_1m.csv"]
        total_rows = int(len(spot_1m))
        strikes_saved = []

        self.log_audit(f"Archiving Alice Blue expiry {expiry_tag} ({lo_strike}..{hi_strike} CE/PE)...", "SYSTEM")

        for stk in range(lo_strike, hi_strike + 50, 50):
            stk_ok = False
            for opt in ("CE", "PE"):
                inst, _, _ = self.client.resolve_nfo_instrument("NIFTY", stk, opt, expiry_date=expiry_tag)
                if not inst:
                    continue
                df_1m = self.client.get_historical_candles(inst, from_dt=from_dt, to_dt=now_ist, interval="1", indices=False)
                if df_1m.empty:
                    continue
                fname = f"NIFTY_{stk}_{opt}_1m.csv"
                df_1m.to_csv(os.path.join(out_dir, fname), index=False)
                saved_files.append(fname)
                total_rows += int(len(df_1m))
                stk_ok = True
            if stk_ok:
                strikes_saved.append(stk)

        manifest = {
            "source": "alice_blue",
            "expiry": expiry_tag,
            "archived_at": now_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
            "folder": out_dir,
            "spot_range": [round(spot_min, 2), round(spot_max, 2)],
            "latest_spot": round(latest_spot, 2),
            "days_covered": avail_days,
            "days_count": len(avail_days),
            "strikes_saved": strikes_saved,
            "files_count": len(saved_files),
            "total_1m_candles": total_rows,
            "files": saved_files,
        }
        with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)

        self.log_audit(
            f"Archived {len(saved_files)} CSVs ({total_rows:,} 1m candles, {len(avail_days)} days) -> data/archive/alice_{expiry_tag}",
            "SYSTEM",
        )
        return {"status": "success", **manifest}

    def list_archives(self):
        archive_root = os.path.join(os.path.dirname(__file__), "data", "archive")
        if not os.path.isdir(archive_root):
            return []
        items = []
        for name in sorted(os.listdir(archive_root), reverse=True):
            mpath = os.path.join(archive_root, name, "manifest.json")
            if os.path.isfile(mpath):
                try:
                    with open(mpath, "r", encoding="utf-8") as f:
                        items.append(json.load(f))
                except Exception:
                    pass
        return items

    def get_live_indicator_chart(self, side: str = "AUTO") -> dict:
        """
        Returns live 3-minute candlesticks + VWAP + EMA 3/9/20 + live Entry/SL/Target overlays
        for the auto-selected ATM option strike (or active trade contract) so the dashboard
        chart acts as a real-time Ravi Algo Indicator.
        """
        from pya3 import Instrument

        side_u = (side or "AUTO").strip().upper()
        now_ist = datetime.now(IST)

        if not self.client.is_connected:
            return {"status": "error", "message": "Connect Alice Blue to view the live indicator chart."}

        # Determine NIFTY 50 Spot & live ATM strike
        idx_inst = Instrument(exchange="NSE", token=26000, symbol="NIFTY", name="Nifty 50", expiry="", lot_size=1)
        spot_df = self.client.get_historical_candles(idx_inst, from_dt=now_ist - timedelta(days=7), to_dt=now_ist, interval="3", indices=True)
        spot_price = float(spot_df["close"].iloc[-1]) if not spot_df.empty else float(self.config.get("strike", 25800))
        atm = int(round(spot_price / 50.0) * 50)

        chosen_inst = None
        chosen_name = None
        active_pos = self.active_position

        # If AUTO and there is an active live trade/signal, lock chart onto that exact contract
        if side_u == "AUTO" and active_pos and self._active_inst is not None:
            chosen_inst = self._active_inst
            chosen_name = self.instrument_name
        else:
            opt_choice = "PE" if side_u == "PE" else "CE"
            if side_u == "AUTO" and not spot_df.empty and len(spot_df) >= 2:
                # Auto-pick stronger side based on Spot intraday direction (close vs day open)
                today_s = spot_df["datetime"].dt.strftime("%Y-%m-%d").iloc[-1]
                tday_spot = spot_df[spot_df["datetime"].dt.strftime("%Y-%m-%d") == today_s]
                if not tday_spot.empty:
                    opt_choice = "CE" if float(tday_spot["close"].iloc[-1]) >= float(tday_spot["open"].iloc[0]) else "PE"
            inst, disp, _ = self.client.resolve_nfo_instrument("NIFTY", atm, opt_choice)
            chosen_inst = inst
            chosen_name = disp or f"NIFTY {atm} {opt_choice}"

        if not chosen_inst:
            return {"status": "error", "message": f"Could not resolve active NIFTY {atm} option contract."}

        df = self.client.get_historical_candles(chosen_inst, from_dt=now_ist - timedelta(days=7), to_dt=now_ist, interval="3")
        if df.empty:
            return {"status": "error", "message": f"No live 3-min candles returned for {chosen_name} (if after midnight, re-login to Alice Blue before 09:15 IST)."}

        strat = self._make_live_strategy()
        df = strat.calculate_indicators(df)
        latest_day = df["datetime"].dt.strftime("%Y-%m-%d").iloc[-1]
        day_df = df[df["datetime"].dt.strftime("%Y-%m-%d") == latest_day].tail(75).reset_index(drop=True)
        if day_df.empty:
            day_df = df.tail(65).reset_index(drop=True)

        # Refresh live LTP if available
        ltp = float(day_df["close"].iloc[-1])
        info = self.client.get_scrip_info(chosen_inst)
        if info:
            try:
                live_p = float(info.get("LTP") or info.get("ltp") or 0)
                if live_p > 0:
                    ltp = live_p
            except Exception:
                pass

        bars = []
        for _, r in day_df.iterrows():
            bars.append({
                "time": r["datetime"].strftime("%H:%M"),
                "open": round(float(r["open"]), 2),
                "high": round(float(r["high"]), 2),
                "low": round(float(r["low"]), 2),
                "close": round(float(r["close"]), 2),
                "volume": int(float(r["volume"] or 0)),
                "vwap": round(float(r["vwap"]), 2) if pd.notna(r.get("vwap")) else None,
                "ema3": round(float(r["ema3"]), 2) if pd.notna(r.get("ema3")) else None,
                "ema9": round(float(r["ema9"]), 2) if pd.notna(r.get("ema9")) else None,
                "ema20": round(float(r["ema20"]), 2) if pd.notna(r.get("ema20")) else None,
            })

        # Determine if active position or latest live signal matches this chart
        has_active = bool(active_pos and (side_u == "AUTO" or chosen_name == self.instrument_name))
        entry_price = float(active_pos["entry_price"]) if has_active else None
        sl = float(active_pos["sl"]) if (has_active and active_pos.get("sl") is not None) else None
        target = float(active_pos["target"]) if (has_active and active_pos.get("target") is not None) else None
        entry_time = str(active_pos.get("entry_time") or "") if has_active else ""
        entry_reason = str(active_pos.get("entry_reason") or "") if has_active else ""
        state = "ACTIVE" if has_active else "WATCHING"

        # If no real active_position, also reflect an active test signal when user clicked TEST ALERT
        if not has_active and self.live_signal.get("state") == "ACTIVE" and self.live_signal.get("entry_price") is not None:
            if side_u == "AUTO" and str(self.live_signal.get("instrument", "")) == str(chosen_name):
                entry_price = float(self.live_signal["entry_price"])
                sl = self.live_signal.get("sl")
                target = self.live_signal.get("target")
                entry_time = str(self.live_signal.get("entry_time") or "")
                entry_reason = str(self.live_signal.get("reason") or "")
                state = "ACTIVE"

        last_vwap = bars[-1]["vwap"] if bars else None
        return {
            "status": "success",
            "is_live": True,
            "side": side_u,
            "state": state,
            "instrument": chosen_name,
            "spot_price": round(spot_price, 2),
            "atm_strike": atm,
            "session_date": latest_day,
            "ltp": round(ltp, 2),
            "vwap": last_vwap,
            "entry_price": entry_price,
            "exit_price": None,
            "sl": sl,
            "target": target,
            "entry_time": entry_time,
            "exit_time": "",
            "entry_reason": entry_reason,
            "updated_at": now_ist.strftime("%H:%M:%S IST"),
            "chart_bars": bars,
        }
