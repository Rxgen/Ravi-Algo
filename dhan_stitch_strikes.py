"""
Downloads surrounding Dhan rollingoption offsets (ATM-3..ATM+2 for CE, ATM-2..ATM+3 for PE)
so that every strike is stitched continuously by exact `strike` number across intraday moves
(eliminating rolling-ATM strike-hop artifacts).
"""

import argparse
import os
import time
import pandas as pd
import pytz
import requests

IST = pytz.timezone("Asia/Kolkata")
BASE_URL = "https://api.dhan.co/v2"
OUT_DIR = os.path.join(os.path.dirname(__file__), "data", "archive", "dhan")


def fetch_offset(token: str, trading_days: list[str], strike_label: str, opt_type: str, fname: str):
    out_path = os.path.join(OUT_DIR, fname)
    if os.path.isfile(out_path) and os.path.getsize(out_path) > 500_000:
        print(f"[{opt_type} {strike_label}] Already exists ({fname}), skipping.")
        return

    headers = {
        "access-token": token.strip(),
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    side_key = "ce" if opt_type == "CALL" else "pe"
    frames = []
    ok = 0

    for dstr in trading_days:
        payload = {
            "exchangeSegment": "NSE_FNO",
            "interval": "1",
            "securityId": 13,
            "instrument": "OPTIDX",
            "expiryFlag": "WEEK",
            "expiryCode": 1,
            "strike": strike_label,
            "drvOptionType": opt_type,
            "requiredData": ["open", "high", "low", "close", "volume", "oi", "spot", "strike"],
            "fromDate": dstr,
            "toDate": dstr,
        }
        for _ in range(3):
            resp = requests.post(f"{BASE_URL}/charts/rollingoption", json=payload, headers=headers, timeout=20)
            if resp.status_code == 429:
                time.sleep(1.5)
                continue
            break
        if resp.status_code == 200:
            leg = (resp.json().get("data") or {}).get(side_key) or {}
            ts = leg.get("timestamp") or []
            if ts:
                frames.append(pd.DataFrame({
                    "datetime": pd.to_datetime(ts, unit="s", utc=True).tz_convert(IST),
                    "open": leg.get("open", []),
                    "high": leg.get("high", []),
                    "low": leg.get("low", []),
                    "close": leg.get("close", []),
                    "volume": leg.get("volume", [0] * len(ts)),
                    "oi": leg.get("oi", [0] * len(ts)),
                    "spot": leg.get("spot", [0.0] * len(ts)),
                    "strike": leg.get("strike", [0.0] * len(ts)),
                }))
                ok += 1
        time.sleep(0.18)

    if frames:
        df = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["datetime", "strike"]).sort_values("datetime")
        df.to_csv(out_path, index=False)
        print(f"[{opt_type} {strike_label}] Saved {ok}/{len(trading_days)} sessions ({len(df):,} bars) -> {fname}")
    else:
        print(f"[{opt_type} {strike_label}] No data returned.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", required=True)
    args = parser.parse_args()

    spot = pd.read_csv(os.path.join(OUT_DIR, "NIFTY50_SPOT_1m.csv"))
    spot["datetime"] = pd.to_datetime(spot["datetime"])
    trading_days = sorted(spot["datetime"].dt.strftime("%Y-%m-%d").unique().tolist())

    # Download extra offsets so we have continuous fixed-strike coverage across +/- 150-200 pt moves
    extras = [
        ("ATM-3", "CALL", "NIFTY_ROLLING_ITM3_CE_1m.csv"),
        ("ATM-2", "CALL", "NIFTY_ROLLING_ITM2_CE_1m.csv"),
        ("ATM+1", "CALL", "NIFTY_ROLLING_OTM1_CE_1m.csv"),
        ("ATM+2", "CALL", "NIFTY_ROLLING_OTM2_CE_1m.csv"),
        ("ATM-2", "PUT", "NIFTY_ROLLING_OTM2_PE_1m.csv"),
        ("ATM-1", "PUT", "NIFTY_ROLLING_OTM1_PE_1m.csv"),
        ("ATM+2", "PUT", "NIFTY_ROLLING_ITM2_PE_1m.csv"),
        ("ATM+3", "PUT", "NIFTY_ROLLING_ITM3_PE_1m.csv"),
    ]
    for stk_lbl, otype, fn in extras:
        fetch_offset(args.token, trading_days, stk_lbl, otype, fn)

    print("ALL OFFSETS DOWNLOADED!")


if __name__ == "__main__":
    main()
