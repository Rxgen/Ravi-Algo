"""
Ravi VWAP Entry Zone v3.4 - Python Strategy Engine
Supports:
  - Combined: Trend (ADX>=23) + Aligned Scalp (25/15):
      * [TREND]: ADX >= 23, Vol >= 1.3x, +DI > -DI, below-VWAP swing (<=40 SL, <=VWAP+30)
                 -> 60pt target + BE+2 at +25 + EMA9 Trail Exit after +35.
      * [SCALP]: Full Sorted Alignment (EMA3 > EMA9 > EMA20) + Rising EMA20 + Vol >= 1.3x
                 + ADX >= 20 (+DI > -DI), <= VWAP+25 -> Tight 15pt SL / 25pt Target.
  - Aligned Scalper (25pt Tgt / 15pt SL): Small-risk scalping leg only.
  - Trend Runner (60pt + EMA9 Trail): Pure trend leg (ADX >= min_adx, below-VWAP swing).
Includes 09:27 IST session start filter (for v3.4 modes) & daily SL lockout.
"""

import math
import pandas as pd
import numpy as np
import pytz

IST = pytz.timezone("Asia/Kolkata")

MODE_COMBINED = "Combined: Trend (ADX>=23) + Aligned Scalp (25/15)"
MODE_COMBINED_RUNNER = "Combined v3.6: Uncapped EMA9/20 Runner"
MODE_PRO_RUNNER = "Pro v3.7: Trend-Dominance + EMA20 Runner"
MODE_PURE_V40 = "Pure v4.0: Zero-ADX VWAP + EMA20 Rally Rider"
MODE_ALIGNED_SCALP = "Aligned Scalper (25pt Tgt / 15pt SL)"
MODE_TREND_RUNNER = "Trend Runner (60pt + EMA9 Trail)"
MODE_LEGACY_2PART = "2-Part (Trend 75pt / Scalp 18pt)"
V34_MODES = (MODE_COMBINED, MODE_COMBINED_RUNNER, MODE_PRO_RUNNER, MODE_PURE_V40, MODE_ALIGNED_SCALP, MODE_TREND_RUNNER)


