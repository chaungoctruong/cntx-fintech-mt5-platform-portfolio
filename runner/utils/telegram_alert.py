# -*- coding: utf-8 -*-
"""
Telegram alert & two-way: gửi cảnh báo, nhận lệnh getUpdates. 
Đã nâng cấp: Tự động parse file .env, Logging chi tiết, Bắt lỗi API chuẩn.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]
    logging.warning("Thư viện 'requests' chưa được cài đặt. TelegramReporter sẽ không hoạt động.")

def _get_env_manual() -> dict:
    """Đọc file .env thủ công siêu chuẩn, bất chấp lỗi định dạng BOM của Windows"""
    env_path = Path(r"C:\he_thong_spider\.env")
    env_data = {}
    if env_path.exists():
        try:
            with open(env_path, 'r', encoding='utf-8-sig', errors='ignore') as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith('#') or '=' not in line:
                        continue
                    parts = line.split('=', 1)
                    key = parts[0].strip()
                    value = parts[1].strip().strip('"').strip("'")
                    if value:
                        env_data[key] = value
        except Exception as e:
            logging.error(f"Lỗi đọc file .env thủ công: {e}")
    return env_data

def _default_offset_path() -> Path:
    return Path(__file__).resolve().parent / "telegram_offset.txt"

class TelegramReporter:
    """Gửi tin nhắn và nhận lệnh Telegram. Tự động tìm TELEGRAM_TOKEN, TELEGRAM_CHAT_ID."""

    def __init__(self) -> None:
        # Tự động lấy cấu hình từ OS Env hoặc đọc thủ công từ file .env gốc
        config = _get_env_manual()
        
        self._token = str(
            os.getenv("TELEGRAM_BOT_TOKEN") or 
            os.getenv("TELEGRAM_TOKEN") or 
            config.get("TELEGRAM_BOT_TOKEN") or ""
        ).strip()
        
        self._chat_id = str(
            os.getenv("TELEGRAM_GROUP_REPORT_ID") or 
            os.getenv("TELEGRAM_CHAT_ID") or 
            config.get("TELEGRAM_GROUP_REPORT_ID") or 
            config.get("TELEGRAM_CHAT_ID") or ""
        ).strip()
        
        # Đường dẫn lưu file Offset (Đánh dấu tin nhắn đã đọc)
        offset_env = os.getenv("TELEGRAM_OFFSET_FILE") or config.get("TELEGRAM_OFFSET_FILE")
        self._offset_path = Path(offset_env.strip() if offset_env else _default_offset_path())
        
        self._last_update_id = max(0, self._read_offset() - 1)

    @property
    def token(self) -> str:
        return self._token

    @token.setter
    def token(self, value: str | None) -> None:
        if value is not None and str(value).strip():
            self._token = str(value).strip()

    def send_alert(self, message: str, chat_id: str | None = None, parse_mode: str | None = "HTML") -> bool:
        """Gửi tin nhắn. Trả về True nếu thành công, False nếu thất bại."""
        if not self._token or requests is None:
            logging.error("[Telegram] Thiếu Token hoặc thư viện requests.")
            return False
        
        cid = (chat_id or self._chat_id).strip()
        if not cid or not message.strip():
            return False
            
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        payload = {
            "chat_id": cid,
            "text": message.strip(),
            "disable_web_page_preview": True,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode

        try:
            r = requests.post(url, json=payload, timeout=5)
            if r.status_code == 200:
                return True
            else:
                logging.error(f"[Telegram] Gửi thất bại. Mã lỗi: {r.status_code}, Chi tiết: {r.text}")
                return False
        except Exception as e:
            logging.error(f"[Telegram] Lỗi Exception khi gửi tin: {e}")
            return False

    def _read_offset(self) -> int:
        try:
            if self._offset_path.exists() and self._offset_path.is_file():
                raw = self._offset_path.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    return int(raw)
        except Exception as e:
            logging.warning(f"[Telegram] Không thể đọc file offset: {e}")
        return 0

    def _write_offset(self, offset: int) -> None:
        try:
            self._offset_path.write_text(str(offset), encoding="utf-8")
        except Exception as e:
            logging.error(f"[Telegram] Lỗi ghi file offset: {e}")

    def get_updates(self) -> list:
        """Gọi API getUpdates (timeout=5). Dùng offset để chỉ lấy tin mới nhất."""
        if not self._token or requests is None:
            return []
            
        try:
            url = f"https://api.telegram.org/bot{self._token}/getUpdates"
            params = {"offset": self._last_update_id + 1, "timeout": 5}
            r = requests.get(url, params=params, timeout=10)
            
            if r.status_code != 200:
                logging.error(f"[Telegram] getUpdates HTTP {r.status_code}: {r.text}")
                return []
                
            data = r.json()
            if not isinstance(data, dict) or not data.get("ok"):
                return []
                
            results = data.get("result") or []
            if not isinstance(results, list) or not results:
                return []
                
            # Cập nhật Offset để lần sau không đọc lại tin này
            last_id = max(
                (u.get("update_id") for u in results if isinstance(u, dict)),
                default=self._last_update_id,
            )
            self._last_update_id = int(last_id)
            self._write_offset(self._last_update_id + 1)
            
            return results
        except requests.exceptions.Timeout:
            # Timeout của long-polling là bình thường, ko cần in lỗi rác ra màn hình
            pass
        except Exception as e:
            logging.error(f"[Telegram] Lỗi Exception khi getUpdates: {e}")
            
        return []