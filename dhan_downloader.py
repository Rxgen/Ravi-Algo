"""
Dhan HQ v2 Historical NIFTY Spot + Expired Option 1-Min Downloader
------------------------------------------------------------------
Downloads 1-minute NIFTY 50 Spot and Rolling Expired Option candles
(ATM, ITM-1 for CALL & PUT) in 30-day chunks and saves them cleanly to:
    d:\\culture\\algo_dashboard\\data\\archive\\dhan\\

Usage:
    set DHAN_ACCESS_TOKEN=your_dhan_access_token
    python dhan_downloader.py --days 90

Or pass token directly:
    python dhan_downloader.py --token YOUR_ACCESS_TOKEN --days 90

Note: Requires Dhan Data API subscription (~Rs 499/mo) enabled on your Dhan account.
"""

import argparse
import json
import os
import time
from datetime import datetime, timedelta
import pandas as pd
import pytz
import requests

IST = pytz.timezone("Asia/Kolkata")
BASE_URL = "https://api.dhan.co/v2"
OUT_DIR = os.path.join(os.path.dirname(__file__), "data", "archive", "dhan")


def _headers(token: str):
    return {
        "access-token": token.strip(),
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def fetch_spot_1m(token: str, start_dt: datetime, end_dt: datetime) -> pd.DataFrame:
    """Fetches 1-min NIFTY 50 Spot candles from Dhan /v2/charts/intraday in 30-day chunks."""
    frames = []
    cur = start_dt
    while cur < end_dt:
        nxt = min(cur + timedelta(days=29), end_dt)
        payload = {
            "securityId": "13",
            "exchangeSegment": "IDX_I",
            "instrument": "INDEX",
            "interval": "1",
            "fromDate": cur.strftime("%Y-%m-%d 09:15:00"),
            "toDate": nxt.strftime("%Y-%m-%d 15:30:00"),
        }
        resp = requests.post(f"{BASE_URL}/charts/intraday", json=payload, headers=_headers(token), timeout=20)
        if resp.status_code != 200:
            print(f"[SPOT] HTTP {resp.status_code} ({cur.date()} -> {nxt.date()}): {resp.text[:200]}")
        else:
            d = resp.json()
            ts = d.get("timestamp") or []
            if ts:
                df = pd.DataFrame({
                    "datetime": pd.to_datetime(ts, unit="s", utc=True).tz_convert(IST),
                    "open": d.get("open", []),
                    "high": d.get("high", []),
                    "low": d.get("low", []),
                    "close": d.get("close", []),
                    "volume": d.get("volume", [0] * len(ts)),
                })
                frames.append(df)
                print(f"[SPOT] {cur.date()} -> {nxt.date()}: {len(df)} bars")
        cur = nxt + timedelta(days=1)
        time.sleep(0.4)

    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["datetime"]).sort_values("datetime")
    return out


def fetch_rolling_option_1m(
    token: str,
    trading_days: list[str],
    strike_label: str = "ATM",
    opt_type: str = "CALL",
    expiry_flag: str = "WEEK",
    expiry_code: int = 1,
) -> pd.DataFrame:
    """
    Fetches 1-min expired NIFTY option candles from Dhan /v2/charts/rollingoption
    day-by-day for the exact NSE trading dates in spot_df.
    """
    frames = []
    side_key = "ce" if opt_type == "CALL" else "pe"
    ok_days = 0

    for dstr in trading_days:
        payload = {
            "exchangeSegment": "NSE_FNO",
            "interval": "1",
            "securityId": 13,
            "instrument": "OPTIDX",
            "expiryFlag": expiry_flag,
            "expiryCode": expiry_code,
            "strike": strike_label,
            "drvOptionType": opt_type,
            "requiredData": ["open", "high", "low", "close", "volume", "oi", "spot", "strike"],
            "fromDate": dstr,
            "toDate": dstr,
        }
        for attempt in range(2):
            resp = requests.post(f"{BASE_URL}/charts/rollingoption", json=payload, headers=_headers(token), timeout=20)
            if resp.status_code == 429:
                time.sleep(1.5)
                continue
            break

        if resp.status_code != 200:
            continue
        raw = resp.json()
        leg = (raw.get("data") or {}).get(side_key) or {}
        ts = leg.get("timestamp") or []
        if ts:
            df = pd.DataFrame({
                "datetime": pd.to_datetime(ts, unit="s", utc=True).tz_convert(IST),
                "open": leg.get("open", []),
                "high": leg.get("high", []),
                "low": leg.get("low", []),
                "close": leg.get("close", []),
                "volume": leg.get("volume", [0] * len(ts)),
                "oi": leg.get("oi", [0] * len(ts)),
                "spot": leg.get("spot", [0.0] * len(ts)),
                "strike": leg.get("strike", [0.0] * len(ts)),
            })
            frames.append(df)
            ok_days += 1
        time.sleep(0.22)

    print(f"[{opt_type} {strike_label}] Downloaded {ok_days}/{len(trading_days)} sessions")
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["datetime"]).sort_values("datetime")
    return out


