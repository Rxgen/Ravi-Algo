"""
True Fixed-Strike 3-Month (59-Session) Backtester on Stitched Dhan HQ v2 Expired NIFTY Options.
Combines ATM-3..ATM+2 (CE) and ATM-2..ATM+3 (PE) and groups by exact `strike` number so every
contract is a 100% continuous fixed-strike OHLCV series (zero rolling-ATM strike jumps!).

Runs exact Ravi VWAP v3.4 strategy (Combined Trend + Aligned Scalp + Squeeze Ignition + Spot 5-Bar BOS + 2-SL Lockout)
and compares 1-Lot Baseline vs 2-Lot Partial Booking.
"""

import glob
import json
import os
import pandas as pd
import numpy as np

from strategy import RaviVWAPStrategy
from market_map import compute_spot_market_map, evaluate_spot_entry_context

DHAN_DIR = os.path.join(os.path.dirname(__file__), "data", "archive", "dhan")
LOT_SIZE = 65


def resample_1m_to_3m(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    hm = df["datetime"].dt.hour * 60 + df["datetime"].dt.minute
    df = df[(hm >= 9 * 60 + 15) & (hm <= 15 * 60 + 29)].copy()
    if df.empty:
        return pd.DataFrame()
    df["day_str"] = df["datetime"].dt.strftime("%Y-%m-%d")
    out = []
    for _, g in df.groupby("day_str", sort=True):
        g = g.set_index("datetime")
        res = g.resample("3min", origin="start_day", offset="15min", label="left", closed="left").agg({
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
            "volume": "sum",
        }).dropna(subset=["open", "high", "low", "close"]).reset_index()
        out.append(res)
    return pd.concat(out, ignore_index=True).sort_values("datetime").reset_index(drop=True) if out else pd.DataFrame()


def load_stitched_side(opt_type: str) -> dict:
    """
    Loads all Dhan rolling CSVs for CE or PE, stitches by exact (day_str, strike),
    and returns dict: (day_str, int_strike) -> 3-min OHLCV DataFrame.
    """
    pattern = os.path.join(DHAN_DIR, f"NIFTY_ROLLING_*_{opt_type}_1m.csv")
    files = sorted(glob.glob(pattern))
    frames = []
    for fp in files:
        d = pd.read_csv(fp)
        if not d.empty and "strike" in d.columns:
            frames.append(d[["datetime", "strike", "open", "high", "low", "close", "volume"]])
    if not frames:
        return {}

    big = pd.concat(frames, ignore_index=True)
    big["datetime"] = pd.to_datetime(big["datetime"])
    for c in ["strike", "open", "high", "low", "close", "volume"]:
        big[c] = pd.to_numeric(big[c], errors="coerce")
    big = big.dropna(subset=["datetime", "strike", "open", "high", "low", "close"])
    big["strike"] = big["strike"].round().astype(int)
    big = big.drop_duplicates(subset=["datetime", "strike"]).sort_values(["strike", "datetime"])
    big["day_str"] = big["datetime"].dt.strftime("%Y-%m-%d")

    by_day_strike = {}
    for (dstr, stk), g in big.groupby(["day_str", "strike"], sort=False):
        if len(g) < 25:
            continue
        r3 = resample_1m_to_3m(g)
        if len(r3) >= 10:
            by_day_strike[(dstr, int(stk))] = r3
    return by_day_strike


def simulate_lot2_runner(df_day: pd.DataFrame, entry_dt, entry_price: float, init_sl: float, lot1_exit_pts: float) -> float:
    after = df_day[df_day["datetime"] > entry_dt].reset_index(drop=True)
    if after.empty:
        return lot1_exit_pts

    sl = float(init_sl)
    be_locked = False
    for _, r in after.iterrows():
        t_hm = r["datetime"].strftime("%H:%M")
        hi = float(r["high"])
        lo = float(r["low"])
        cl = float(r["close"])
        e9 = float(r["ema9"]) if pd.notna(r.get("ema9")) else None
        e20 = float(r["ema20"]) if pd.notna(r.get("ema20")) else None

        if lo <= sl:
            return round(sl - entry_price, 2)
        if not be_locked and hi >= entry_price + 25.0:
            be_locked = True
            sl = max(sl, entry_price + 2.0)
        if be_locked:
            gain = cl - entry_price
            if gain > 50.0 and e20 is not None and cl < e20:
                return round(cl - entry_price, 2)
            elif gain <= 50.0 and e9 is not None and cl < e9:
                return round(cl - entry_price, 2)
        if t_hm >= "15:24":
            return round(cl - entry_price, 2)

    return round(float(after["close"].iloc[-1]) - entry_price, 2)


def run_backtest(
    use_spot_bos: bool = True,
    exit_mode: str = "Combined: Trend (ADX>=23) + Aligned Scalp (25/15)",
    max_daily_trades: int = 3,
    max_daily_sl: int = 2,
    min_adx: float = 20.0,
    min_vol_ratio: float = 1.3,
    max_risk: float = 40.0,
):
    spot_raw = pd.read_csv(os.path.join(DHAN_DIR, "NIFTY50_SPOT_1m.csv"))
    spot_raw["datetime"] = pd.to_datetime(spot_raw["datetime"])
    for c in ["open", "high", "low", "close", "volume"]:
        spot_raw[c] = pd.to_numeric(spot_raw[c], errors="coerce")
    spot_3m = resample_1m_to_3m(spot_raw)
    spot_3m["day_str"] = spot_3m["datetime"].dt.strftime("%Y-%m-%d")

    ce_map = load_stitched_side("CE")
    pe_map = load_stitched_side("PE")
    print(f"Stitched fixed-strike sessions loaded: {len(ce_map)} CE day-strikes, {len(pe_map)} PE day-strikes")

    days = sorted(spot_3m["day_str"].unique())
    all_trades = []
    day_summaries = []

    for d_idx, dstr in enumerate(days):
        idx_df = spot_3m[spot_3m["day_str"] == dstr].reset_index(drop=True)
        if len(idx_df) < 10:
            continue
        prev_df = spot_3m[spot_3m["day_str"] == days[d_idx - 1]].reset_index(drop=True) if d_idx > 0 else None
        market_map = compute_spot_market_map(idx_df, prev_df)

        # Find all ATM / ITM strikes needed on this day
        needed = set()
        for sp in idx_df["close"]:
            atm = int(round(float(sp) / 50.0) * 50)
            needed.update([(atm, "CE"), (atm, "PE"), (atm - 50, "CE"), (atm + 50, "PE")])

        contracts = {}
        for stk, opt in needed:
            smap = ce_map if opt == "CE" else pe_map
            df_day = smap.get((dstr, stk))
            if df_day is None or len(df_day) < 12:
                continue
            # Include prior day's same strike if available for EMA/ADX warmup
            frames = []
            if d_idx > 0:
                prev_opt = smap.get((days[d_idx - 1], stk))
                if prev_opt is not None:
                    frames.append(prev_opt)
            frames.append(df_day)
            sub = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["datetime"]).sort_values("datetime").reset_index(drop=True)

            strat = RaviVWAPStrategy(
                mode="Signal close",
                exit_mode=exit_mode,
                max_risk=max_risk,
                min_vol_ratio=min_vol_ratio,
                min_adx=min_adx,
                allow_early=True,
                max_daily_trades=max_daily_trades,
                max_daily_sl=max_daily_sl,
            )
            sub_calc = strat.calculate_indicators(sub)
            tmap = {ts: i for i, ts in enumerate(sub_calc["datetime"])}
            contracts[(stk, opt)] = {"df": sub_calc, "strat": strat, "tmap": tmap}

        if not contracts:
            continue

        active = None
        day_trades = []
        day_sls = 0

        for spot_idx, srow in idx_df.iterrows():
            dt = srow["datetime"]
            spot_p = float(srow["close"])
            atm = int(round(spot_p / 50.0) * 50)

            bar_events = {}
            for ckey, info in contracts.items():
                bi = info["tmap"].get(dt)
                if bi is None or bi == 0:
                    continue
                bar_events[ckey] = info["strat"].evaluate_bar(info["df"].iloc[bi], info["df"].iloc[bi - 1], bi, info["df"])

            if active is not None:
                akey, aentry = active
                ares = bar_events.get(akey)
                if ares and ares["action"] in ("EXIT_SL", "EXIT_TARGET", "EXIT_TRAIL", "EXIT_VWAP_CLOSE", "EXIT_SESSION"):
                    exit_p = float(ares["fill"])
                    pts = round(float(ares["pnl_points"]), 2)
                    rs = round(pts * LOT_SIZE, 2)

                    cdf_all = contracts[akey]["df"]
                    cdf_day = cdf_all[cdf_all["datetime"].dt.strftime("%Y-%m-%d") == dstr].reset_index(drop=True)
                    in_trade = cdf_day[(cdf_day["datetime"] > aentry["entry_dt"]) & (cdf_day["datetime"] <= dt)]
                    touched_25 = (not in_trade.empty) and (float(in_trade["high"].max()) >= aentry["fill"] + 25.0)
                    if touched_25:
                        lot1_pts = 25.0
                        lot2_pts = simulate_lot2_runner(cdf_day, aentry["entry_dt"], aentry["fill"], aentry["sl"], pts)
                    else:
                        lot1_pts = pts
                        lot2_pts = pts
                    two_lot_rs = round((lot1_pts + lot2_pts) * LOT_SIZE, 2)

                    tr = {
                        "date": dstr,
                        "contract": f"NIFTY {akey[0]} {akey[1]}",
                        "entry_time": aentry["entry_dt"].strftime("%H:%M"),
                        "exit_time": dt.strftime("%H:%M"),
                        "entry_price": aentry["fill"],
                        "exit_price": exit_p,
                        "sl": aentry["sl"],
                        "target": aentry["target"],
                        "entry_reason": aentry["reason"],
                        "exit_reason": ares["reason"],
                        "pnl_points": pts,
                        "pnl_rupees_1lot": rs,
                        "lot1_pts": round(lot1_pts, 2),
                        "lot2_pts": round(lot2_pts, 2),
                        "pnl_rupees_2lot_pb": two_lot_rs,
                        "regime": market_map.get("regime_label", ""),
                    }
                    day_trades.append(tr)
                    all_trades.append(tr)
                    if pts <= 0:
                        day_sls += 1
                    active = None
            elif len(day_trades) < max_daily_trades and day_sls < max_daily_sl:
                for ckey in [(atm, "CE"), (atm, "PE"), (atm - 50, "CE"), (atm + 50, "PE")]:
                    cres = bar_events.get(ckey)
                    if cres and cres["action"] in ("BUY_MARKET", "FILL"):
                        spot_ctx = evaluate_spot_entry_context(idx_df, spot_idx, ckey[1] == "CE", market_map)
                        if use_spot_bos and not spot_ctx["bos_ok"]:
                            contracts[ckey]["strat"]._clear_active_trade()
                            continue
                        active = (ckey, {
                            "entry_dt": dt,
                            "fill": float(cres["fill"]),
                            "sl": float(cres["sl"]),
                            "target": cres["target"],
                            "reason": cres["reason"],
                            "spot": spot_p,
                        })
                        break

            for ckey, info in contracts.items():
                if active is None or ckey != active[0]:
                    if info["strat"].position > 0:
                        info["strat"]._clear_active_trade()

        dpnl = round(sum(t["pnl_rupees_1lot"] for t in day_trades), 2)
        dpnl_2l = round(sum(t["pnl_rupees_2lot_pb"] for t in day_trades), 2)
        day_summaries.append({
            "date": dstr,
            "trades": len(day_trades),
            "wins": sum(1 for t in day_trades if t["pnl_rupees_1lot"] > 0),
            "losses": sum(1 for t in day_trades if t["pnl_rupees_1lot"] <= 0),
            "pnl_1lot": dpnl,
            "pnl_2lot_pb": dpnl_2l,
            "regime": market_map.get("regime_label", ""),
        })

    total_trades = len(all_trades)
    wins = [t for t in all_trades if t["pnl_rupees_1lot"] > 0]
    losses = [t for t in all_trades if t["pnl_rupees_1lot"] <= 0]
    gross_1l = round(sum(t["pnl_rupees_1lot"] for t in all_trades), 2)
    charges_1l = total_trades * 60.0
    net_1l = round(gross_1l - charges_1l, 2)
    gw = sum(t["pnl_rupees_1lot"] for t in wins)
    gl = abs(sum(t["pnl_rupees_1lot"] for t in losses))
    pf_1l = round(gw / gl, 2) if gl > 0 else 9.99

    peak, eq, max_dd = 0.0, 0.0, 0.0
    for d in day_summaries:
        eq += d["pnl_1lot"]
        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)

    gross_2l_pb = round(sum(t["pnl_rupees_2lot_pb"] for t in all_trades), 2)
    charges_2l = total_trades * 90.0
    net_2l_pb = round(gross_2l_pb - charges_2l, 2)
    gw2 = sum(t["pnl_rupees_2lot_pb"] for t in all_trades if t["pnl_rupees_2lot_pb"] > 0)
    gl2 = abs(sum(t["pnl_rupees_2lot_pb"] for t in all_trades if t["pnl_rupees_2lot_pb"] <= 0))
    pf_2l = round(gw2 / gl2, 2) if gl2 > 0 else 9.99
    peak2, eq2, max_dd2 = 0.0, 0.0, 0.0
    for d in day_summaries:
        eq2 += d["pnl_2lot_pb"]
        peak2 = max(peak2, eq2)
        max_dd2 = max(max_dd2, peak2 - eq2)

    green_d = sum(1 for d in day_summaries if d["pnl_1lot"] > 0)
    red_d = sum(1 for d in day_summaries if d["pnl_1lot"] < 0)
    flat_d = sum(1 for d in day_summaries if d["pnl_1lot"] == 0)

    monthly = {}
    for d in day_summaries:
        m = d["date"][:7]
        if m not in monthly:
            monthly[m] = {"days": 0, "trades": 0, "wins": 0, "pnl_1lot": 0.0, "pnl_2lot_pb": 0.0}
        monthly[m]["days"] += 1
        monthly[m]["trades"] += d["trades"]
        monthly[m]["wins"] += d["wins"]
        monthly[m]["pnl_1lot"] = round(monthly[m]["pnl_1lot"] + d["pnl_1lot"], 2)
        monthly[m]["pnl_2lot_pb"] = round(monthly[m]["pnl_2lot_pb"] + d["pnl_2lot_pb"], 2)

    trend_t = [t for t in all_trades if "[TREND]" in str(t["entry_reason"]).upper()]
    scalp_t = [t for t in all_trades if "[SCALP]" in str(t["entry_reason"]).upper()]

    summary = {
        "sessions": len(day_summaries),
        "from_date": day_summaries[0]["date"] if day_summaries else "",
        "to_date": day_summaries[-1]["date"] if day_summaries else "",
        "total_trades": total_trades,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / total_trades * 100.0, 1) if total_trades else 0.0,
        "green_days": green_d,
        "red_days": red_d,
        "flat_days": flat_d,
        "one_lot": {
            "gross_pnl": gross_1l,
            "est_charges": charges_1l,
            "net_pnl": net_1l,
            "profit_factor": pf_1l,
            "max_drawdown": round(max_dd, 2),
        },
        "two_lot_partial_booking": {
            "gross_pnl": gross_2l_pb,
            "est_charges": charges_2l,
            "net_pnl": net_2l_pb,
            "profit_factor": pf_2l,
            "max_drawdown": round(max_dd2, 2),
            "vs_2x_fixed_edge": round(gross_2l_pb - (gross_1l * 2.0), 2),
        },
        "trend_leg": {
            "trades": len(trend_t),
            "wins": sum(1 for t in trend_t if t["pnl_rupees_1lot"] > 0),
            "pnl_1lot": round(sum(t["pnl_rupees_1lot"] for t in trend_t), 2),
        },
        "scalp_leg": {
            "trades": len(scalp_t),
            "wins": sum(1 for t in scalp_t if t["pnl_rupees_1lot"] > 0),
            "pnl_1lot": round(sum(t["pnl_rupees_1lot"] for t in scalp_t), 2),
        },
        "monthly": monthly,
    }

    with open(os.path.join(DHAN_DIR, "backtest_3m_summary.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "days": day_summaries, "trades": all_trades}, f, indent=2)

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    run_backtest()
