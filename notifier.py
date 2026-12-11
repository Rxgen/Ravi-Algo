"""
Lightweight Telegram Bot notifier for Ravi VWAP Quant Terminal.
Uses plain requests against api.telegram.org — zero extra dependencies.
"""

import logging
import requests

logger = logging.getLogger("Notifier")


def send_telegram_message(bot_token: str, chat_id: str, text: str) -> dict:
    token = (bot_token or "").strip()
    cid = str(chat_id or "").strip()
    if not token or not cid:
        return {"status": "skipped", "message": "Telegram Bot Token or Chat ID not configured."}

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": cid,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=8)
        data = resp.json() if resp.content else {}
        if resp.status_code == 200 and data.get("ok"):
            return {"status": "success", "message": "Telegram alert delivered."}
        err = data.get("description") or f"HTTP {resp.status_code}"
        logger.warning(f"Telegram send failed: {err}")
        return {"status": "error", "message": f"Telegram error: {err}"}
    except Exception as e:
        logger.warning(f"Telegram request error: {e}")
        return {"status": "error", "message": f"Telegram error: {e}"}


def send_telegram_photo(bot_token: str, chat_id: str, photo_path: str, caption: str) -> dict:
    """Sends a PNG chart snapshot with formatted HTML caption to Telegram; falls back to text if needed."""
    token = (bot_token or "").strip()
    cid = str(chat_id or "").strip()
    if not token or not cid:
        return {"status": "skipped", "message": "Telegram Bot Token or Chat ID not configured."}

    import os
    if not photo_path or not os.path.isfile(photo_path):
        return send_telegram_message(token, cid, caption)

    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    try:
        with open(photo_path, "rb") as img:
            resp = requests.post(
                url,
                data={
                    "chat_id": cid,
                    "caption": caption[:1024],
                    "parse_mode": "HTML",
                },
                files={"photo": (os.path.basename(photo_path), img, "image/png")},
                timeout=15,
            )
        data = resp.json() if resp.content else {}
        if resp.status_code == 200 and data.get("ok"):
            return {"status": "success", "message": "Telegram chart photo delivered."}
        err = data.get("description") or f"HTTP {resp.status_code}"
        logger.warning(f"Telegram photo failed ({err}); falling back to text.")
        return send_telegram_message(token, cid, caption)
    except Exception as e:
        logger.warning(f"Telegram photo error ({e}); falling back to text.")
        return send_telegram_message(token, cid, caption)