class RaviVWAPStrategy:
    def __init__(
        self,
        mode="Signal close",
        zone_fraction=1.0,
        allow_early=True,
        body_min=0.45,
        above_min=0.60,
        wick_max=0.35,
        left=2,
        right=1,
        buffer=1.0,
        max_risk=40.0,
        near=5.0,
        exit_mode=MODE_COMBINED,
        mintick=0.05,
        cutoff_minute=924,
        entry_cutoff_minute=900,
        max_daily_trades=3,
        max_daily_sl=2,
        min_vol_ratio=1.3,
        min_adx=20.0,
        trend_min_adx=23.0,
        scalp_target=25.0,
        scalp_sl_cap=15.0,
        trend_target=60.0,
    ):
        self.mode = mode
        self.pullback_mode = mode in ("Signal then pullback", "Follow-up then pullback")
        self.zone_fraction = zone_fraction
        self.allow_early = allow_early
        self.body_min = body_min
        self.above_min = above_min
        self.wick_max = wick_max
        self.left = left
        self.right = right
        self.buffer = buffer
        self.max_risk = max_risk
        self.near = near
        self.exit_mode = exit_mode
        self.mintick = mintick
        self.cutoff_minute = cutoff_minute
        self.entry_cutoff_minute = entry_cutoff_minute
        self.max_daily_trades = max_daily_trades
        self.max_daily_sl = max_daily_sl
        self.min_vol_ratio = min_vol_ratio
        self.min_adx = min_adx
        self.trend_min_adx = trend_min_adx
        self.scalp_target = scalp_target
        self.scalp_sl_cap = scalp_sl_cap
        self.trend_target = trend_target

        # State Variables
        self.swing = None
        self.swing_time = None
        self.armed = True
        self.pending = False
        self.pending_sl = None
        self.signal_bar_idx = None
        self.order_pending = False
        self.limit_price = None
        self.active_sl = None
        self.active_target = None
        self.active_regime = "TREND"
        self.position = 0
        self.entry_price = None
        self.entry_time = None
        self.max_fav_price = None
        self.current_day = None
        self.daily_trades_count = 0
        self.daily_sl_count = 0

    def round_to_tick(self, val):
        if val is None or (isinstance(val, float) and math.isnan(val)):
            return None
        return round(round(val / self.mintick) * self.mintick, 2)

    def reset_day(self, day_str):
        self.current_day = day_str
        self.swing = None
        self.swing_time = None
        self.armed = True
        self.pending = False
        self.pending_sl = None
        self.signal_bar_idx = None
        self.order_pending = False
        self.limit_price = None
        self.active_sl = None
        self.active_target = None
        self.active_regime = "TREND"
        self.position = 0
        self.entry_price = None
        self.entry_time = None
        self.max_fav_price = None
        self.daily_trades_count = 0
        self.daily_sl_count = 0

    def calculate_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        data = df.copy()
        data["date_str"] = data["datetime"].dt.strftime("%Y-%m-%d")

        data["ema3"] = data["close"].ewm(span=3, adjust=False).mean()
        data["ema9"] = data["close"].ewm(span=9, adjust=False).mean()
        data["ema20"] = data["close"].ewm(span=20, adjust=False).mean()
        data["ema20_slope"] = data["ema20"] - data["ema20"].shift(3)

        data["hlc3"] = (data["high"] + data["low"] + data["close"]) / 3.0
        data["pv"] = data["hlc3"] * data["volume"]

        data["cum_pv"] = data.groupby("date_str")["pv"].cumsum()
        data["cum_vol"] = data.groupby("date_str")["volume"].cumsum()
        data["vwap"] = np.where(data["cum_vol"] > 0, data["cum_pv"] / data["cum_vol"], data["close"])

        # Buyer Strength: Volume Surge (relative to 10-bar rolling average)
        data["vol_sma10"] = data["volume"].rolling(10).mean()
        data["vol_ratio"] = data["volume"] / data["vol_sma10"].replace(0, np.nan)

        # Buyer Strength: Wilder ADX(14), +DI, -DI
        high, low, close = data["high"], data["low"], data["close"]
        up_move = high.diff().clip(lower=0)
        down_move = (-low.diff()).clip(lower=0)
        plus_dm = np.where(up_move > down_move, up_move, 0.0)
        minus_dm = np.where(down_move > up_move, down_move, 0.0)
        tr = pd.concat(
            [high - low, (high - close.shift()).abs(), (low - close.shift()).abs()],
            axis=1,
        ).max(axis=1)
        atr = tr.ewm(alpha=1 / 14, adjust=False).mean().replace(0, np.nan)
        data["pdi"] = 100.0 * pd.Series(plus_dm, index=data.index).ewm(alpha=1 / 14, adjust=False).mean() / atr
        data["mdi"] = 100.0 * pd.Series(minus_dm, index=data.index).ewm(alpha=1 / 14, adjust=False).mean() / atr
        dx = 100.0 * (data["pdi"] - data["mdi"]).abs() / (data["pdi"] + data["mdi"]).replace(0, np.nan)
        data["adx"] = dx.ewm(alpha=1 / 14, adjust=False).mean()

        return data

    def _clear_active_trade(self):
        self.position = 0
        self.entry_price = None
        self.active_sl = None
        self.active_target = None
        self.max_fav_price = None
        self.order_pending = False

    def _compute_target(self, planned: float, risk: float, regime: str = "TREND"):
        if self.exit_mode == "VWAP close exit":
            return None
        if self.exit_mode == "1.5R":
            return self.round_to_tick(planned + 1.5 * risk)
        if self.exit_mode in ("60pt + EMA9 Trail", MODE_TREND_RUNNER):
            return self.round_to_tick(planned + 60.0)
        if self.exit_mode in (MODE_COMBINED_RUNNER, MODE_PRO_RUNNER, MODE_PURE_V40):
            return None
        if self.exit_mode == MODE_COMBINED:
            pts = self.trend_target if regime == "TREND" else self.scalp_target
            return self.round_to_tick(planned + float(pts))
        if self.exit_mode == MODE_ALIGNED_SCALP:
            return self.round_to_tick(planned + float(self.scalp_target))
        if self.exit_mode == MODE_LEGACY_2PART:
            pts = 75.0 if regime == "TREND" else 18.0
            return self.round_to_tick(planned + float(pts))
        for pts in (25, 35, 40, 50, 60):
            if self.exit_mode == f"{pts} points":
                return self.round_to_tick(planned + float(pts))
        return self.round_to_tick(planned + 35.0)

    def _close_trade(self, events, action: str, exit_price: float, reason: str):
        pnl = round(exit_price - self.entry_price, 2)
        events["action"] = action
        events["fill"] = exit_price
        events["pnl_points"] = pnl
        events["reason"] = reason
        if pnl <= 0:
            self.daily_sl_count += 1
        self._clear_active_trade()
        return events

    def evaluate_bar(self, row, prev_row, bar_idx, all_bars: pd.DataFrame):
        events = {
            "timestamp": row["datetime"],
            "bar_idx": bar_idx,
            "open": row["open"],
            "high": row["high"],
            "low": row["low"],
            "close": row["close"],
            "volume": row["volume"],
            "vwap": self.round_to_tick(row["vwap"]),
            "ema3": self.round_to_tick(row["ema3"]),
            "ema9": self.round_to_tick(row["ema9"]),
            "ema20": self.round_to_tick(row["ema20"]),
            "reason": "No qualifying candle",
            "action": None,
            "fill": None,
            "sl": self.active_sl,
            "target": self.active_target,
            "regime": self.active_regime,
            "position": self.position,
            "swing": self.swing,
            "armed": self.armed,
            "pnl_points": 0.0,
            "daily_trades": self.daily_trades_count,
            "daily_sls": self.daily_sl_count,
        }

        # 1. Day change detection
        bar_day = row["datetime"].strftime("%Y-%m-%d")
        if self.current_day != bar_day:
            self.reset_day(bar_day)
            events["reason"] = "NEW_DAY_RESET"

        # 2. Session time checks (NSE: 09:15 to 15:30 IST; v3.4 starts entries at 09:27 IST)
        bar_time = row["datetime"].time()
        bar_minute = bar_time.hour * 60 + bar_time.minute
        entry_start_minute = 567 if self.exit_mode in V34_MODES else 555
        in_session = (bar_minute >= 555 and bar_minute <= 930)
        cutoff = (bar_minute >= self.cutoff_minute)
        valid = in_session and (not cutoff) and (row["volume"] > 0)
        entry_window_ok = valid and (bar_minute >= entry_start_minute) and (bar_minute < self.entry_cutoff_minute)

        # 3. Check Swing Lows using pivotlow(left=2, right=1)
        if bar_idx >= (self.left + self.right):
            pivot_idx = bar_idx - self.right
            p_low = all_bars.loc[pivot_idx, "low"]
            p_vwap = all_bars.loc[pivot_idx, "vwap"]
            p_day = all_bars.loc[pivot_idx, "datetime"].strftime("%Y-%m-%d")

            left_ok = all(all_bars.loc[pivot_idx - k, "low"] >= p_low for k in range(1, self.left + 1))
            right_ok = all(all_bars.loc[pivot_idx + k, "low"] > p_low for k in range(1, self.right + 1))

            swing_vwap_ok = (p_low <= p_vwap + 3.0) if self.exit_mode == MODE_PURE_V40 else (p_low < p_vwap)
            if left_ok and right_ok and p_day == bar_day and swing_vwap_ok:
                self.swing = p_low
                self.swing_time = all_bars.loc[pivot_idx, "datetime"]

        if self.swing is not None and row["low"] < self.swing:
            self.swing = None
            self.swing_time = None

        events["swing"] = self.swing

        # 4. Check active position exits
        if self.position > 0:
            self.max_fav_price = max(self.max_fav_price or self.entry_price, float(row["high"]))
            events["sl"] = self.active_sl
            events["target"] = self.active_target

            if self.active_sl is not None and row["low"] <= self.active_sl:
                return self._close_trade(events, "EXIT_SL", self.active_sl, f"SL Hit @ {self.active_sl}")

            if self.active_target is not None and row["high"] >= self.active_target:
                return self._close_trade(events, "EXIT_TARGET", self.active_target, f"Target Hit @ {self.active_target}")

            gain = self.max_fav_price - self.entry_price

            # Pure v4.0 Rally Rider: Swing Low SL protects initial dips (no premature -6pt VWAP stopout);
            # once up +25pt, hold strictly above VWAP (3m Close < VWAP); after +85pt parabolic surge, protect with EMA20.
            if self.exit_mode == MODE_PURE_V40:
                if gain >= 85.0 and row["close"] < row["ema20"]:
                    exit_price = round(float(row["close"]), 2)
                    return self._close_trade(events, "EXIT_TRAIL", exit_price, f"EMA20 Parabolic Exit (>+85) @ {exit_price}")
                if gain >= 25.0 and row["close"] < row["vwap"]:
                    exit_price = round(float(row["close"]), 2)
                    return self._close_trade(events, "EXIT_VWAP_CLOSE", exit_price, f"VWAP Close Exit @ {exit_price}")

            # Pro v3.7 EMA20 Runner Trail (BE+2 at +25, +25 lock at +45, exit on 3m Close < EMA20 after +35)
            if self.exit_mode == MODE_PRO_RUNNER:
                if gain >= 45.0:
                    lock_sl = self.round_to_tick(self.entry_price + 25.0)
                    if self.active_sl is None or lock_sl > self.active_sl:
                        self.active_sl = lock_sl
                        events["sl"] = self.active_sl
                elif gain >= 25.0:
                    be_sl = self.round_to_tick(self.entry_price + 2.0)
                    if self.active_sl is None or be_sl > self.active_sl:
                        self.active_sl = be_sl
                        events["sl"] = self.active_sl
                if gain >= 35.0 and row["close"] < row["ema20"]:
                    exit_price = round(float(row["close"]), 2)
                    return self._close_trade(events, "EXIT_TRAIL", exit_price, f"EMA20 Runner Exit @ {exit_price}")

            # v3.6 Uncapped Runner Trail (Lock +20 at +25, trail EMA9 <= +50, EMA20 > +50)
            if self.exit_mode == MODE_COMBINED_RUNNER:
                if gain >= 25.0:
                    lock_sl = self.round_to_tick(self.entry_price + 20.0)
                    if self.active_sl is None or lock_sl > self.active_sl:
                        self.active_sl = lock_sl
                        events["sl"] = self.active_sl
                    cur_gain = float(row["close"]) - self.entry_price
                    if cur_gain > 50.0 and row["close"] < row["ema20"]:
                        exit_price = round(float(row["close"]), 2)
                        return self._close_trade(events, "EXIT_TRAIL", exit_price, f"EMA20 Runner Exit @ {exit_price}")
                    if cur_gain <= 50.0 and row["close"] < row["ema9"]:
                        exit_price = round(float(row["close"]), 2)
                        return self._close_trade(events, "EXIT_TRAIL", exit_price, f"EMA9 Runner Exit @ {exit_price}")

            # Trend trailing exits (BE+2 at +25, EMA9 Trail after +35)
            is_ema9_trend = (
                self.exit_mode in ("60pt + EMA9 Trail", MODE_TREND_RUNNER)
                or (self.exit_mode == MODE_COMBINED and self.active_regime == "TREND")
            )
            if is_ema9_trend:
                if gain >= 25.0:
                    be_sl = self.round_to_tick(self.entry_price + 2.0)
                    if self.active_sl is None or be_sl > self.active_sl:
                        self.active_sl = be_sl
                        events["sl"] = self.active_sl
                if gain >= 35.0 and row["close"] < row["ema9"]:
                    exit_price = round(float(row["close"]), 2)
                    return self._close_trade(events, "EXIT_TRAIL", exit_price, f"EMA9 Trail Exit @ {exit_price}")

            # Legacy 2-Part TREND step-lock + EMA20 Trail
            if self.exit_mode == MODE_LEGACY_2PART and self.active_regime == "TREND":
                if gain >= 40.0:
                    lock_sl = self.round_to_tick(self.entry_price + 25.0)
                    if self.active_sl is None or lock_sl > self.active_sl:
                        self.active_sl = lock_sl
                        events["sl"] = self.active_sl
                elif gain >= 25.0:
                    be_sl = self.round_to_tick(self.entry_price + 2.0)
                    if self.active_sl is None or be_sl > self.active_sl:
                        self.active_sl = be_sl
                        events["sl"] = self.active_sl

                if gain >= 35.0 and row["close"] < row["ema20"]:
                    exit_price = round(float(row["close"]), 2)
                    return self._close_trade(events, "EXIT_TRAIL", exit_price, f"EMA20 Trail Exit @ {exit_price}")

            if self.exit_mode == "VWAP close exit" and row["close"] < row["vwap"]:
                exit_price = round(float(row["close"]), 2)
                return self._close_trade(events, "EXIT_VWAP_CLOSE", exit_price, f"VWAP Close Exit @ {exit_price}")

            if cutoff or (not in_session):
                exit_price = round(float(row["close"]), 2)
                return self._close_trade(events, "EXIT_SESSION", exit_price, f"15:24 Session Auto-Squareoff @ {exit_price}")

        # 5. Check pending limit orders fill or cancellation
        if self.order_pending and self.position == 0:
            if (row["low"] <= self.active_sl) or (row["close"] < row["vwap"]) or (not valid):
                events["action"] = "CANCEL"
                events["reason"] = "Pending order cancelled (SL breached or VWAP loss)"
                self.order_pending = False
                self.limit_price = None
            elif row["low"] <= self.limit_price:
                self.position = 1
                self.entry_price = self.limit_price
                self.entry_time = row["datetime"]
                self.max_fav_price = self.entry_price
                self.order_pending = False
                self.daily_trades_count += 1
                events["action"] = "FILL"
                events["fill"] = self.entry_price
                events["position"] = 1
                events["daily_trades"] = self.daily_trades_count
                events["reason"] = f"Limit filled @ {self.entry_price}"

        # 6. Re-arm mechanism
        if row["low"] <= row["ema9"] or row["close"] < row["vwap"]:
            self.armed = True
        events["armed"] = self.armed

        # 7. Candle metrics
        rng = row["high"] - row["low"]
        body = row["close"] - row["open"]
        body_ratio = (body / rng) if rng > 0 else 0.0
        wick_ratio = ((row["high"] - row["close"]) / rng) if rng > 0 else 1.0
        above = max(0.0, min(1.0, (row["close"] - max(row["open"], row["vwap"])) / body)) if body > 0 else 0.0

        ema9_gt_20 = float(row["ema9"]) > float(row["ema20"])
        sorted_ema = ema9_gt_20 if self.exit_mode == MODE_PURE_V40 else ((row["ema3"] > row["ema9"]) and (row["ema9"] > row["ema20"]))
        e20_slope_raw = row.get("ema20_slope") if hasattr(row, "get") else getattr(row, "ema20_slope", np.nan)
        ema20_rising = (e20_slope_raw is not None) and (not pd.isna(e20_slope_raw)) and (float(e20_slope_raw) > 0)

        strong = (
            (row["close"] > row["open"])
            and (row["close"] > row["vwap"])
            and (body_ratio >= self.body_min)
            and (wick_ratio <= self.wick_max)
            and (above >= self.above_min)
        )
        follow = (row["close"] > row["open"]) and (row["close"] > row["vwap"]) and (above >= self.above_min)

        candidate = False
        candidate_sl = None
        reason = "No qualifying candle"

        if self.pending and ((row["low"] <= self.pending_sl) or (row["close"] < row["vwap"]) or (not entry_window_ok)):
            self.pending = False

        # For Combined/Scalper/Pure v4.0 modes, above-VWAP sorted pullbacks don't require a prior below-VWAP swing
        needs_below_vwap_swing = self.exit_mode not in (MODE_COMBINED, MODE_ALIGNED_SCALP, MODE_PURE_V40)

        if self.pending and (bar_idx > self.signal_bar_idx) and follow and (sorted_ema or self.allow_early):
            candidate = True
            candidate_sl = self.pending_sl
            self.pending = False
        elif entry_window_ok and strong:
            reason = "SORTED" if sorted_ema else "EARLY EMA pending"
            if self.daily_trades_count >= self.max_daily_trades:
                reason = f"MAX DAILY TRADES ({self.max_daily_trades}) REACHED - LOCKED"
            elif self.daily_sl_count >= self.max_daily_sl:
                reason = f"MAX DAILY SL ({self.max_daily_sl}) REACHED - LOCKED"
            elif not self.armed:
                reason = "Same episode - not rearmed"
            elif needs_below_vwap_swing and self.swing is None:
                reason = "No confirmed below-VWAP swing"
            elif (not sorted_ema) and (not self.allow_early) and (self.exit_mode != MODE_COMBINED):
                reason = "EMA pending disabled"
            elif self.mode in ("Signal close", "Signal then pullback"):
                candidate = True
                candidate_sl = (self.swing - self.buffer) if self.swing is not None else None
            elif not self.pending and self.swing is not None:
                self.pending = True
                self.pending_sl = self.swing - self.buffer
                self.signal_bar_idx = bar_idx
                reason = "WAIT green follow-up"

        # 8. Entry Zone, Regime Classification & Risk Calculations
        if (
            candidate
            and entry_window_ok
            and (self.daily_trades_count < self.max_daily_trades)
            and (self.daily_sl_count < self.max_daily_sl)
        ):
            zone_low = math.ceil((row["vwap"] + self.mintick) / self.mintick) * self.mintick
            sl_bound = (candidate_sl + self.max_risk) if candidate_sl is not None else (row["vwap"] + 25.0)
            zone_high_bound = min(row["close"] - self.mintick, min(row["vwap"] + self.near, sl_bound))
            zone_high = math.floor(zone_high_bound / self.mintick) * self.mintick

            planned = (
                self.round_to_tick(zone_low + (zone_high - zone_low) * self.zone_fraction)
                if self.pullback_mode
                else round(float(row["close"]), 2)
            )
            dist_above_vwap = planned - float(row["vwap"])

            # Buyer Strength Check (Volume Surge + ADX/DI)
            vr_raw = row.get("vol_ratio") if hasattr(row, "get") else getattr(row, "vol_ratio", np.nan)
            adx_raw = row.get("adx") if hasattr(row, "get") else getattr(row, "adx", np.nan)
            pdi_raw = row.get("pdi") if hasattr(row, "get") else getattr(row, "pdi", np.nan)
            mdi_raw = row.get("mdi") if hasattr(row, "get") else getattr(row, "mdi", np.nan)

            vr_val = float(vr_raw) if (vr_raw is not None and not pd.isna(vr_raw)) else None
            adx_val = float(adx_raw) if (adx_raw is not None and not pd.isna(adx_raw)) else None
            pdi_val = float(pdi_raw) if (pdi_raw is not None and not pd.isna(pdi_raw)) else None
            mdi_val = float(mdi_raw) if (mdi_raw is not None and not pd.isna(mdi_raw)) else None

            trend_dom_vol_ok = (
                (self.exit_mode == MODE_PRO_RUNNER)
                and sorted_ema
                and (body_ratio >= 0.65)
                and (vr_val is not None and vr_val >= 0.85)
                and (adx_val is not None and adx_val >= 30.0)
                and (pdi_val is not None and mdi_val is not None and pdi_val >= 2.5 * max(mdi_val, 0.1))
            )
            vol_ok = (self.min_vol_ratio <= 0) or (vr_val is None) or (vr_val >= self.min_vol_ratio) or trend_dom_vol_ok
            di_ok = (pdi_val is None) or (mdi_val is None) or (pdi_val > mdi_val)
            squeeze_ignition = (
                (vr_val is not None and vr_val >= 2.0)
                and (pdi_val is not None and mdi_val is not None and pdi_val >= 32.0 and pdi_val >= 2.5 * max(mdi_val, 0.1))
                and (adx_val is not None and adx_val >= 14.0)
            )
            adx_ok = (self.min_adx <= 0) or (adx_val is None) or (adx_val >= self.min_adx and di_ok) or squeeze_ignition
            is_strong_buyers = vol_ok and adx_ok

            chosen_sl = candidate_sl
            chosen_regime = "TREND"
            entry_ok = False
            skip_msg = None

            if self.exit_mode == MODE_PURE_V40:
                # 2-EMA (9 EMA > 20 EMA, NO 3 EMA):
                # Scenario 1: VWAP Base Coil / VWAP Retest (real Swing Low <= VWAP+3, risk <= 40, <= VWAP+30)
                # Scenario 2: Non-Retest 9 EMA Pause Continuation (after 10:15, 9 EMA > VWAP, 20 EMA rising, risk 15-30)
                swing_risk = (planned - candidate_sl) if candidate_sl is not None else 999.0
                tested_ema9 = (
                    (float(row["low"]) <= float(row["ema9"]) + 4.0)
                    or (prev_row is not None and float(prev_row["low"]) <= float(prev_row["ema9"]) + 4.0)
                )
                dist_above_ema9 = planned - float(row["ema9"])

                # Strict 9 EMA > 20 EMA trap blocker (blocks single-candle traps like 10 Dec 26000 CE 09:27)
                if not ema9_gt_20:
                    skip_msg = f"SKIP v4.0 (9EMA <= 20EMA trap guard, +VWAP {dist_above_vwap:.1f})"
                # Scenario 1: VWAP Base Coil / VWAP-Touch Retest with REAL Swing Low SL (<= max_risk, default 40 pts)
                elif (
                    (self.swing is not None)
                    and (candidate_sl is not None)
                    and (candidate_sl <= float(row["vwap"]) + 3.0)
                    and (0 < swing_risk <= self.max_risk)
                    and (0 < dist_above_vwap <= 30.0)
                ):
                    chosen_regime = "TREND"
                    chosen_sl = candidate_sl
                    entry_ok = True
                # Scenario 2: Runaway Non-Retest 9 EMA Pause Continuation (after 10:15 IST, never came back to VWAP)
                elif (
                    (bar_minute >= 615)
                    and ema20_rising
                    and (float(row["ema9"]) > float(row["vwap"]))
                    and tested_ema9
                    and (float(row["close"]) > float(row["ema9"]))
                    and (0 < dist_above_ema9 <= 22.0)
                    and (dist_above_vwap > 25.0)
                ):
                    prev_low = float(prev_row["low"]) if prev_row is not None else float(row["low"])
                    raw_ema_sl = min(float(row["low"]), prev_low, float(row["ema20"])) - self.buffer
                    ema_risk = planned - raw_ema_sl
                    if ema_risk < 15.0:
                        raw_ema_sl = planned - 15.0
                    elif ema_risk > 30.0:
                        raw_ema_sl = planned - 30.0
                    chosen_regime = "TREND"
                    chosen_sl = self.round_to_tick(raw_ema_sl)
                    entry_ok = True
                else:
                    skip_msg = f"SKIP v4.0 (+VWAP {dist_above_vwap:.1f}, Risk {swing_risk:.1f}, 9>20={ema9_gt_20})"

            elif self.exit_mode in (MODE_COMBINED, MODE_COMBINED_RUNNER, MODE_PRO_RUNNER):
                # Leg A: High-ADX Trend Runner (requires below-VWAP swing, ADX >= trend_min_adx, MR <= max_risk)
                swing_risk = (planned - candidate_sl) if candidate_sl is not None else 999.0
                trend_adx_ok = (adx_val is None) or (adx_val >= self.trend_min_adx and di_ok)
                trend_swing_ok = (
                    (candidate_sl is not None)
                    and (candidate_sl < float(row["vwap"]))
                    and (0 < swing_risk <= self.max_risk)
                    and (dist_above_vwap <= 30.0)
                    and (sorted_ema or self.allow_early)
                )
                if vol_ok and trend_adx_ok and trend_swing_ok:
                    chosen_regime = "TREND"
                    chosen_sl = candidate_sl
                    entry_ok = True
                # Leg B: Aligned Small-SL Scalper (EMA3>9>20 + EMA20↑ + Vol>=1.3x + ADX>=20 + <=VWAP+25)
                elif is_strong_buyers and sorted_ema and ema20_rising and (0 < dist_above_vwap <= 25.0):
                    chosen_regime = "SCALP"
                    chosen_sl = self.round_to_tick(planned - self.scalp_sl_cap)
                    entry_ok = True
                else:
                    vr_s = f"{vr_val:.2f}x" if vr_val is not None else "n/a"
                    adx_s = f"{adx_val:.1f}" if adx_val is not None else "n/a"
                    skip_msg = f"SKIP setup (Vol {vr_s}, ADX {adx_s}, +VWAP {dist_above_vwap:.1f})"

            elif self.exit_mode == MODE_ALIGNED_SCALP:
                if is_strong_buyers and sorted_ema and ema20_rising and (0 < dist_above_vwap <= 25.0):
                    chosen_regime = "SCALP"
                    chosen_sl = self.round_to_tick(planned - self.scalp_sl_cap)
                    entry_ok = True
                else:
                    vr_s = f"{vr_val:.2f}x" if vr_val is not None else "n/a"
                    adx_s = f"{adx_val:.1f}" if adx_val is not None else "n/a"
                    skip_msg = f"SKIP scalp alignment (Vol {vr_s}, ADX {adx_s}, +VWAP {dist_above_vwap:.1f})"

            else:
                # Pure Trend Runner / Legacy modes (require below-VWAP swing + MR check)
                raw_risk = (planned - candidate_sl) if candidate_sl is not None else 999.0
                base_risk_ok = (
                    (candidate_sl is not None)
                    and (candidate_sl < float(row["vwap"]))
                    and (0 < raw_risk <= self.max_risk)
                    and (planned > float(row["vwap"]))
                    and ((not self.pullback_mode) or (zone_high >= zone_low))
                )
                if not base_risk_ok:
                    skip_msg = f"REJECT risk/SL ({raw_risk:.1f} > {self.max_risk:.0f})"
                elif self.exit_mode == MODE_LEGACY_2PART:
                    if is_strong_buyers:
                        chosen_regime = "TREND"
                        chosen_sl = max(candidate_sl, self.round_to_tick(float(row["vwap"]) - 18.0))
                        entry_ok = (chosen_sl < float(row["vwap"])) and ((planned - chosen_sl) > 0)
                    else:
                        scalp_vol_ok = (vr_val is None) or (vr_val >= 1.0)
                        tight_sl = max(candidate_sl, self.round_to_tick(planned - 15.0))
                        if dist_above_vwap <= 12.0 and scalp_vol_ok and tight_sl < float(row["vwap"]) + 2.0:
                            chosen_regime = "SCALP"
                            chosen_sl = tight_sl
                            entry_ok = True
                        else:
                            skip_msg = "SKIP weak buyers/extended"
                elif is_strong_buyers:
                    chosen_regime = "TREND"
                    chosen_sl = candidate_sl
                    entry_ok = True
                else:
                    vr_s = f"{vr_val:.2f}x" if vr_val is not None else "n/a"
                    adx_s = f"{adx_val:.1f}" if adx_val is not None else "n/a"
                    skip_msg = f"SKIP weak buyers (Vol {vr_s}, ADX {adx_s})"

            if not entry_ok:
                reason = skip_msg or "REJECT setup"
            elif self.position > 0:
                reason = "SETUP - trade already active"
            elif self.order_pending:
                reason = "SETUP - order already pending"
            else:
                base_lbl = "ENTRY SORTED" if sorted_ema else "ENTRY EARLY"
                if self.exit_mode in (MODE_COMBINED, MODE_ALIGNED_SCALP, MODE_TREND_RUNNER, MODE_LEGACY_2PART):
                    reason = f"[{chosen_regime}] {base_lbl}"
                else:
                    reason = base_lbl

            if entry_ok and (self.position == 0) and (not self.order_pending):
                self.active_regime = chosen_regime
                self.active_sl = self.round_to_tick(chosen_sl)
                self.active_target = self._compute_target(planned, planned - chosen_sl, regime=chosen_regime)
                events["regime"] = chosen_regime

                if self.pullback_mode:
                    self.limit_price = planned
                    self.order_pending = True
                    events["action"] = "BUY_LIMIT"
                    events["limit_price"] = self.limit_price
                else:
                    self.position = 1
                    self.entry_price = round(float(row["close"]), 2)
                    self.entry_time = row["datetime"]
                    self.max_fav_price = self.entry_price
                    self.daily_trades_count += 1
                    events["action"] = "BUY_MARKET"
                    events["fill"] = self.entry_price
                    events["position"] = 1
                    events["daily_trades"] = self.daily_trades_count

                self.armed = False
                events["sl"] = self.active_sl
                events["target"] = self.active_target
                events["planned"] = planned

        events["reason"] = reason
        events["position"] = self.position
        events["daily_trades"] = self.daily_trades_count
        events["daily_sls"] = self.daily_sl_count
        return events
