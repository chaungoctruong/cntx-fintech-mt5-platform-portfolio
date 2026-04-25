# -*- coding: utf-8 -*-

"""MANDATORY: Read repository-root AGENTS.md before editing architecture, monitoring behavior, or execution behavior."""

from __future__ import annotations
import asyncio
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

from redis import asyncio as redis_asyncio
from redis.exceptions import TimeoutError as RedisTimeoutError

try:
    from .utils.telegram_alert import TelegramReporter
except Exception:
    try:
        from utils.telegram_alert import TelegramReporter
    except Exception:
        TelegramReporter = None

try:
    from dotenv import load_dotenv
except Exception:
    load_dotenv = None

_THIS_DIR = Path(__file__).resolve().parent
_APP_DIR = _THIS_DIR / "app"
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

try:
    from shared.config import find_env_file, load_env as load_shared_env
except Exception:
    find_env_file = None
    load_shared_env = None

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
log = logging.getLogger("EngineerMonitor")

def _load_env_legacy() -> None:
    p = _THIS_DIR.parent / ".env"
    if not p.is_file():
        p = _THIS_DIR / ".env"
    if p.exists() and load_dotenv is not None:
        load_dotenv(str(p), override=True)
        log.info(f"✅ [THÁM TỬ] ĐÃ NẠP FILE .ENV GỐC TẠI: {p}")
    else:
        log.error(f"⚠️ [THÁM TỬ] KHÔNG THẤY FILE .ENV TẠI: {p}")

def _load_env() -> None:
    env_path = find_env_file() if callable(find_env_file) else None
    if callable(load_shared_env):
        load_shared_env(override=True)
        if env_path:
            log.info("Loaded .env from %s", env_path)
        else:
            log.warning("Khong tim thay file .env gan repo root hien tai.")
        return

    if env_path and load_dotenv is not None:
        load_dotenv(str(env_path), override=True)
        log.info("Loaded .env from %s", env_path)
        return

    _load_env_legacy()


_load_env()

def _env(name: str, default: str) -> str:
    return str(os.getenv(name, default) or default).strip()

def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except Exception:
        return default

REDIS_URL = _env("REDIS_URL", "redis://127.0.0.1:6379/0")
TELEMETRY_PREFIX = _env("MONITOR_TELEMETRY_PREFIX", "telemetry:profile:").rstrip(":") + ":"
HEARTBEAT_STALE_SEC = max(60, _env_int("MONITOR_HEARTBEAT_STALE_SEC", 90))
SCAN_INTERVAL_SEC = max(30, _env_int("MONITOR_SCAN_INTERVAL_SEC", 60))
RESTART_RATE_MAX = max(
    max(1, _env_int("MONITOR_RESTART_RATE_MIN", 2)),
    _env_int("MONITOR_RESTART_RATE_MAX", 5),
)
RESTART_INTERVAL_SEC = 1.0
MGET_BATCH_SIZE = min(5000, max(100, _env_int("MONITOR_MGET_BATCH_SIZE", 1000)))
COMMAND_STREAM_KEY = _env("MT5_COMMAND_STREAM_KEY", "stream:mt5:commands")
RUNNING_SET_KEY = _env("MONITOR_RUNNING_SET_KEY", "").strip() or None
TELEGRAM_REPORT_INTERVAL_SEC = max(3600, _env_int("MONITOR_TELEGRAM_REPORT_INTERVAL_SEC", 4 * 3600))

LOG_BASE_DIR = Path(__file__).resolve().parents[1]
WORKER_LOG_DIR = _env("WORKER_LOG_DIR", "").strip() or str(LOG_BASE_DIR)

PROFILE_ID_RE = re.compile(r"[a-zA-Z0-9_\-]{8,}")

def _extract_profile_id_from_cmdline(cmdline: list[str] | None) -> str | None:
    if not cmdline:
        return None
    full = " ".join(str(x) for x in cmdline)
    for part in cmdline:
        s = str(part).strip()
        if "PROFILE_ID" in s and "=" in s:
            _, _, v = s.partition("=")
            v = v.strip().strip('"').strip("'")
            if v and PROFILE_ID_RE.match(v):
                return v
    if "prof_" in full.lower():
        for m in PROFILE_ID_RE.finditer(full):
            cand = m.group(0)
            if "prof_" in cand.lower() or len(cand) >= 16:
                return cand
    return None