def main():
    parser = argparse.ArgumentParser(description="Download 2-3 months of NIFTY Spot + Expired Option 1m data from Dhan HQ v2.")
    parser.add_argument("--token", default=os.environ.get("DHAN_ACCESS_TOKEN", ""), help="Dhan HQ v2 Access Token")
    parser.add_argument("--days", type=int, default=90, help="Number of calendar days back (default: 90)")
    args = parser.parse_args()

    if not args.token.strip():
        print("ERROR: Provide your Dhan Access Token via --token <TOKEN> or DHAN_ACCESS_TOKEN env var.")
        return

    os.makedirs(OUT_DIR, exist_ok=True)
    end_dt = datetime.now(IST)
    start_dt = end_dt - timedelta(days=max(1, args.days))

    print(f"Downloading NIFTY 1m data from {start_dt.date()} to {end_dt.date()} -> {OUT_DIR}")

    spot_path = os.path.join(OUT_DIR, "NIFTY50_SPOT_1m.csv")
    if os.path.isfile(spot_path) and os.path.getsize(spot_path) > 100_000:
        spot_df = pd.read_csv(spot_path)
        spot_df["datetime"] = pd.to_datetime(spot_df["datetime"])
        print(f"[SPOT] Reusing existing {len(spot_df):,} bars from {spot_path}")
    else:
        spot_df = fetch_spot_1m(args.token, start_dt, end_dt)
        if not spot_df.empty:
            spot_df.to_csv(spot_path, index=False)

    saved = ["NIFTY50_SPOT_1m.csv"] if not spot_df.empty else []
    trading_days = sorted(spot_df["datetime"].dt.strftime("%Y-%m-%d").unique().tolist()) if not spot_df.empty else []
    print(f"Found {len(trading_days)} trading sessions ({trading_days[0] if trading_days else '?'} -> {trading_days[-1] if trading_days else '?'})")

    # ATM CE/PE + ITM-1 (ATM-1 for CALL, ATM+1 for PUT)
    combos = [
        ("ATM", "CALL", "NIFTY_ROLLING_ATM_CE_1m.csv"),
        ("ATM", "PUT", "NIFTY_ROLLING_ATM_PE_1m.csv"),
        ("ATM-1", "CALL", "NIFTY_ROLLING_ITM1_CE_1m.csv"),
        ("ATM+1", "PUT", "NIFTY_ROLLING_ITM1_PE_1m.csv"),
    ]
    total_rows = len(spot_df)
    for stk_lbl, otype, fname in combos:
        df = fetch_rolling_option_1m(args.token, trading_days, strike_label=stk_lbl, opt_type=otype)
        if not df.empty:
            df.to_csv(os.path.join(OUT_DIR, fname), index=False)
            saved.append(fname)
            total_rows += len(df)

    manifest = {
        "source": "dhan_hq_v2",
        "archived_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
        "from_date": str(start_dt.date()),
        "to_date": str(end_dt.date()),
        "files_count": len(saved),
        "total_1m_candles": int(total_rows),
        "files": saved,
    }
    with open(os.path.join(OUT_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    print(f"\nDONE! Saved {len(saved)} CSV files ({total_rows:,} total 1m candles) to {OUT_DIR}")


if __name__ == "__main__":
    main()
