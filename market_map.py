"""
Market Map & Daily Learning Autopsy Engine.
Computes NIFTY Spot Support/Resistance (PDH, PDL, PDC, ORH, ORL), Fibonacci Retracements & Extensions,
Smart Money Concepts (5-Bar BOS, Liquidity Sweeps, Fair Value Gaps), Session Diagnosis,
and Post-Exit Trade Autopsy from real 3-minute OHLC bars.
"""

import pandas as pd


def compute_spot_market_map(idx_df: pd.DataFrame, prev_df: pd.DataFrame | None = None, trades: list | None = None) -> dict:
    """Builds Spot SMC, S/R, Fibonacci levels, and market behavior summary for a trading session."""
    if idx_df is None or idx_df.empty:
        return {}

    df = idx_df.reset_index(drop=True)
    day_str = df["datetime"].iloc[0].strftime("%Y-%m-%d")

    pdh = round(float(prev_df["high"].max()), 2) if prev_df is not None and not prev_df.empty else None
    pdl = round(float(prev_df["low"].min()), 2) if prev_df is not None and not prev_df.empty else None
    pdc = round(float(prev_df["close"].iloc[-1]), 2) if prev_df is not None and not prev_df.empty else None

    # Opening Range: first 5 x 3m bars (09:15 - 09:27 IST)
    or_slice = df.iloc[:5] if len(df) >= 5 else df
    orh = round(float(or_slice["high"].max()), 2)
    orl = round(float(or_slice["low"].min()), 2)

    day_high = round(float(df["high"].max()), 2)
    day_low = round(float(df["low"].min()), 2)
    day_open = round(float(df["open"].iloc[0]), 2)
    day_close = round(float(df["close"].iloc[-1]), 2)
    day_range = round(day_high - day_low, 2)

    hi_idx = int(df["high"].idxmax())
    lo_idx = int(df["low"].idxmin())
    fib_dir = "UP" if hi_idx >= lo_idx else "DOWN"
    span = max(day_high - day_low, 1.0)
    if fib_dir == "UP":
        fib_382 = round(day_high - 0.382 * span, 2)
        fib_500 = round(day_high - 0.500 * span, 2)
        fib_618 = round(day_high - 0.618 * span, 2)
        fib_1618 = round(day_low + 1.618 * span, 2)
    else:
        fib_382 = round(day_low + 0.382 * span, 2)
        fib_500 = round(day_low + 0.500 * span, 2)
        fib_618 = round(day_low + 0.618 * span, 2)
        fib_1618 = round(day_high - 1.618 * span, 2)

    # Detect BOS, Liquidity Sweeps, and Fair Value Gaps across 3m Spot bars
    bos_up_count = 0
    bos_dn_count = 0
    sweep_count = 0
    fvg_zones = []
    spot_bars = []

    for i in range(len(df)):
        row = df.iloc[i]
        o = round(float(row["open"]), 2)
        h = round(float(row["high"]), 2)
        l = round(float(row["low"]), 2)
        c = round(float(row["close"]), 2)
        hm = row["datetime"].strftime("%H:%M")

        bos = None
        if i >= 5:
            prev5_h = float(df.iloc[i - 5 : i]["high"].max())
            prev5_l = float(df.iloc[i - 5 : i]["low"].min())
            if c > prev5_h:
                bos = "UP"
                bos_up_count += 1
            elif c < prev5_l:
                bos = "DN"
                bos_dn_count += 1

        sweep = None
        if (pdh is not None and h > pdh and c < pdh) or (i >= 5 and h > orh and c < orh and (h - c) > (c - l)):
            sweep = "HIGH"
            sweep_count += 1
        elif (pdl is not None and l < pdl and c > pdl) or (i >= 5 and l < orl and c > orl and (c - l) > (h - c)):
            sweep = "LOW"
            sweep_count += 1

        if i >= 2:
            prev2_h = float(df.iloc[i - 2]["high"])
            prev2_l = float(df.iloc[i - 2]["low"])
            if l > prev2_h and (l - prev2_h) >= 6.0:
                fvg_zones.append({"time": hm, "type": "BULL_FVG", "low": round(prev2_h, 2), "high": l})
            elif h < prev2_l and (prev2_l - h) >= 6.0:
                fvg_zones.append({"time": hm, "type": "BEAR_FVG", "low": h, "high": round(prev2_l, 2)})

        spot_bars.append({
            "time": hm,
            "full_time": row["datetime"].strftime("%Y-%m-%d %H:%M"),
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "bos": bos,
            "sweep": sweep,
        })

    # Market Regime Diagnosis
    net_move = abs(day_close - day_open)
    efficiency = round(net_move / max(day_range, 1.0), 2)
    if day_range >= 240 and efficiency >= 0.38:
        regime_label = "TRENDING RALLY"
        diagnosis = f"Strong directional day ({day_range:.0f} pt range, {efficiency*100:.0f}% trend efficiency). Favor [TREND] rallies riding EMA9."
    elif day_range >= 240 and efficiency < 0.38:
        regime_label = "TWO-WAY WHIPSAW / REVERSAL"
        diagnosis = f"Wide swings ({day_range:.0f} pt range) with sharp reversals ({sweep_count} liquidity sweeps). 2-SL lockout & Spot BOS guard protect capital."
    else:
        regime_label = "CONSOLIDATION / RANGE"
        diagnosis = f"Compressed Spot range ({day_range:.0f} pts). Favor tight 25/15 Aligned Scalps on box breakouts; avoid chasing mid-range."

    return {
        "date": day_str,
        "spot_open": day_open,
        "spot_close": day_close,
        "day_high": day_high,
        "day_low": day_low,
        "day_range": day_range,
        "pdh": pdh,
        "pdl": pdl,
        "pdc": pdc,
        "orh": orh,
        "orl": orl,
        "fib": {
            "dir": fib_dir,
            "r382": fib_382,
            "r500": fib_500,
            "r618": fib_618,
            "ext1618": fib_1618,
        },
        "smc_stats": {
            "bos_up": bos_up_count,
            "bos_dn": bos_dn_count,
            "sweeps": sweep_count,
            "fvg_count": len(fvg_zones),
        },
        "fvg_zones": fvg_zones[-6:],
        "regime_label": regime_label,
        "diagnosis": diagnosis,
        "spot_bars": spot_bars,
    }