def _extract_profile_id_from_environ(environ: dict[str, str] | None) -> str | None:
    if not environ:
        return None
    v = (environ.get("PROFILE_ID") or "").strip()
    return v if v and PROFILE_ID_RE.match(v) else None

def build_process_profile_map() -> set[str]:
    live: set[str] = set()
    if not psutil:
        return live
    try:
        for proc in psutil.process_iter(attrs=["pid", "name", "cmdline", "environ"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if "python" not in name and "pythonw" not in name:
                    continue
                pid = proc.info.get("pid")
                if pid is None:
                    continue
                profile_id = _extract_profile_id_from_environ(proc.info.get("environ"))
                if not profile_id:
                    profile_id = _extract_profile_id_from_cmdline(proc.info.get("cmdline"))
                if profile_id:
                    live.add(profile_id)
            except (psutil.NoSuchProcess, psutil.AccessDenied, TypeError, KeyError):
                continue
    except Exception as e:
        log.warning("build_process_profile_map error: %s", e)
    return live

async def get_expected_running_profile_ids(redis: redis_asyncio.Redis) -> list[str]:
    if RUNNING_SET_KEY:
        try:
            members = await redis.smembers(RUNNING_SET_KEY)
            return [str(m).strip() for m in members if str(m).strip()]
        except Exception as e:
            log.warning("get_expected_running_profile_ids set error: %s", e)
            return []
    prefix = TELEMETRY_PREFIX
    plen = len(prefix)
    profile_ids: list[str] = []
    cursor = 0
    while True:
        cursor, keys = await redis.scan(cursor=cursor or 0, match=f"{prefix}*", count=500)
        for k in keys:
            k = str(k)
            if k.startswith(prefix):
                pid = k[plen:].strip()
                if pid:
                    profile_ids.append(pid)
        if cursor == 0:
            break
    return profile_ids

async def fetch_heartbeat_ts_batch(
    redis: redis_asyncio.Redis,
    profile_ids: list[str],
    batch_size: int = MGET_BATCH_SIZE,
) -> dict[str, int | None]:
    result: dict[str, int | None] = {}
    keys = [f"{TELEMETRY_PREFIX}{pid}" for pid in profile_ids]
    for i in range(0, len(keys), batch_size):
        batch_keys = keys[i : i + batch_size]
        batch_ids = profile_ids[i : i + batch_size]
        try:
            pipe = redis.pipeline()
            for k in batch_keys:
                pipe.get(k)
            values = await pipe.execute()
        except Exception as e:
            log.warning("fetch_heartbeat_ts_batch pipeline error: %s", e)
            for pid in batch_ids:
                result[pid] = None
            continue
        for pid, val in zip(batch_ids, values):
            ts = None
            if val:
                try:
                    obj = json.loads(val) if isinstance(val, str) else val
                    if isinstance(obj, dict):
                        ts = obj.get("ts")
                        if ts is not None:
                            ts = int(ts)
                except Exception:
                    pass
            result[pid] = ts
    return result

def classify_dead(
    expected_profile_ids: list[str],
    live_profile_ids: set[str],
    heartbeat_ts: dict[str, int | None],
    now_ts: int,
    stale_sec: int,
) -> list[str]:
    dead: list[str] = []
    for pid in expected_profile_ids:
        if pid not in live_profile_ids:
            dead.append(pid)
            continue
        ts = heartbeat_ts.get(pid)
        if ts is None or (now_ts - ts) > stale_sec:
            dead.append(pid)
    return dead

async def run_restart_publisher(
    redis: redis_asyncio.Redis,
    queue: asyncio.Queue[str | None],
    stream_key: str,
    rate_max: int,
    interval_sec: float,
) -> None:
    while True:
        try:
            await asyncio.sleep(interval_sec)
        except asyncio.CancelledError:
            break
        n = 0
        limit = rate_max
        while n < limit:
            try:
                try:
                    profile_id = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if profile_id is None:
                    return
                payload = {
                    "cmd_type": "restart_bot",
                    "profile_id": profile_id,
                    "mode": "restart",
                    "cmd_id": f"monitor-restart-{profile_id}-{int(time.time() * 1000)}",
                    "created_at": int(time.time()),
                }
                await redis.xadd(stream_key, {"payload": json.dumps(payload, ensure_ascii=False)})
                n += 1
                if n >= rate_max:
                    break
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("restart_publisher XADD error: %s", e)
                break

async def run_scan_cycle(
    redis: redis_asyncio.Redis,
    restart_queue: asyncio.Queue[str | None],
) -> tuple[int, int, int]:
    now_ts = int(time.time())
    live_profile_ids = await asyncio.to_thread(build_process_profile_map)
    expected_ids = await get_expected_running_profile_ids(redis)
    if not expected_ids:
        return 0, 0, 0
    heartbeat_ts = await fetch_heartbeat_ts_batch(redis, expected_ids, MGET_BATCH_SIZE)
    dead = classify_dead(expected_ids, live_profile_ids, heartbeat_ts, now_ts, HEARTBEAT_STALE_SEC)
    alive = len(expected_ids) - len(dead)
    enqueued = 0
    for pid in dead:
        try:
            restart_queue.put_nowait(pid)
            enqueued += 1
        except asyncio.QueueFull:
            log.warning("MONITOR: restart queue full, dropped profile_id=%s", pid)
    return alive, len(dead), enqueued


def _diagnose_account(account_id: str) -> str:
    """Đọc 5 dòng cuối worker_account_{account_id}.log, phân tích lỗi, trả về thông báo HTML tiếng Việt."""
    try:
        account_id = (account_id or "").strip()
        if not account_id:
            return "<b>Chẩn đoán</b>: Thiếu account_id."
        base = Path(WORKER_LOG_DIR)
        log_path = base / f"worker_account_{account_id}.log"
        if not log_path.exists() or not log_path.is_file():
            return f"<b>Chẩn đoán account {account_id}</b>: Không tìm thấy file log."
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return f"<b>Chẩn đoán account {account_id}</b>: Không đọc được file."
        lines = [l.strip() for l in text.splitlines() if l.strip()][-5:]
        if not lines:
            return f"<b>Chẩn đoán account {account_id}</b>: File log trống."
        last_block = "\n".join(lines).lower()
        diagnoses = []
        if "connectionrefused" in last_block or "connection refused" in last_block:
            diagnoses.append("❌ Kết nối bị từ chối (Broker/MT5 không phản hồi)")
        if "invalid login" in last_block or "invalid password" in last_block or "login failed" in last_block:
            diagnoses.append("❌ Đăng nhập thất bại (Sai mật khẩu / tài khoản)")
        if "timeout" in last_block or "timed out" in last_block:
            diagnoses.append("⏱ Timeout (Mạng chậm hoặc Broker quá tải)")
        if "trade successful" in last_block or "trade done" in last_block or "đã đặt lệnh" in last_block:
            diagnoses.append("✅ Giao dịch thành công")
        if not diagnoses:
            diagnoses.append("📋 Chưa xác định được lỗi rõ ràng từ 5 dòng cuối")
        head = f"<b>🔍 Chẩn đoán account {account_id}</b>"
        body = "\n".join(f"• {d}" for d in diagnoses)
        escaped = "\n".join(lines[-5:]).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        tail = "<i>5 dòng cuối log:</i>\n<code>" + escaped + "</code>"
        return f"{head}\n\n{body}\n\n{tail}"
    except Exception:
        return "<b>Chẩn đoán</b>: Lỗi khi phân tích log."


def _report_system_status_to_telegram(chat_id: str | None = None) -> None:
    try:
        if TelegramReporter is None:
            return
        mt5_count = 0
        workers_count = 0
        all_py_count = 0
        ram_percent = 0.0
        if psutil:
            try:
                for proc in psutil.process_iter(attrs=["name", "cmdline"]):
                    try:
                        info = proc.info or {}
                        name = str(info.get("name") or "").strip().lower()
                        cmdline_list = info.get("cmdline") or []
                        cmdline_str = " ".join(str(x) for x in cmdline_list).lower()
                        if name == "terminal64.exe":
                            mt5_count += 1
                        elif "python" in name or "pythonw" in name:
                            all_py_count += 1
                            if "worker" in cmdline_str:
                                workers_count += 1
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                    except Exception:
                        continue
                mem = psutil.virtual_memory()
                ram_percent = float(getattr(mem, "percent", 0) or 0)
            except Exception:
                pass
        managers = max(0, all_py_count - workers_count)
        status = "Ổn định 🟢" if ram_percent < 90 else "Cảnh báo RAM 🔴"
        msg = (
            "📊 <b>BÁO CÁO HỆ THỐNG SPIDER AI WINDOWNS SERVER</b>\n"
            f"• <b>MT5:</b> {mt5_count}\n"
            f"• <b>Worker:</b> {workers_count}\n"
            f"• <b>Bàn chỉ huy:</b> {managers}\n"
            f"• <b>RAM VPS:</b> {ram_percent:.1f}%\n"
            f"• <b>Trạng thái:</b> {status}"
        )
        reporter = TelegramReporter()
        reporter.send_alert(msg, chat_id=chat_id, parse_mode="HTML")
        log.info("✅ Đã gửi báo cáo trạng thái thành công!")
    except Exception as e:
        log.error(f"❌ Lỗi sập hàm báo cáo: {e}")


async def run_telegram_command_listener():
    try:
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
        reporter = TelegramReporter()
        reporter.token = bot_token
        if not reporter.token:
            log.error("❌ [HỆ THỐNG] Vẫn không thấy Token dù đã ép nạp!")
            return

        log.info("🚀 [TELEGRAM] Đã cắm điện bộ lắng nghe!")
        while True:
            try:
                updates = await asyncio.to_thread(reporter.get_updates)
                for update in updates:
                    msg = update.get("message", {})
                    text = (msg.get("text") or "").strip()
                    if text:
                        log.info(f"📬 [TELEGRAM] Bot nhận được lệnh: {text}")

                    if "/trangthai" in text or text == "/":
                        log.info("🎯 [TELEGRAM] Chuẩn bị xuất báo cáo...")
                        await asyncio.to_thread(_report_system_status_to_telegram)
                    elif text.startswith("/check_"):
                        acc = text.replace("/check_", "").strip()
                        if acc:
                            log.info(f"🩺 [TELEGRAM] Kiểm tra tài khoản: {acc}")
                            rep = await asyncio.to_thread(_diagnose_account, acc)
                            await asyncio.to_thread(reporter.send_alert, rep, None, "HTML")
            except Exception as e:
                log.error(f"❌ [TELEGRAM] Lỗi vòng lặp nghe: {e}")
            await asyncio.sleep(2)
    except Exception as e:
        log.error(f"❌ [TELEGRAM] Lỗi khởi tạo: {e}")


async def main_loop() -> None:
    redis = redis_asyncio.from_url(
        REDIS_URL,
        decode_responses=True,
        health_check_interval=30,
        retry_on_timeout=True,
    )
    # Khởi động luồng lắng nghe Telegram song song
    telegram_listener = asyncio.create_task(run_telegram_command_listener())
    restart_queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=50_000)
    rate_max = RESTART_RATE_MAX
    publisher = asyncio.create_task(
        run_restart_publisher(
            redis, restart_queue, COMMAND_STREAM_KEY, rate_max, RESTART_INTERVAL_SEC
        )
    )
    last_telegram_report_ts = 0.0
    try:
        while True:
            try:
                alive, dead, enqueued = await run_scan_cycle(redis, restart_queue)
                log.info(
                    "MONITOR: Chu kỳ hoàn tất. Đang chạy: %s | Chết: %s | Đã đưa vào hàng đợi hồi sinh: %s",
                    alive,
                    dead,
                    enqueued,
                )
                now = time.time()
                if now - last_telegram_report_ts >= TELEGRAM_REPORT_INTERVAL_SEC:
                    last_telegram_report_ts = now
                    try:
                        await asyncio.to_thread(_report_system_status_to_telegram)
                    except Exception:
                        pass
            except (ConnectionError, RedisTimeoutError) as e:
                log.warning("MONITOR: Redis kết nối/timeout (sẽ thử lại): %s", e)
            except Exception as e:
                log.exception("MONITOR: Lỗi chu kỳ quét: %s", e)
            await asyncio.sleep(SCAN_INTERVAL_SEC)
    finally:
        telegram_listener.cancel()
        try:
            await telegram_listener
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        try:
            restart_queue.put_nowait(None)
        except Exception:
            pass
        await asyncio.wait_for(publisher, timeout=5.0)
        await redis.aclose()

def main() -> None:
    _load_env()
    log.info("=== ENGINEER MONITOR STARTED ===")
    redis_url_check = _env("REDIS_URL", "Trống")
    bot_token_check = _env("TELEGRAM_BOT_TOKEN", "")
    log.info(f"🔍 [HỆ THỐNG] Đang kết nối Redis tại: {redis_url_check}")
    if bot_token_check:
        log.info(f"🔍 [HỆ THỐNG] Telegram Token sẵn sàng: {bot_token_check[:6]}***")
    else:
        log.error("❌ [HỆ THỐNG] KHÔNG TÌM THẤY TELEGRAM_BOT_TOKEN. Bot sẽ câm điếc!")
    asyncio.run(main_loop())

if __name__ == "__main__":
    main()
