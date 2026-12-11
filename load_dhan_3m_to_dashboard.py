"""
Populates trades_history.json and weekly_scorecard.json with the verified 3-Month (59-Session)
v3.5 Dhan Backtest (ORH/ORL + 13:30 Cutoff + Option Price <= 160) including full 3m candlestick
chart_bars, Spot SMC context, and Post-Exit Autopsy so the user can inspect every trade
interactively on http://localhost:8000 right now!
"""

import json
import os
from datetime import datetime
import pandas as pd

from backtest_dhan_3m import resample_1m_to_3m, load_stitched_side, DHAN_DIR, LOT_SIZE
from strategy import RaviVWAPStrategy
from market_map import compute_spot_market_map, evaluate_spot_entry_context, evaluate_trade_autopsy

BASE_DIR = os.path.dirname(__file__)
TRADES_FILE = os.path.join(BASE_DIR, "trades_history.json")
WEEKLY_FILE = os.path.join(BASE_DIR, "weekly_scorecard.json")
MARKET_MAP_FILE = os.path.join(BASE_DIR, "market_map_latest.json")


def extract_chart_bars(df: pd.DataFrame, entry_time_str: str, exit_time_str: str) -> list:
    if df is None or df.empty:
        return []
    day_prefix = entry_time_str[:10]
    day_df = df[df["datetime"].dt.strftime("%Y-%m-%d") == day_prefix].reset_index(drop=True)
    if day_df.empty:
        return []
    entry_hm = entry_time_str.split(" ")[1][:5]
    exit_hm = exit_time_str.split(" ")[1][:5]
    times = day_df["datetime"].dt.strftime("%H:%M").tolist()
    e_idx = times.index(entry_hm) if entry_hm in times else 0
    x_idx = times.index(exit_hm) if exit_hm in times else len(times) - 1
    lo = max(0, e_idx - 12)
    hi = min(len(day_df), x_idx + 14)
    sub = day_df.iloc[lo:hi]
    bars = []
    for _, r in sub.iterrows():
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
    return bars


