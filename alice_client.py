"""
Alice Blue API Integration Wrapper using pya3 + ANT OAuth SSO flow.
Handles both OAuth App (App Key + App Secret + Auth Code) and Personal API Key authentication,
market data fetching, and order placement.
"""

import hashlib
import logging
import os
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timedelta
import pandas as pd
import pytz
import requests
from pya3 import Aliceblue, Instrument, TransactionType, OrderType, ProductType

logger = logging.getLogger("AliceClient")
IST = pytz.timezone('Asia/Kolkata')
NFO_CSV_PATH = os.path.join(os.path.dirname(__file__), "NFO.csv")


class AliceClient:
    def __init__(self, user_id="", api_key="", app_key=""):
        self.user_id = user_id.strip().upper()
        self.api_key = api_key.strip()
        self.app_key = app_key.strip()
        self.alice = None
        self.is_connected = False
        self.session_id = None
        self.profile = None
        self.balance = 0.0

    @staticmethod
    def extract_auth_params(raw_input: str):
        """Extracts authCode and optional userId whether pasted as raw code or full redirect URL."""
        val = (raw_input or "").strip()
        user_id = None
        if "authCode=" in val:
            try:
                parsed = urlparse(val)
                qs = parse_qs(parsed.query)
                if "userId" in qs and qs["userId"]:
                    user_id = qs["userId"][0].strip().upper()
                if "authCode" in qs and qs["authCode"]:
                    return qs["authCode"][0].strip(), user_id
            except Exception:
                pass
            part = val.split("authCode=", 1)[1]
            return part.split("&", 1)[0].strip(), user_id
        return val, user_id

    @staticmethod
    def extract_auth_code(raw_input: str) -> str:
        code, _ = AliceClient.extract_auth_params(raw_input)
        return code

    def _hydrate_account(self):
        """Fetches profile and margin balance once session_id is active."""
        try:
            profile_resp = self.alice.get_profile()
            if isinstance(profile_resp, dict):
                if profile_resp.get("stat") == "Not_Ok":
                    return False, profile_resp.get("emsg", "Invalid or expired session")
                self.profile = profile_resp
        except Exception as e:
            logger.warning(f"Failed to fetch profile: {e}")

        try:
            balance_resp = self.alice.get_balance()
            if isinstance(balance_resp, list) and len(balance_resp) > 0:
                self.balance = float(balance_resp[0].get("net", 0.0) or 0.0)
            elif isinstance(balance_resp, dict):
                self.balance = float(balance_resp.get("net", 0.0) or 0.0)
        except Exception as e:
            logger.warning(f"Failed to fetch balance: {e}")

        return True, "Ok"

    def connect_with_session(self, user_id: str, api_key: str, session_id: str):
        """Restores an already-issued session_id for the current trading day."""
        self.user_id = user_id.strip().upper()
        self.api_key = api_key.strip()
        self.session_id = session_id.strip()
        if not self.user_id or not self.session_id:
            return {"status": "error", "message": "User ID and session ID required"}

        self.alice = Aliceblue(user_id=self.user_id, api_key=self.api_key, session_id=self.session_id)
        ok, msg = self._hydrate_account()
        if ok:
            self.is_connected = True
            return {
                "status": "success",
                "message": f"Restored Alice Blue session ({self.user_id})",
                "user_id": self.user_id,
                "session_id": self.session_id,
                "balance": self.balance
            }
        self.is_connected = False
        self.session_id = None
        return {"status": "error", "message": msg}

    def connect_with_auth_code(self, user_id: str, api_secret: str, auth_code_or_url: str, app_key: str = ""):
        """
        Authenticates using the Alice Blue OAuth App flow:
        SHA-256(userId + authCode + apiSecret) -> getUserDetails -> userSession.
        """
        self.user_id = user_id.strip().upper()
        self.api_key = api_secret.strip()
        if app_key:
            self.app_key = app_key.strip()

        auth_code, url_user_id = self.extract_auth_params(auth_code_or_url)
        if url_user_id:
            self.user_id = url_user_id
        if auth_code.lower().startswith("http"):
            return {
                "status": "error",
                "message": "The URL you pasted does not contain 'authCode='. If ant.aliceblueonline.com cleared the URL, set your App Redirect URL to http://127.0.0.1:8000/api/alice/callback for 1-click auto-connect."
            }
        if not self.user_id or not self.api_key or not auth_code:
            return {"status": "error", "message": "User ID, App Secret Key, and Auth Code are all required"}

        checksum = hashlib.sha256(f"{self.user_id}{auth_code}{self.api_key}".encode("utf-8")).hexdigest()
        logger.info(f"OAuth checkSum prepared for user={self.user_id}, authCode_len={len(auth_code)}, secret_len={len(self.api_key)}")
        endpoints = [
            "https://a3.aliceblueonline.com/open-api/od/v1/vendor/getUserDetails",
            "https://ant.aliceblueonline.com/rest/AliceBlueAPIService/sso/getUserDetails"
        ]

        last_err = "Authentication failed"
        for url in endpoints:
            try:
                resp = requests.post(url, json={"checkSum": checksum}, timeout=12)
                data = resp.json()
                if isinstance(data, dict) and data.get("stat") == "Ok" and data.get("userSession"):
                    self.session_id = data["userSession"]
                    self.alice = Aliceblue(user_id=self.user_id, api_key=self.api_key, session_id=self.session_id)
                    self.is_connected = True
                    self._hydrate_account()
                    return {
                        "status": "success",
                        "message": f"Successfully connected to Alice Blue ({self.user_id})",
                        "user_id": self.user_id,
                        "session_id": self.session_id,
                        "balance": self.balance
                    }
                elif isinstance(data, dict):
                    last_err = data.get("emsg") or str(data)
            except Exception as ex:
                last_err = str(ex)

        self.is_connected = False
        return {"status": "error", "message": f"Alice Blue OAuth error: {last_err}"}

    def connect(self, user_id=None, api_key=None):
        """Attempts direct login using Personal API Key (pya3 get_session_id)."""
        if user_id:
            self.user_id = user_id.strip().upper()
        if api_key:
            self.api_key = api_key.strip()

        if not self.user_id or not self.api_key:
            return {"status": "error", "message": "User ID and API Key are required"}

        try:
            self.alice = Aliceblue(user_id=self.user_id, api_key=self.api_key)
            session_resp = self.alice.get_session_id()

            if isinstance(session_resp, dict) and session_resp.get("stat") == "Ok" and session_resp.get("sessionID"):
                self.session_id = session_resp.get("sessionID")
                self.is_connected = True
                self._hydrate_account()
                return {
                    "status": "success",
                    "message": f"Successfully connected to Alice Blue ({self.user_id})",
                    "user_id": self.user_id,
                    "session_id": self.session_id,
                    "balance": self.balance
                }
            else:
                msg = session_resp.get("emsg", "Authentication failed.") if isinstance(session_resp, dict) else str(session_resp)
                if "API key not available" in msg:
                    msg = "Alice Blue returned 'API key not available'. If using an App Key & App Secret, click '1. Login on Alice Blue' above and paste the Auth Code / Redirect URL."
                self.is_connected = False
                return {"status": "error", "message": msg}

        except Exception as ex:
            self.is_connected = False
            return {"status": "error", "message": f"Connection exception: {str(ex)}"}

    def _ensure_nfo_master(self, force_refresh: bool = False):
        """Ensures NFO.csv contract master exists locally and is reasonably fresh."""
        needs_download = force_refresh or not os.path.exists(NFO_CSV_PATH)
        if not needs_download:
            mtime = datetime.fromtimestamp(os.path.getmtime(NFO_CSV_PATH))
            if (datetime.now() - mtime) > timedelta(hours=12):
                needs_download = True
        if needs_download:
            try:
                url = "https://v2api.aliceblueonline.com/restpy/static/contract_master/NFO.csv"
                resp = requests.get(url, timeout=20)
                if resp.status_code == 200 and len(resp.text) > 1000:
                    with open(NFO_CSV_PATH, "w", encoding="utf-8") as f:
                        f.write(resp.text)
            except Exception as e:
                logger.warning(f"Failed refreshing NFO.csv: {e}")

    def resolve_nfo_instrument(self, symbol="NIFTY", strike=25850, option_type="CE", expiry_date=None):
        """
        Resolves the nearest active NFO option contract from NFO.csv without pya3's buggy wrapper.
        Returns (Instrument, display_name, lot_size) or (None, fallback_name, None).
        """
        sym = (symbol or "NIFTY").strip().upper()
        opt = (option_type or "CE").strip().upper()
        stk = float(strike)
        fallback_name = f"{sym} {int(stk) if stk.is_integer() else stk} {opt}"

        self._ensure_nfo_master()
        if not os.path.exists(NFO_CSV_PATH):
            return None, fallback_name, None

        try:
            df = pd.read_csv(NFO_CSV_PATH)
            today_str = datetime.now(IST).strftime("%Y-%m-%d")
            matches = df[
                (df["Symbol"] == sym)
                & (df["Strike Price"] == stk)
                & (df["Option Type"] == opt)
                & (df["Expiry Date"] >= today_str)
            ].copy()

            if expiry_date:
                exp_matches = matches[matches["Expiry Date"] == str(expiry_date)]
                if not exp_matches.empty:
                    matches = exp_matches

            if matches.empty:
                return None, fallback_name, None

            row = matches.sort_values("Expiry Date").iloc[0]
            inst = Instrument(
                exchange="NFO",
                token=int(row["Token"]),
                symbol=str(row["Symbol"]),
                name=str(row["Trading Symbol"]),
                expiry=str(row["Expiry Date"]),
                lot_size=int(row["Lot Size"]),
            )
            display_name = str(row.get("Formatted Ins Name") or fallback_name)
            return inst, display_name, int(row["Lot Size"])
        except Exception as e:
            logger.error(f"Error resolving NFO instrument: {e}")
            return None, fallback_name, None

    def get_scrip_info(self, instrument):
        """Fetches live quote summary (LTP, TradeVolume, High, Low, VWAP) from Alice Blue."""
        if not self.is_connected or not self.alice or not instrument:
            return None
        try:
            resp = self.alice.get_scrip_info(instrument)
            if isinstance(resp, dict) and resp.get("stat") == "Ok":
                return resp
            return None
        except Exception as e:
            logger.warning(f"get_scrip_info error: {e}")
            return None

    def get_instrument(self, symbol="NIFTY", expiry_date=None, strike=None, is_ce=True, is_fut=False):
        """Finds option or futures instrument object for NFO."""
        if not is_fut and strike is not None:
            inst, _, _ = self.resolve_nfo_instrument(symbol, strike, "CE" if is_ce else "PE", expiry_date)
            if inst is not None:
                return inst
        if not self.is_connected or not self.alice:
            return None
        try:
            if is_fut:
                return self.alice.get_instrument_for_fno(exch="NFO", symbol=symbol, expiry_date=expiry_date, is_fut=True)
            return self.alice.get_instrument_for_fno(exch="NFO", symbol=symbol, expiry_date=expiry_date, is_fut=False, strike=strike, is_CE=is_ce)
        except Exception as e:
            logger.error(f"Error fetching instrument: {e}")
            return None

    def get_historical_candles(self, instrument, from_dt=None, to_dt=None, interval="3", indices=False):
        """
        Fetches real 1-minute historical candles from Alice Blue ChartAPIService (a3 OAuth endpoint)
        and resamples them into exact NSE 3-minute OHLCV candles when interval == '3'.
        """
        if not self.is_connected or not self.session_id or not instrument:
            return pd.DataFrame()

        now = datetime.now(IST)
        if to_dt is None:
            to_dt = now
        if from_dt is None:
            from_dt = now - timedelta(days=7)

        try:
            url = "https://a3.aliceblueonline.com/open-api/od/ChartAPIService/api/chart/history"
            headers = {
                "Authorization": f"Bearer {self.session_id}",
                "Content-Type": "application/json",
            }
            exch_str = f"{instrument.exchange}::index" if indices else str(instrument.exchange)
            req_res = "D" if str(interval).upper() == "D" else "1"
            payload = {
                "token": str(instrument.token),
                "exchange": exch_str,
                "from": str(int(from_dt.timestamp() * 1000)),
                "to": str(int(to_dt.timestamp() * 1000)),
                "resolution": req_res,
            }
            resp = requests.post(url, json=payload, headers=headers, timeout=15)
            data = resp.json()
            if not isinstance(data, dict) or data.get("stat") != "Ok" or not data.get("result"):
                return pd.DataFrame()

            df = pd.DataFrame(data["result"])
            if "time" in df.columns:
                df.rename(columns={"time": "datetime"}, inplace=True)
            df["datetime"] = pd.to_datetime(df["datetime"])
            if df["datetime"].dt.tz is None:
                df["datetime"] = df["datetime"].dt.tz_localize(IST)
            else:
                df["datetime"] = df["datetime"].dt.tz_convert(IST)

            for col in ["open", "high", "low", "close", "volume"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")

            df.sort_values("datetime", inplace=True)
            df.dropna(subset=["open", "high", "low", "close"], inplace=True)

            if str(interval) == "3":
                hm = df["datetime"].dt.hour * 60 + df["datetime"].dt.minute
                df = df[(hm >= 555) & (hm < 930)].copy()
                if df.empty:
                    return pd.DataFrame()
                df = (
                    df.set_index("datetime")
                    .resample("3min", label="left", closed="left")
                    .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
                    .dropna(subset=["open", "high", "low", "close"])
                    .reset_index()
                )

            df.reset_index(drop=True, inplace=True)
            return df

        except Exception as e:
            logger.error(f"Error fetching historical candles: {e}")
            return pd.DataFrame()

    def place_order(self, instrument, action="BUY", price=0.0, qty=65, order_type="LIMIT"):
        """Places live order to exchange via Alice Blue ANT API."""
        if not self.is_connected or not self.alice:
            return {"status": "error", "message": "Not connected to Alice Blue"}

        try:
            tt = TransactionType.Buy if action.upper() == "BUY" else TransactionType.Sell
            ot = OrderType.Limit if order_type.upper() == "LIMIT" else OrderType.Market

            resp = self.alice.place_order(
                transaction_type=tt,
                instrument=instrument,
                quantity=int(qty),
                order_type=ot,
                product_type=ProductType.Intraday,
                price=float(price) if ot == OrderType.Limit else 0.0
            )
            return {"status": "success", "response": resp}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def cancel_order(self, order_id):
        """Cancels an open order."""
        if not self.is_connected or not self.alice:
            return {"status": "error", "message": "Not connected"}
        try:
            resp = self.alice.cancel_order(order_id)
            return {"status": "success", "response": resp}
        except Exception as e:
            return {"status": "error", "message": str(e)}
