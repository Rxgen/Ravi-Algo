"""
Ravi VWAP Entry Zone v3.3 - Python Strategy Engine
2-Part Adaptive Strategy:
  - Part 1 [TREND]: High Buyer Strength (Vol >= 1.3x, ADX >= 20, +DI > -DI)
      -> Tight VWAP-anchored SL, Step-Lock (+25 at +40, BE+2 at +25), EMA 20 Trail, 75 pt target.
  - Part 2 [SCALP]: Sideways / Moderate market near VWAP support (<= 12 pts above VWAP, Vol >= 1.0x)
      -> Tight 15 pt max SL, quick 18 pt target.
"""

import math
import pandas as pd
import numpy as np
import pytz

IST = pytz.timezone('Asia/Kolkata')


class RaviVWAPStrategy:
    def __init__(
        self,
        mode="Signal close",
        zone_fraction=1.0,
        allow_early=True,
        body_min=0.60,
        above_min=0.50,
        wick_max=0.25,
        left=2,
        right=1,
        buffer=0.0,
        max_risk=40.0,
        near=5.0,
        exit_mode="2-Part (Trend 75pt / Scalp 18pt)",
        mintick=0.05,
        cutoff_minute=924,
        entry_cutoff_minute=900,
        max_daily_trades=3,
        min_vol_ratio=1.3,
        min_adx=20.0,
        scalp_target=18.0,
        scalp_sl_cap=15.0,
        trend_target=75.0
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
        self.min_vol_ratio = min_vol_ratio
        self.min_adx = min_adx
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

    def calculate_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        data = df.copy()
        data['date_str'] = data['datetime'].dt.strftime('%Y-%m-%d')

        data['ema3'] = data['close'].ewm(span=3, adjust=False).mean()
        data['ema9'] = data['close'].ewm(span=9, adjust=False).mean()
        data['ema20'] = data['close'].ewm(span=20, adjust=False).mean()

        data['hlc3'] = (data['high'] + data['low'] + data['close']) / 3.0
        data['pv'] = data['hlc3'] * data['volume']

        data['cum_pv'] = data.groupby('date_str')['pv'].cumsum()
        data['cum_vol'] = data.groupby('date_str')['volume'].cumsum()
        data['vwap'] = np.where(data['cum_vol'] > 0, data['cum_pv'] / data['cum_vol'], data['close'])

        # Buyer Strength: Volume Surge (relative to 10-bar rolling average)
        data['vol_sma10'] = data['volume'].rolling(10).mean()
        data['vol_ratio'] = data['volume'] / data['vol_sma10'].replace(0, np.nan)

        # Buyer Strength: Wilder ADX(14), +DI, -DI
        high, low, close = data['high'], data['low'], data['close']
        up_move = high.diff().clip(lower=0)
        down_move = (-low.diff()).clip(lower=0)
        plus_dm = np.where(up_move > down_move, up_move, 0.0)
        minus_dm = np.where(down_move > up_move, down_move, 0.0)
        tr = pd.concat([
            high - low,
            (high - close.shift()).abs(),
            (low - close.shift()).abs()
        ], axis=1).max(axis=1)
        atr = tr.ewm(alpha=1 / 14, adjust=False).mean().replace(0, np.nan)
        data['pdi'] = 100.0 * pd.Series(plus_dm, index=data.index).ewm(alpha=1 / 14, adjust=False).mean() / atr
        data['mdi'] = 100.0 * pd.Series(minus_dm, index=data.index).ewm(alpha=1 / 14, adjust=False).mean() / atr
        dx = 100.0 * (data['pdi'] - data['mdi']).abs() / (data['pdi'] + data['mdi']).replace(0, np.nan)
        data['adx'] = dx.ewm(alpha=1 / 14, adjust=False).mean()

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
        if self.exit_mode == "60pt + EMA9 Trail":
            return self.round_to_tick(planned + 60.0)
        if self.exit_mode == "2-Part (Trend 75pt / Scalp 18pt)":
            pts = self.trend_target if regime == "TREND" else self.scalp_target
            return self.round_to_tick(planned + float(pts))
        for pts in (25, 35, 40, 50, 60):
            if self.exit_mode == f"{pts} points":
                return self.round_to_tick(planned + float(pts))
        return self.round_to_tick(planned + 35.0)

    def evaluate_bar(self, row, prev_row, bar_idx, all_bars: pd.DataFrame):
        events = {
            "timestamp": row['datetime'],
            "bar_idx": bar_idx,
            "open": row['open'],
            "high": row['high'],
            "low": row['low'],
            "close": row['close'],
            "volume": row['volume'],
            "vwap": self.round_to_tick(row['vwap']),
            "ema3": self.round_to_tick(row['ema3']),
            "ema9": self.round_to_tick(row['ema9']),
            "ema20": self.round_to_tick(row['ema20']),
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
            "daily_trades": self.daily_trades_count
        }

        # 1. Day change detection
        bar_day = row['datetime'].strftime('%Y-%m-%d')
        if self.current_day != bar_day:
            self.reset_day(bar_day)
            events['reason'] = "NEW_DAY_RESET"

        # 2. Session time checks (NSE: 09:15 to 15:30 IST)
        bar_time = row['datetime'].time()
        bar_minute = bar_time.hour * 60 + bar_time.minute
        in_session = (bar_minute >= 555 and bar_minute <= 930)
        cutoff = (bar_minute >= self.cutoff_minute)
        valid = in_session and (not cutoff) and (row['volume'] > 0)
        entry_window_ok = valid and (bar_minute < self.entry_cutoff_minute)

        # 3. Check Swing Lows using pivotlow(left=2, right=1)
        if bar_idx >= (self.left + self.right):
            pivot_idx = bar_idx - self.right
            p_low = all_bars.loc[pivot_idx, 'low']
            p_vwap = all_bars.loc[pivot_idx, 'vwap']
            p_day = all_bars.loc[pivot_idx, 'datetime'].strftime('%Y-%m-%d')

            left_ok = all(all_bars.loc[pivot_idx - k, 'low'] >= p_low for k in range(1, self.left + 1))
            right_ok = all(all_bars.loc[pivot_idx + k, 'low'] > p_low for k in range(1, self.right + 1))

            if left_ok and right_ok and p_day == bar_day and p_low < p_vwap:
                self.swing = p_low
                self.swing_time = all_bars.loc[pivot_idx, 'datetime']

        if self.swing is not None and row['low'] < self.swing:
            self.swing = None
            self.swing_time = None

        events['swing'] = self.swing

        # 4. Check active position exits
        if self.position > 0:
            self.max_fav_price = max(self.max_fav_price or self.entry_price, float(row['high']))
            events['sl'] = self.active_sl
            events['target'] = self.active_target

            # Stop Loss hit
            if self.active_sl is not None and row['low'] <= self.active_sl:
                exit_price = self.active_sl
                events['action'] = "EXIT_SL"
                events['fill'] = exit_price
                events['pnl_points'] = round(exit_price - self.entry_price, 2)
                events['reason'] = f"SL Hit @ {exit_price}"
                self._clear_active_trade()
                return events

            # Target hit
            if self.active_target is not None and row['high'] >= self.active_target:
                exit_price = self.active_target
                events['action'] = "EXIT_TARGET"
                events['fill'] = exit_price
                events['pnl_points'] = round(exit_price - self.entry_price, 2)
                events['reason'] = f"Target Hit @ {exit_price}"
                self._clear_active_trade()
                return events

            gain = self.max_fav_price - self.entry_price

            # 2-Part Mode: TREND Step-Lock + EMA20 Trail (SCALP uses fixed +18 / -15 brackets above)
            if self.exit_mode == "2-Part (Trend 75pt / Scalp 18pt)" and self.active_regime == "TREND":
                if gain >= 40.0:
                    lock_sl = self.round_to_tick(self.entry_price + 25.0)
                    if self.active_sl is None or lock_sl > self.active_sl:
                        self.active_sl = lock_sl
                        events['sl'] = self.active_sl
                elif gain >= 25.0:
                    be_sl = self.round_to_tick(self.entry_price + 2.0)
                    if self.active_sl is None or be_sl > self.active_sl:
                        self.active_sl = be_sl
                        events['sl'] = self.active_sl

                if gain >= 35.0 and row['close'] < row['ema20']:
                    exit_price = round(float(row['close']), 2)
                    events['action'] = "EXIT_TRAIL"
                    events['fill'] = exit_price
                    events['pnl_points'] = round(exit_price - self.entry_price, 2)
                    events['reason'] = f"EMA20 Trail Exit @ {exit_price}"
                    self._clear_active_trade()
                    return events

            # 60pt + EMA9 Trail mode
            if self.exit_mode == "60pt + EMA9 Trail":
                if gain >= 25.0:
                    be_sl = self.round_to_tick(self.entry_price + 2.0)
                    if self.active_sl is None or be_sl > self.active_sl:
                        self.active_sl = be_sl
                        events['sl'] = self.active_sl
                if gain >= 35.0 and row['close'] < row['ema9']:
                    exit_price = round(float(row['close']), 2)
                    events['action'] = "EXIT_TRAIL"
                    events['fill'] = exit_price
                    events['pnl_points'] = round(exit_price - self.entry_price, 2)
                    events['reason'] = f"EMA9 Trail Exit @ {exit_price}"
                    self._clear_active_trade()
                    return events

            # VWAP close exit mode
            if self.exit_mode == "VWAP close exit" and row['close'] < row['vwap']:
                exit_price = round(float(row['close']), 2)
                events['action'] = "EXIT_VWAP_CLOSE"
                events['fill'] = exit_price
                events['pnl_points'] = round(exit_price - self.entry_price, 2)
                events['reason'] = f"VWAP Close Exit @ {exit_price}"
                self._clear_active_trade()
                return events

            # EOD Cutoff exit (15:24 IST)
            if cutoff or (not in_session):
                exit_price = round(float(row['close']), 2)
                events['action'] = "EXIT_SESSION"
                events['fill'] = exit_price
                events['pnl_points'] = round(exit_price - self.entry_price, 2)
                events['reason'] = f"15:24 Session Auto-Squareoff @ {exit_price}"
                self._clear_active_trade()
                return events

        # 5. Check pending limit orders fill or cancellation
        if self.order_pending and self.position == 0:
            if (row['low'] <= self.active_sl) or (row['close'] < row['vwap']) or (not valid):
                events['action'] = "CANCEL"
                events['reason'] = "Pending order cancelled (SL breached or VWAP loss)"
                self.order_pending = False
                self.limit_price = None
            elif row['low'] <= self.limit_price:
                self.position = 1
                self.entry_price = self.limit_price
                self.entry_time = row['datetime']
                self.max_fav_price = self.entry_price
                self.order_pending = False
                self.daily_trades_count += 1
                events['action'] = "FILL"
                events['fill'] = self.entry_price
                events['position'] = 1
                events['daily_trades'] = self.daily_trades_count
                events['reason'] = f"Limit filled @ {self.entry_price}"

        # 6. Re-arm mechanism
        if row['low'] <= row['ema9'] or row['close'] < row['vwap']:
            self.armed = True
        events['armed'] = self.armed

        # 7. Check Candle metrics
        rng = row['high'] - row['low']
        body = row['close'] - row['open']
        body_ratio = (body / rng) if rng > 0 else 0.0
        wick_ratio = ((row['high'] - row['close']) / rng) if rng > 0 else 1.0

        if body > 0:
            above_vwap_val = row['close'] - max(row['open'], row['vwap'])
            above = max(0.0, min(1.0, above_vwap_val / body))
        else:
            above = 0.0

        sorted_ema = (row['ema3'] > row['ema9']) and (row['ema9'] > row['ema20'])
        strong = (row['close'] > row['open']) and (row['close'] > row['vwap']) and \
                 (body_ratio >= self.body_min) and (wick_ratio <= self.wick_max) and (above >= self.above_min)
        follow = (row['close'] > row['open']) and (row['close'] > row['vwap']) and (above >= self.above_min)

        candidate = False
        candidate_sl = None
        reason = "No qualifying candle"

        if self.pending and ((row['low'] <= self.pending_sl) or (row['close'] < row['vwap']) or (not entry_window_ok)):
            self.pending = False

        if self.pending and (bar_idx > self.signal_bar_idx) and follow and (sorted_ema or self.allow_early):
            candidate = True
            candidate_sl = self.pending_sl
            self.pending = False
        elif entry_window_ok and strong:
            reason = "SORTED" if sorted_ema else "EARLY EMA pending"
            if self.daily_trades_count >= self.max_daily_trades:
                reason = f"MAX DAILY TRADES ({self.max_daily_trades}) REACHED - LOCKED"
            elif not self.armed:
                reason = "Same episode - not rearmed"
            elif self.swing is None:
                reason = "No confirmed below-VWAP swing"
            elif (not sorted_ema) and (not self.allow_early):
                reason = "EMA pending disabled"
            elif self.mode in ("Signal close", "Signal then pullback"):
                candidate = True
                candidate_sl = self.swing - self.buffer
            elif not self.pending:
                self.pending = True
                self.pending_sl = self.swing - self.buffer
                self.signal_bar_idx = bar_idx
                reason = "WAIT green follow-up"

        # 8. Entry Zone, Regime Classification (2-Part) & Risk Calculations
        if candidate and entry_window_ok and (self.daily_trades_count < self.max_daily_trades):
            zone_low = math.ceil((row['vwap'] + self.mintick) / self.mintick) * self.mintick
            zone_high_bound = min(row['close'] - self.mintick, min(row['vwap'] + self.near, candidate_sl + self.max_risk))
            zone_high = math.floor(zone_high_bound / self.mintick) * self.mintick

            planned = self.round_to_tick(zone_low + (zone_high - zone_low) * self.zone_fraction) if self.pullback_mode else round(float(row['close']), 2)
            raw_risk = planned - candidate_sl
            base_risk_ok = (candidate_sl < row['vwap']) and (raw_risk > 0) and (raw_risk <= self.max_risk) and (planned > row['vwap']) and \
                           ((not self.pullback_mode) or (zone_high >= zone_low))

            # Buyer Strength Check (Volume Surge + ADX/DI)
            vr_raw = row.get('vol_ratio') if hasattr(row, 'get') else getattr(row, 'vol_ratio', np.nan)
            adx_raw = row.get('adx') if hasattr(row, 'get') else getattr(row, 'adx', np.nan)
            pdi_raw = row.get('pdi') if hasattr(row, 'get') else getattr(row, 'pdi', np.nan)
            mdi_raw = row.get('mdi') if hasattr(row, 'get') else getattr(row, 'mdi', np.nan)

            vr_val = float(vr_raw) if (vr_raw is not None and not pd.isna(vr_raw)) else None
            adx_val = float(adx_raw) if (adx_raw is not None and not pd.isna(adx_raw)) else None
            pdi_val = float(pdi_raw) if (pdi_raw is not None and not pd.isna(pdi_raw)) else None
            mdi_val = float(mdi_raw) if (mdi_raw is not None and not pd.isna(mdi_raw)) else None

            vol_ok = (self.min_vol_ratio <= 0) or (vr_val is None) or (vr_val >= self.min_vol_ratio)
            adx_ok = (self.min_adx <= 0) or (adx_val is None) or (adx_val >= self.min_adx and (pdi_val is None or mdi_val is None or pdi_val > mdi_val))
            is_strong_trend = vol_ok and adx_ok

            chosen_sl = candidate_sl
            chosen_regime = "TREND"
            entry_ok = False
            skip_msg = None

            if not base_risk_ok:
                skip_msg = f"REJECT risk/SL ({raw_risk:.1f} > {self.max_risk:.0f})"
            elif self.exit_mode == "2-Part (Trend 75pt / Scalp 18pt)":
                if is_strong_trend:
                    chosen_regime = "TREND"
                    chosen_sl = max(candidate_sl, self.round_to_tick(float(row['vwap']) - 18.0))
                    if chosen_sl < float(row['vwap']) and (planned - chosen_sl) > 0:
                        entry_ok = True
                    else:
                        skip_msg = "REJECT TREND SL location"
                else:
                    # Part 2: Sideways Scalp near VWAP support with tight 15 pt max SL
                    dist_above_vwap = planned - float(row['vwap'])
                    scalp_vol_ok = (vr_val is None) or (vr_val >= 1.0)
                    tight_sl = max(candidate_sl, self.round_to_tick(planned - self.scalp_sl_cap))
                    if dist_above_vwap <= 12.0 and scalp_vol_ok and tight_sl < float(row['vwap']) + 2.0 and (planned - tight_sl) <= self.scalp_sl_cap:
                        chosen_regime = "SCALP"
                        chosen_sl = tight_sl
                        entry_ok = True
                    else:
                        vr_s = f"{vr_val:.2f}x" if vr_val is not None else "n/a"
                        adx_s = f"{adx_val:.1f}" if adx_val is not None else "n/a"
                        skip_msg = f"SKIP weak buyers/extended (Vol {vr_s}, ADX {adx_s}, +VWAP {dist_above_vwap:.1f})"
            else:
                if is_strong_trend:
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
                reason = f"[{chosen_regime}] {base_lbl}" if self.exit_mode == "2-Part (Trend 75pt / Scalp 18pt)" else base_lbl

            if entry_ok and (self.position == 0) and (not self.order_pending):
                self.active_regime = chosen_regime
                self.active_sl = self.round_to_tick(chosen_sl)
                self.active_target = self._compute_target(planned, planned - chosen_sl, regime=chosen_regime)
                events['regime'] = chosen_regime

                if self.pullback_mode:
                    self.limit_price = planned
                    self.order_pending = True
                    events['action'] = "BUY_LIMIT"
                    events['limit_price'] = self.limit_price
                else:
                    self.position = 1
                    self.entry_price = round(float(row['close']), 2)
                    self.entry_time = row['datetime']
                    self.max_fav_price = self.entry_price
                    self.daily_trades_count += 1
                    events['action'] = "BUY_MARKET"
                    events['fill'] = self.entry_price
                    events['position'] = 1
                    events['daily_trades'] = self.daily_trades_count

                self.armed = False
                events['sl'] = self.active_sl
                events['target'] = self.active_target
                events['planned'] = planned

        events['reason'] = reason
        events['position'] = self.position
        events['daily_trades'] = self.daily_trades_count
        return events