def main():
    spot_raw = pd.read_csv(os.path.join(DHAN_DIR, "NIFTY50_SPOT_1m.csv"))
    spot_raw["datetime"] = pd.to_datetime(spot_raw["datetime"])
    for c in ["open", "high", "low", "close", "volume"]:
        spot_raw[c] = pd.to_numeric(spot_raw[c], errors="coerce")
    spot_3m = resample_1m_to_3m(spot_raw)
    spot_3m["day_str"] = spot_3m["datetime"].dt.strftime("%Y-%m-%d")

    ce_map = load_stitched_side("CE")
    pe_map = load_stitched_side("PE")
    days = sorted(spot_3m["day_str"].unique())

    all_trades = []
    day_rows = []
    cum_pnl = 0.0
    last_mm = {}

    for d_idx, dstr in enumerate(days):
        idx_df = spot_3m[spot_3m["day_str"] == dstr].reset_index(drop=True)
        if len(idx_df) < 10:
            continue
        prev_df = spot_3m[spot_3m["day_str"] == days[d_idx - 1]].reset_index(drop=True) if d_idx > 0 else None
        mm = compute_spot_market_map(idx_df, prev_df)
        last_mm = mm
        orh, orl = mm.get("orh"), mm.get("orl")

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
            frames = [smap[(days[d_idx - 1], stk)]] if (d_idx > 0 and (days[d_idx - 1], stk) in smap) else []
            frames.append(df_day)
            sub = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["datetime"]).sort_values("datetime").reset_index(drop=True)
            st = RaviVWAPStrategy(
                mode="Signal close",
                exit_mode="Combined v3.6: Uncapped EMA9/20 Runner",
                max_risk=40.0,
                min_vol_ratio=1.3,
                min_adx=20.0,
                allow_early=True,
                max_daily_trades=3,
                max_daily_sl=2,
            )
            sc = st.calculate_indicators(sub)
            contracts[(stk, opt)] = {"df": sc, "strat": st, "tmap": {ts: i for i, ts in enumerate(sc["datetime"])}}

        active, dtr, dsl = None, [], 0
        for s_idx, srow in idx_df.iterrows():
            dt, sp = srow["datetime"], float(srow["close"])
            hm = dt.strftime("%H:%M")
            atm = int(round(sp / 50.0) * 50)
            ev = {}
            for ck, info in contracts.items():
                bi = info["tmap"].get(dt)
                if bi and bi > 0:
                    ev[ck] = info["strat"].evaluate_bar(info["df"].iloc[bi], info["df"].iloc[bi - 1], bi, info["df"])

            if active is not None:
                ak, ae = active
                ar = ev.get(ak)
                if ar and ar["action"] in ("EXIT_SL", "EXIT_TARGET", "EXIT_TRAIL", "EXIT_VWAP_CLOSE", "EXIT_SESSION"):
                    exit_p = float(ar["fill"])
                    pts = round(float(ar["pnl_points"]), 2)
                    rs = round(pts * LOT_SIZE, 2)
                    exit_ts = dt.strftime("%Y-%m-%d %H:%M:%S")
                    aut = evaluate_trade_autopsy(contracts[ak]["df"], exit_ts, exit_p, pts, ar["reason"], ae["spot_ctx"])
                    rec = {
                        "id": len(all_trades) + 1,
                        "instrument": f"NIFTY {ak[0]} {ak[1]}",
                        "entry_time": ae["entry_ts"],
                        "exit_time": exit_ts,
                        "entry_price": ae["fill"],
                        "exit_price": exit_p,
                        "sl": ae["sl"],
                        "target": ae["target"],
                        "entry_reason": f"{ae['reason']} (Spot {ae['spot']:.0f})",
                        "quantity": LOT_SIZE,
                        "pnl_points": pts,
                        "pnl_rupees": rs,
                        "exit_reason": ar["reason"],
                        "mode": "DHAN_3M_V36",
                        "spot_context": ae["spot_ctx"],
                        "autopsy": aut,
                        "chart_bars": extract_chart_bars(contracts[ak]["df"], ae["entry_ts"], exit_ts),
                    }
                    dtr.append(rec)
                    all_trades.append(rec)
                    if pts <= 0:
                        dsl += 1
                    active = None
            elif len(dtr) < 3 and dsl < 2 and hm <= "13:30":
                for ck in [(atm, "CE"), (atm, "PE"), (atm - 50, "CE"), (atm + 50, "PE")]:
                    cr = ev.get(ck)
                    if cr and cr["action"] in ("BUY_MARKET", "FILL"):
                        sctx = evaluate_spot_entry_context(idx_df, s_idx, ck[1] == "CE", mm)
                        if not sctx["bos_ok"]:
                            contracts[ck]["strat"]._clear_active_trade()
                            continue
                        if ck[1] == "CE" and orh is not None and sp <= orh:
                            contracts[ck]["strat"]._clear_active_trade()
                            continue
                        if ck[1] == "PE" and orl is not None and sp >= orl:
                            contracts[ck]["strat"]._clear_active_trade()
                            continue
                        fill_p = float(cr["fill"])
                        if fill_p > 160.0:
                            contracts[ck]["strat"]._clear_active_trade()
                            continue
                        active = (ck, {
                            "entry_ts": dt.strftime("%Y-%m-%d %H:%M:%S"),
                            "fill": fill_p,
                            "sl": float(cr["sl"]),
                            "target": cr["target"],
                            "reason": cr["reason"],
                            "spot": sp,
                            "spot_ctx": sctx,
                        })
                        break

            for ck, info in contracts.items():
                if active is None or ck != active[0]:
                    if info["strat"].position > 0:
                        info["strat"]._clear_active_trade()

        dpnl = round(sum(t["pnl_rupees"] for t in dtr), 2)
        dpts = round(sum(t["pnl_points"] for t in dtr), 2)
        cum_pnl = round(cum_pnl + dpnl, 2)
        wd = datetime.strptime(dstr, "%Y-%m-%d").strftime("%a")
        day_rows.append({
            "date": dstr,
            "weekday": wd,
            "regime": mm.get("regime_label", ""),
            "spot_range": round(float(mm.get("day_range") or 0.0), 1),
            "trades": len(dtr),
            "wins": sum(1 for t in dtr if t["pnl_rupees"] > 0),
            "losses": sum(1 for t in dtr if t["pnl_rupees"] <= 0),
            "pnl_points": dpts,
            "pnl_rupees": dpnl,
            "cum_pnl_rupees": cum_pnl,
        })

    # Reverse trades so newest is at top (matching dashboard convention)
    trades_out = list(reversed(all_trades))
    with open(TRADES_FILE, "w", encoding="utf-8") as f:
        json.dump(trades_out, f, indent=2)

    total_t = len(all_trades)
    wins = sum(1 for t in all_trades if t["pnl_rupees"] > 0)
    losses = total_t - wins
    gw = sum(t["pnl_rupees"] for t in all_trades if t["pnl_rupees"] > 0)
    gl = abs(sum(t["pnl_rupees"] for t in all_trades if t["pnl_rupees"] <= 0))
    gross = round(sum(t["pnl_rupees"] for t in all_trades), 2)
    charges = round(total_t * 60.0, 2)
    net = round(gross - charges, 2)
    pk = eq = dd = 0.0
    for r in day_rows:
        eq += r["pnl_rupees"]
        pk = max(pk, eq)
        dd = max(dd, pk - eq)

    scorecard = {
        "status": "success",
        "from_date": day_rows[0]["date"],
        "to_date": day_rows[-1]["date"],
        "days_count": len(day_rows),
        "total_trades": total_t,
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / total_t * 100.0, 1) if total_t else 0.0,
        "profit_factor": round(gw / gl, 2) if gl > 0 else 9.99,
        "gross_pnl": gross,
        "est_charges": charges,
        "net_pnl": net,
        "max_drawdown": round(dd, 2),
        "green_days": sum(1 for r in day_rows if r["pnl_rupees"] > 0),
        "red_days": sum(1 for r in day_rows if r["pnl_rupees"] < 0),
        "flat_days": sum(1 for r in day_rows if r["pnl_rupees"] == 0),
        "days": day_rows,
    }
    with open(WEEKLY_FILE, "w", encoding="utf-8") as f:
        json.dump(scorecard, f, indent=2)

    with open(MARKET_MAP_FILE, "w", encoding="utf-8") as f:
        json.dump(last_mm, f, indent=2)

    print(f"LOADED {total_t} trades & {len(day_rows)} sessions onto dashboard! Gross=+Rs {gross:,.2f} | Net=+Rs {net:,.2f} | PF={scorecard['profit_factor']}")


if __name__ == "__main__":
    main()