def evaluate_spot_entry_context(idx_df: pd.DataFrame, bar_idx: int, is_ce: bool, market_map: dict) -> dict:
    """Checks 5-bar Spot BOS confirmation and proximity to S/R or Liquidity Trap levels at entry."""
    if idx_df is None or idx_df.empty or bar_idx < 0 or bar_idx >= len(idx_df):
        return {"bos_ok": True, "near_level": None, "trap_warning": False}

    row = idx_df.iloc[bar_idx]
    sc = float(row["close"])
    sh = float(row["high"])
    sl = float(row["low"])

    if bar_idx >= 5:
        prev5_h = float(idx_df.iloc[bar_idx - 5 : bar_idx]["high"].max())
        prev5_l = float(idx_df.iloc[bar_idx - 5 : bar_idx]["low"].min())
        bos_ok = (sc > prev5_h) if is_ce else (sc < prev5_l)
    else:
        bos_ok = True

    pdh = market_map.get("pdh")
    pdl = market_map.get("pdl")
    orh = market_map.get("orh")
    orl = market_map.get("orl")

    near_level = None
    trap_warning = False
    if is_ce:
        if pdh is not None and abs(sh - pdh) <= 18.0 and sc < pdh:
            near_level = f"Rejecting PDH {pdh:.0f}"
            trap_warning = True
        elif abs(sh - orh) <= 12.0 and sc <= orh:
            near_level = f"Under ORH {orh:.0f}"
            trap_warning = True
        elif pdh is not None and sc > pdh:
            near_level = f"Above PDH {pdh:.0f}"
    else:
        if pdl is not None and abs(sl - pdl) <= 18.0 and sc > pdl:
            near_level = f"Rejecting PDL {pdl:.0f}"
            trap_warning = True
        elif abs(sl - orl) <= 12.0 and sc >= orl:
            near_level = f"Above ORL {orl:.0f}"
            trap_warning = True
        elif pdl is not None and sc < pdl:
            near_level = f"Below PDL {pdl:.0f}"

    return {"bos_ok": bos_ok, "near_level": near_level, "trap_warning": trap_warning}


def evaluate_trade_autopsy(
    option_df: pd.DataFrame,
    exit_time_str: str,
    exit_price: float,
    pnl_points: float,
    exit_reason: str,
    spot_ctx: dict | None = None,
) -> dict:
    """Analyzes post-exit price action to label whether SL/Target exit saved capital or left rally money."""
    spot_ctx = spot_ctx or {}
    max_after_pts = 0.0
    min_after_pts = 0.0

    if option_df is not None and not option_df.empty and exit_time_str:
        try:
            ex_dt = pd.to_datetime(exit_time_str)
            if option_df["datetime"].dt.tz is not None and ex_dt.tzinfo is None:
                ex_dt = ex_dt.tz_localize(option_df["datetime"].dt.tz)
            after = option_df[option_df["datetime"] > ex_dt]
            if not after.empty:
                max_after_pts = round(float(after["high"].max()) - float(exit_price), 2)
                min_after_pts = round(float(after["low"].min()) - float(exit_price), 2)
        except Exception:
            pass

    if pnl_points <= 0:
        if max_after_pts >= 25.0:
            tag = "TIGHT-SL WHIPSAW"
            note = f"Stopped out, then option later rallied +{max_after_pts:.1f} pts above exit."
        else:
            tag = "GOOD CAPITAL SAVE"
            note = f"SL protected capital (went {min_after_pts:+.1f} pts lower after exit)."
    else:
        if max_after_pts >= 25.0 and "Target Hit" in str(exit_reason):
            tag = "EARLY EXIT / LEFT MONEY"
            note = f"Target booked, but momentum ran +{max_after_pts:.1f} pts further."
        else:
            tag = "CLEAN CAPTURE"
            note = f"Well-timed exit (max extra follow-through +{max(0.0, max_after_pts):.1f} pts)."

    bos_note = "Spot BOS OK" if spot_ctx.get("bos_ok", True) else "No Spot BOS"
    if spot_ctx.get("near_level"):
        bos_note += f" · {spot_ctx['near_level']}"

    return {
        "tag": tag,
        "note": note,
        "spot_note": bos_note,
        "max_after_pts": max_after_pts,
        "min_after_pts": min_after_pts,
    }
